// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import {IFlashLoanSimpleReceiver} from "@aave/core-v3/contracts/flashloan/interfaces/IFlashLoanSimpleReceiver.sol";
import {IPoolAddressesProvider} from "@aave/core-v3/contracts/interfaces/IPoolAddressesProvider.sol";
import {IPool} from "@aave/core-v3/contracts/interfaces/IPool.sol";

import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";

import {IBalancerVault, IFlashLoanRecipient} from "./interfaces/IBalancerVault.sol";
import {IMorpho, IMorphoFlashLoanCallback, MarketParams} from "./interfaces/IMorpho.sol";
import {ArbitrageLib} from "./libraries/ArbitrageLib.sol";
import {SwapLib} from "./libraries/SwapLib.sol";

/// @title Liquidationen auf Aave V3 und Morpho Blue, finanziert per Flash Loan
/// @notice Ablauf in EINER Transaktion:
///   1. Owner ruft executeLiquidation(...) auf
///   2. Flash Loan im Schuld-Token des Borrowers (Morpho 0 %, Balancer 0 % oder Aave 0,05 %)
///   3. Im Callback: Schulden des Borrowers zahlen → Collateral inkl. Bonus erhalten
///   4. Collateral über freigeschaltete DEXes in das Schuld-Token tauschen
///   5. Profit-Check (revert, wenn zu wenig), Rückzahlung, Gewinn an den Owner
///   Schlägt irgendetwas fehl, kostet das nur Gas – nie geliehenes Kapital.
///
/// @dev Flash-Loan-Quelle Morpho: auf Base mit Abstand die tiefste 0-%-Quelle
///      (2026-12-12: ~88 700 WETH / ~226 Mio. USDC; Balancer nur ~22 WETH / ~49k USDC).
contract LiquidationExecutor is IFlashLoanSimpleReceiver, IFlashLoanRecipient, IMorphoFlashLoanCallback, Ownable {
    using SafeERC20 for IERC20;

    uint256 public constant MAX_HOPS = 4;

    // ───────────── Typen ─────────────

    enum LiquidationType {
        AAVE_V3,
        MORPHO_BLUE
    }

    /// @dev Die ersten beiden Werte sind identisch zu FlashLoanArbitrage.FlashSource.
    enum FlashSource {
        AAVE,
        BALANCER,
        MORPHO
    }

    /// @notice Wird als `bytes liquidationData` übergeben (abi.encode).
    struct LiquidationParams {
        address collateralToken;
        address borrower;
        // Nur Morpho: Market + genau einer der beiden Beträge > 0
        MarketParams market;
        uint256 seizedAssets;
        uint256 repaidShares;
        // Collateral → Schuld-Token; leer nur, wenn beide Tokens gleich sind
        SwapLib.Hop[] hops;
        uint256 minProfit; // Mindestgewinn im Schuld-Token
        uint256 deadline;
    }

    // ───────────── Zustand ─────────────

    /// @notice Freigeschaltete Router/Pools für den Collateral-Swap. (Storage-Slot 1 – der Bot
    ///         setzt ihn bei Simulationen ohne Deployment per State-Override.)
    mapping(address => bool) public allowedTarget;

    IPoolAddressesProvider public immutable override ADDRESSES_PROVIDER;
    IPool public immutable override POOL;
    IBalancerVault public immutable BALANCER_VAULT; // address(0) = nicht verfügbar
    IMorpho public immutable MORPHO; // address(0) = nicht verfügbar

    /// @dev Hash des gerade angeforderten Flash Loans. Nur dafür darf ein Callback etwas tun.
    ///      transient (EIP-1153): nach der Transaktion automatisch wieder 0.
    bytes32 private transient _expectedLoan;
    uint256 private transient _profit;
    uint256 private transient _debtRepaid;
    uint256 private transient _collateralReceived;

    // ───────────── Events & Errors ─────────────

    event LiquidationExecuted(
        LiquidationType indexed liquidationType,
        address indexed borrower,
        address indexed collateralToken,
        address debtToken,
        FlashSource source,
        uint256 debtRepaid,
        uint256 collateralReceived,
        uint256 profit
    );
    event TargetAllowed(address indexed target, bool allowed);
    event Withdrawn(address indexed token, address indexed to, uint256 amount);

    error CallerNotPool(address caller);
    error CallerNotVault(address caller);
    error CallerNotMorpho(address caller);
    error InvalidInitiator(address initiator);
    error UnexpectedFlashLoan();
    error CallbackMissing();
    error ZeroAddress();
    error FlashSourceUnavailable();
    error MarketMismatch();
    error InvalidHopCount(uint256 hops);
    error RouteMustConnectCollateralToDebt();
    error BrokenRoute(uint256 hopIndex);
    error TargetNotAllowed(address target);
    error InsufficientHopOutput(uint256 hopIndex, uint256 out, uint256 minOut);
    error EthTransferFailed();

    constructor(
        address addressesProvider,
        address balancerVault,
        address morpho,
        address owner_,
        address[] memory targets
    ) Ownable(owner_) {
        if (addressesProvider == address(0)) revert ZeroAddress();
        ADDRESSES_PROVIDER = IPoolAddressesProvider(addressesProvider);
        POOL = IPool(ADDRESSES_PROVIDER.getPool());
        BALANCER_VAULT = IBalancerVault(balancerVault);
        MORPHO = IMorpho(morpho);
        for (uint256 k = 0; k < targets.length; k++) {
            allowedTarget[targets[k]] = true;
            emit TargetAllowed(targets[k], true);
        }
    }

    function setAllowedTarget(address target, bool allowed) external onlyOwner {
        allowedTarget[target] = allowed;
        emit TargetAllowed(target, allowed);
    }

    // ───────────── 1. Einstieg ─────────────

    /// @notice Startet eine Liquidation. Nur der Owner darf das.
    /// @param flashLoanToken  Schuld-Token des Borrowers
    /// @param flashLoanAmount Aave: zugleich debtToCover (Aave kappt selbst auf das Maximum).
    ///                        Morpho: mindestens die fällige Rückzahlung; der Rest fließt zurück.
    /// @param liquidationData abi.encode(LiquidationParams)
    /// @return profit Gewinn im Schuld-Token (nach Flash-Gebühr, vor Gas) – der Bot liest ihn per eth_call
    function executeLiquidation(
        LiquidationType liquidationType,
        address flashLoanToken,
        uint256 flashLoanAmount,
        FlashSource flashSource,
        bytes calldata liquidationData
    ) external onlyOwner returns (uint256 profit, uint256 debtRepaid, uint256 collateralReceived) {
        LiquidationParams memory p = abi.decode(liquidationData, (LiquidationParams));
        ArbitrageLib.checkDeadline(p.deadline);
        _validate(liquidationType, flashLoanToken, p); // früh scheitern spart Gas

        bytes memory data = abi.encode(liquidationType, flashSource, flashLoanToken, p);
        _expectedLoan = keccak256(abi.encode(flashLoanToken, flashLoanAmount, data));

        if (flashSource == FlashSource.AAVE) {
            POOL.flashLoanSimple(address(this), flashLoanToken, flashLoanAmount, data, 0);
        } else if (flashSource == FlashSource.BALANCER) {
            if (address(BALANCER_VAULT) == address(0)) revert FlashSourceUnavailable();
            address[] memory tokens = new address[](1);
            uint256[] memory amounts = new uint256[](1);
            tokens[0] = flashLoanToken;
            amounts[0] = flashLoanAmount;
            BALANCER_VAULT.flashLoan(this, tokens, amounts, data);
        } else {
            if (address(MORPHO) == address(0)) revert FlashSourceUnavailable();
            MORPHO.flashLoan(flashLoanToken, flashLoanAmount, data);
        }
        if (_expectedLoan != bytes32(0)) revert CallbackMissing();
        return (_profit, _debtRepaid, _collateralReceived);
    }

    // ───────────── 2. Flash-Loan-Callbacks ─────────────

    /// @inheritdoc IFlashLoanSimpleReceiver
    function executeOperation(address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params)
        external
        override
        returns (bool)
    {
        if (msg.sender != address(POOL)) revert CallerNotPool(msg.sender);
        if (initiator != address(this)) revert InvalidInitiator(initiator);
        _liquidateAndSwap(asset, amount, premium, params);
        // Aave zieht die Rückzahlung nach dem Callback per transferFrom ein
        ArbitrageLib.approveExact(asset, address(POOL), amount + premium);
        return true;
    }

    /// @inheritdoc IFlashLoanRecipient
    function receiveFlashLoan(
        address[] calldata tokens,
        uint256[] calldata amounts,
        uint256[] calldata feeAmounts,
        bytes calldata userData
    ) external override {
        if (msg.sender != address(BALANCER_VAULT)) revert CallerNotVault(msg.sender);
        if (tokens.length != 1) revert UnexpectedFlashLoan();
        _liquidateAndSwap(tokens[0], amounts[0], feeAmounts[0], userData);
        // Balancer verlangt die Rückzahlung noch innerhalb des Callbacks
        IERC20(tokens[0]).safeTransfer(address(BALANCER_VAULT), amounts[0] + feeAmounts[0]);
    }

    /// @inheritdoc IMorphoFlashLoanCallback
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external override {
        if (msg.sender != address(MORPHO)) revert CallerNotMorpho(msg.sender);
        (,, address token) = abi.decode(data, (LiquidationType, FlashSource, address));
        _liquidateAndSwap(token, assets, 0, data);
        // Morpho zieht die Rückzahlung nach dem Callback per transferFrom ein
        ArbitrageLib.approveExact(token, address(MORPHO), assets);
    }

    // ───────────── 3. Kernlogik ─────────────

    /// @dev Nach dieser Funktion liegt genau die Rückzahlung (+ evtl. Altbestand) im Contract,
    ///      der Gewinn ist schon beim Owner.
    function _liquidateAndSwap(address debtToken, uint256 amount, uint256 fee, bytes calldata data) internal {
        // Nur der Flash Loan, den WIR gerade angefordert haben – und nur einmal
        if (_expectedLoan != keccak256(abi.encode(debtToken, amount, data))) revert UnexpectedFlashLoan();
        _expectedLoan = bytes32(0);

        (LiquidationType kind, FlashSource source,, LiquidationParams memory p) =
            abi.decode(data, (LiquidationType, FlashSource, address, LiquidationParams));

        // Der Kreditbetrag ist schon da → Bestand davor
        uint256 debtBefore = IERC20(debtToken).balanceOf(address(this)) - amount;

        (uint256 repaid, uint256 received) = _liquidate(kind, debtToken, amount, p);

        _swapAll(p, received);

        uint256 profit = ArbitrageLib.requireMinProfit(
            debtBefore, IERC20(debtToken).balanceOf(address(this)), amount + fee, p.minProfit
        );
        (_profit, _debtRepaid, _collateralReceived) = (profit, repaid, received);
        // forge-lint: disable-next-line(reentrancy-events)
        emit LiquidationExecuted(kind, p.borrower, p.collateralToken, debtToken, source, repaid, received, profit);
        if (profit > 0) IERC20(debtToken).safeTransfer(owner(), profit);
    }

    /// @dev Tauscht das erhaltene Collateral Hop für Hop in das Schuld-Token.
    function _swapAll(LiquidationParams memory p, uint256 current) internal {
        // forge-lint: disable-next-item(require-revert-in-loop)
        for (uint256 k = 0; k < p.hops.length; k++) {
            current = SwapLib.swap(p.hops[k], current, p.deadline);
            if (current < p.hops[k].minAmountOut) revert InsufficientHopOutput(k, current, p.hops[k].minAmountOut);
        }
    }

    /// @dev Zahlt die Schulden des Borrowers und misst über Bestandsänderungen, was wirklich geflossen ist.
    function _liquidate(LiquidationType kind, address debtToken, uint256 amount, LiquidationParams memory p)
        internal
        returns (uint256 repaid, uint256 received)
    {
        address protocol = kind == LiquidationType.AAVE_V3 ? address(POOL) : address(MORPHO);
        uint256 debtBal = IERC20(debtToken).balanceOf(address(this));
        uint256 collBal = IERC20(p.collateralToken).balanceOf(address(this));
        ArbitrageLib.approveExact(debtToken, protocol, amount);

        if (kind == LiquidationType.AAVE_V3) {
            // false = echtes Collateral statt aTokens. Aave kappt `amount` auf die erlaubte Schuld.
            POOL.liquidationCall(p.collateralToken, debtToken, p.borrower, amount, false);
        } else {
            // Rückgabewerte ungenutzt: wir messen die Bestände
            // forge-lint: disable-next-line(unused-return)
            MORPHO.liquidate(p.market, p.borrower, p.seizedAssets, p.repaidShares, "");
        }
        ArbitrageLib.revokeApproval(debtToken, protocol); // nicht verbrauchten Rest löschen

        if (p.collateralToken == debtToken) {
            // Gleiches Token: Zu- und Abfluss lassen sich nicht trennen. Entscheidend ist nur der
            // Profit-Check; als "repaid" melden wir die Obergrenze.
            uint256 nowBal = IERC20(debtToken).balanceOf(address(this));
            return (amount, nowBal + amount > debtBal ? nowBal + amount - debtBal : 0);
        }
        repaid = debtBal - IERC20(debtToken).balanceOf(address(this));
        received = IERC20(p.collateralToken).balanceOf(address(this)) - collBal;
    }

    /// @dev Route: lückenlos vom Collateral zum Schuld-Token, nur freigeschaltete Ziele.
    function _validate(LiquidationType kind, address debtToken, LiquidationParams memory p) internal view {
        if (kind == LiquidationType.MORPHO_BLUE) {
            if (address(MORPHO) == address(0)) revert FlashSourceUnavailable();
            if (p.market.loanToken != debtToken || p.market.collateralToken != p.collateralToken) {
                revert MarketMismatch();
            }
        }
        uint256 n = p.hops.length;
        if (p.collateralToken == debtToken) {
            if (n != 0) revert InvalidHopCount(n);
            return;
        }
        if (n == 0 || n > MAX_HOPS) revert InvalidHopCount(n);
        if (p.hops[0].tokenIn != p.collateralToken || p.hops[n - 1].tokenOut != debtToken) {
            revert RouteMustConnectCollateralToDebt();
        }
        // forge-lint: disable-next-item(require-revert-in-loop)
        for (uint256 k = 0; k < n; k++) {
            if (!allowedTarget[p.hops[k].target]) revert TargetNotAllowed(p.hops[k].target);
            if (k > 0 && p.hops[k].tokenIn != p.hops[k - 1].tokenOut) revert BrokenRoute(k);
        }
    }

    // ───────────── Notfall: steckengebliebene Mittel retten ─────────────

    /// @notice amount = 0 → kompletter Bestand.
    function withdrawToken(address token, uint256 amount) external onlyOwner {
        if (amount == 0) amount = IERC20(token).balanceOf(address(this));
        emit Withdrawn(token, owner(), amount);
        IERC20(token).safeTransfer(owner(), amount);
    }

    function withdrawETH() external onlyOwner {
        uint256 bal = address(this).balance;
        emit Withdrawn(address(0), owner(), bal);
        (bool ok,) = owner().call{value: bal}("");
        if (!ok) revert EthTransferFailed();
    }
}
