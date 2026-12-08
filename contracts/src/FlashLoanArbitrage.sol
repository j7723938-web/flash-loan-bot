// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

// Offizielle Aave-V3-Interfaces (lib/aave-v3-core, installiert per forge install)
import {IFlashLoanSimpleReceiver} from "@aave/core-v3/contracts/flashloan/interfaces/IFlashLoanSimpleReceiver.sol";
import {IPoolAddressesProvider} from "@aave/core-v3/contracts/interfaces/IPoolAddressesProvider.sol";
import {IPool} from "@aave/core-v3/contracts/interfaces/IPool.sol";

// OpenZeppelin: geprüfte Standard-Bausteine
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";

import {IUniswapV3Router} from "./interfaces/IUniswapV3Router.sol";
import {ISwapRouterV3} from "./interfaces/ISwapRouterV3.sol";
import {IAerodromeRouter} from "./interfaces/IAerodromeRouter.sol";
import {ISlipstreamRouter} from "./interfaces/ISlipstreamRouter.sol";
import {IUniswapV2Router} from "./interfaces/IUniswapV2Router.sol";
import {ICurvePoolInt128, ICurvePoolUint256} from "./interfaces/ICurvePool.sol";
import {IBalancerVault, IFlashLoanRecipient} from "./interfaces/IBalancerVault.sol";
import {ArbitrageLib} from "./libraries/ArbitrageLib.sol";

/// @title Flash-Loan-Arbitrage v2: Multi-Hop über beliebige DEXes, Aave- oder Balancer-Flash-Loan
/// @notice Ablauf in EINER Transaktion:
///   1. Owner ruft executeArbitrage(quelle, asset, amount, route) auf
///   2. Aave bzw. Balancer überweist `amount` und ruft unseren Callback auf
///   3. Im Callback: 2–4 Swaps nacheinander (jeder Hop nennt seinen DEX-Typ und Router)
///   4. Profit-Check: reicht es für Rückzahlung + Mindestprofit? Sonst revert (alles rückgängig)
///   5. Rückzahlung (Aave: approve, Balancer: transfer), Profit an den Owner
///   Schlägt irgendetwas fehl, verliert man nur die Gasgebühr – nie das geliehene Kapital.
///
/// Flash-Loan-Quellen:
///   - Aave V3:     0,05 % Gebühr, tiefe Liquidität
///   - Balancer V2: 0 % Gebühr, aber auf Base wenig Liquidität im Vault (Stand 2026-12: ~23 WETH, ~48k USDC)
contract FlashLoanArbitrage is IFlashLoanSimpleReceiver, IFlashLoanRecipient, Ownable {
    using SafeERC20 for IERC20;

    uint256 public constant MAX_HOPS = 4;

    // ───────────── Typen ─────────────

    /// @notice Welche Swap-Schnittstelle ein Hop benutzt.
    enum DexType {
        UNISWAP_V3_ROUTER02, // Uniswap V3 auf Base (SwapRouter02, OHNE deadline im Struct)
        UNISWAP_V3_ROUTER, //   PancakeSwap V3 / SushiSwap V3 (klassischer SwapRouter MIT deadline)
        AERODROME_V2, //        Aerodrome volatile/stable Pools (Router mit Route-Struct)
        AERODROME_CL, //        Aerodrome Slipstream (Concentrated Liquidity, tickSpacing)
        UNISWAP_V2, //          BaseSwap und andere V2-Forks
        CURVE_INT128, //        Curve Stableswap: exchange(int128, int128, …)
        CURVE_UINT256, //       Curve Cryptoswap/NG: exchange(uint256, uint256, …)
        CURVE_UNDERLYING //     Curve exchange_underlying(int128, int128, …)
    }

    enum FlashSource {
        AAVE,
        BALANCER
    }

    /// @notice Ein Swap der Route. Nicht benötigte Felder bleiben 0.
    struct Hop {
        DexType dex;
        address target; // Router (bei Curve: der Pool selbst) – muss freigeschaltet sein
        address tokenIn;
        address tokenOut;
        uint24 fee; // V3: Fee-Tier (100, 500, 2500, 3000, 10000)
        int24 tickSpacing; // Slipstream
        bool stable; // Aerodrome V2: Pool-Typ
        address factory; // Aerodrome V2: PoolFactory
        int128 i; // Curve: Index tokenIn
        int128 j; // Curve: Index tokenOut
        uint256 minAmountOut; // Slippage-Schutz dieses Hops (0 = nur Gesamt-Profit-Check)
    }

    struct ArbParams {
        Hop[] hops; // 2 bis MAX_HOPS Swaps, Start- und End-Token = geliehenes Asset
        uint256 minProfit; // Mindestgewinn im geliehenen Asset
        uint256 deadline; // Unix-Zeit; danach revert (veraltete Preise)
    }

    // ───────────── Zustand ─────────────

    IPoolAddressesProvider public immutable override ADDRESSES_PROVIDER;
    IPool public immutable override POOL;
    IBalancerVault public immutable BALANCER_VAULT; // address(0) = nicht verfügbar (z. B. Base Sepolia)

    /// @notice Freigeschaltete Router/Pools. Nur an diese Adressen geben wir Token-Allowances.
    mapping(address => bool) public allowedTarget;

    /// @dev Balancer übergibt keinen "initiator". Damit niemand anders einen Flash Loan auf
    ///      unseren Contract auslösen kann, merken wir uns vor dem Aufruf einen Hash der
    ///      erwarteten Parameter. `transient` (EIP-1153): lebt nur während der Transaktion und
    ///      ist danach automatisch wieder 0 – billiger als normaler Storage.
    bytes32 private transient _expectedBalancerLoan;

    // ───────────── Events & Errors ─────────────

    event ArbitrageExecuted(
        FlashSource indexed source, address indexed asset, uint256 amount, uint256 fee, uint256 hops, uint256 profit
    );
    event TargetAllowed(address indexed target, bool allowed);
    event Withdrawn(address indexed token, address indexed to, uint256 amount);

    error CallerNotPool(address caller);
    error CallerNotVault(address caller);
    error InvalidInitiator(address initiator);
    error UnexpectedFlashLoan();
    error ZeroAddress();
    error FlashSourceUnavailable();
    error InvalidHopCount(uint256 hops);
    error RouteMustStartAndEndWithAsset();
    error BrokenRoute(uint256 hopIndex);
    error TargetNotAllowed(address target);
    error InsufficientHopOutput(uint256 hopIndex, uint256 out, uint256 minOut);
    error EthTransferFailed();

    /// @param addressesProvider Aave V3 PoolAddressesProvider
    /// @param balancerVault     Balancer V2 Vault (address(0), falls auf der Chain nicht vorhanden)
    /// @param owner_            Empfänger der Profite, einziger berechtigter Aufrufer
    /// @param targets           Router/Pools, die von Anfang an freigeschaltet sind
    constructor(address addressesProvider, address balancerVault, address owner_, address[] memory targets)
        Ownable(owner_)
    {
        if (addressesProvider == address(0)) revert ZeroAddress();
        ADDRESSES_PROVIDER = IPoolAddressesProvider(addressesProvider);
        POOL = IPool(ADDRESSES_PROVIDER.getPool()); // offizielle Pool-Adresse über den Provider
        BALANCER_VAULT = IBalancerVault(balancerVault);
        for (uint256 k = 0; k < targets.length; k++) {
            allowedTarget[targets[k]] = true;
            emit TargetAllowed(targets[k], true);
        }
    }

    // ───────────── Verwaltung ─────────────

    /// @notice Router/Pool freischalten oder sperren (z. B. neuer DEX, kompromittierter Router).
    function setAllowedTarget(address target, bool allowed) external onlyOwner {
        allowedTarget[target] = allowed;
        emit TargetAllowed(target, allowed);
    }

    // ───────────── 1. Einstieg ─────────────

    /// @notice Startet die Arbitrage. Nur der Owner darf das.
    function executeArbitrage(FlashSource source, address asset, uint256 amount, ArbParams calldata p)
        external
        onlyOwner
    {
        ArbitrageLib.checkDeadline(p.deadline);
        _validateRoute(asset, p.hops); // früh scheitern, bevor Gas für den Flash Loan anfällt
        bytes memory data = abi.encode(p);

        if (source == FlashSource.AAVE) {
            POOL.flashLoanSimple(address(this), asset, amount, data, 0);
        } else {
            if (address(BALANCER_VAULT) == address(0)) revert FlashSourceUnavailable();
            address[] memory tokens = new address[](1);
            uint256[] memory amounts = new uint256[](1);
            tokens[0] = asset;
            amounts[0] = amount;
            _expectedBalancerLoan = keccak256(abi.encode(asset, amount, data));
            BALANCER_VAULT.flashLoan(this, tokens, amounts, data);
        }
    }

    // ───────────── 2a. Aave-Callback ─────────────

    /// @inheritdoc IFlashLoanSimpleReceiver
    function executeOperation(address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params)
        external
        override
        returns (bool)
    {
        if (msg.sender != address(POOL)) revert CallerNotPool(msg.sender);
        if (initiator != address(this)) revert InvalidInitiator(initiator);

        ArbParams memory p = abi.decode(params, (ArbParams));
        uint256 profit = _arbitrage(asset, amount, premium, p);

        // Aave zieht die Rückzahlung NACH diesem Callback per transferFrom ein → genehmigen
        ArbitrageLib.approveExact(asset, address(POOL), amount + premium);
        _payout(FlashSource.AAVE, asset, amount, premium, p.hops.length, profit);
        return true;
    }

    // ───────────── 2b. Balancer-Callback ─────────────

    /// @inheritdoc IFlashLoanRecipient
    function receiveFlashLoan(
        address[] calldata tokens,
        uint256[] calldata amounts,
        uint256[] calldata feeAmounts,
        bytes calldata userData
    ) external override {
        if (msg.sender != address(BALANCER_VAULT)) revert CallerNotVault(msg.sender);
        // Nur Flash Loans, die WIR gerade in executeArbitrage angefordert haben
        if (tokens.length != 1 || _expectedBalancerLoan != keccak256(abi.encode(tokens[0], amounts[0], userData))) {
            revert UnexpectedFlashLoan();
        }
        _expectedBalancerLoan = bytes32(0);

        ArbParams memory p = abi.decode(userData, (ArbParams));
        uint256 profit = _arbitrage(tokens[0], amounts[0], feeAmounts[0], p);

        // Balancer: Rückzahlung muss VOR Ende des Callbacks beim Vault sein (direkter Transfer)
        IERC20(tokens[0]).safeTransfer(address(BALANCER_VAULT), amounts[0] + feeAmounts[0]);
        _payout(FlashSource.BALANCER, tokens[0], amounts[0], feeAmounts[0], p.hops.length, profit);
    }

    // ───────────── 3. Kernlogik ─────────────

    /// @dev Führt alle Hops aus und prüft den Mindestprofit. Gibt den Nettogewinn zurück.
    function _arbitrage(address asset, uint256 amount, uint256 fee, ArbParams memory p)
        internal
        returns (uint256 profit)
    {
        ArbitrageLib.checkDeadline(p.deadline);
        _validateRoute(asset, p.hops);

        // Bestand VOR dem Loan (der Kreditbetrag ist schon angekommen)
        uint256 balanceBefore = IERC20(asset).balanceOf(address(this)) - amount;

        uint256 current = amount;
        // revert in der Schleife ist gewollt: ein schlechter Hop bricht die ganze Arbitrage ab
        // forge-lint: disable-next-item(require-revert-in-loop)
        for (uint256 k = 0; k < p.hops.length; k++) {
            current = _swap(p.hops[k], current, p.deadline);
            if (current < p.hops[k].minAmountOut) revert InsufficientHopOutput(k, current, p.hops[k].minAmountOut);
        }

        // Mindestprofit-Check: revert, wenn nach Rückzahlung zu wenig übrig bliebe
        profit = ArbitrageLib.requireMinProfit(
            balanceBefore, IERC20(asset).balanceOf(address(this)), amount + fee, p.minProfit
        );
    }

    function _payout(FlashSource source, address asset, uint256 amount, uint256 fee, uint256 hops, uint256 profit)
        internal
    {
        // Event vor der Überweisung (Checks-Effects-Interactions). Die Swaps davor gingen
        // nur an freigeschaltete Ziele, und nur Pool/Vault können die Callbacks aufrufen.
        // forge-lint: disable-next-line(reentrancy-events)
        emit ArbitrageExecuted(source, asset, amount, fee, hops, profit);
        // Gewinn sofort an den Owner – so liegt nie Kapital ungeschützt im Contract
        if (profit > 0) IERC20(asset).safeTransfer(owner(), profit);
    }

    /// @dev Route prüfen: 2–4 Hops, lückenlose Kette, beginnt und endet beim Asset, nur freigeschaltete Ziele.
    function _validateRoute(address asset, Hop[] memory hops) internal view {
        if (hops.length < 2 || hops.length > MAX_HOPS) revert InvalidHopCount(hops.length);
        if (hops[0].tokenIn != asset || hops[hops.length - 1].tokenOut != asset) {
            revert RouteMustStartAndEndWithAsset();
        }
        // forge-lint: disable-next-item(require-revert-in-loop)
        for (uint256 k = 0; k < hops.length; k++) {
            if (!allowedTarget[hops[k].target]) revert TargetNotAllowed(hops[k].target);
            if (k > 0 && hops[k].tokenIn != hops[k - 1].tokenOut) revert BrokenRoute(k);
        }
    }

    // ───────────── Swaps: dynamische Router-Auswahl ─────────────
    // Linter-Hinweis "external call inside a loop": Hier gewollt. Die Schleife hat höchstens
    // MAX_HOPS = 4 Durchläufe, und scheitert ein Swap, SOLL die ganze Transaktion revertieren.
    // Rückgabewerte der Swaps ignorieren wir bewusst (unused-return): gemessen wird die Bestandsänderung.
    // forge-lint: disable-start(calls-loop, unused-return)

    /// @dev Führt einen Hop aus. Der Output wird über die Bestandsänderung gemessen statt über
    ///      Rückgabewerte – das funktioniert für jeden DEX gleich (manche Curve-Pools geben nichts zurück).
    function _swap(Hop memory h, uint256 amountIn, uint256 deadline) internal returns (uint256 amountOut) {
        uint256 before = IERC20(h.tokenOut).balanceOf(address(this));
        // Ziel darf genau amountIn abziehen (keine unendliche Allowance)
        ArbitrageLib.approveExact(h.tokenIn, h.target, amountIn);

        if (h.dex == DexType.UNISWAP_V3_ROUTER02) {
            IUniswapV3Router(h.target)
                .exactInputSingle(
                    IUniswapV3Router.ExactInputSingleParams({
                        tokenIn: h.tokenIn,
                        tokenOut: h.tokenOut,
                        fee: h.fee,
                        recipient: address(this),
                        amountIn: amountIn,
                        amountOutMinimum: 0,
                        sqrtPriceLimitX96: 0
                    })
                );
        } else if (h.dex == DexType.UNISWAP_V3_ROUTER) {
            ISwapRouterV3(h.target)
                .exactInputSingle(
                    ISwapRouterV3.ExactInputSingleParams({
                        tokenIn: h.tokenIn,
                        tokenOut: h.tokenOut,
                        fee: h.fee,
                        recipient: address(this),
                        deadline: deadline,
                        amountIn: amountIn,
                        amountOutMinimum: 0,
                        sqrtPriceLimitX96: 0
                    })
                );
        } else if (h.dex == DexType.AERODROME_V2) {
            IAerodromeRouter.Route[] memory routes = new IAerodromeRouter.Route[](1);
            routes[0] = IAerodromeRouter.Route({from: h.tokenIn, to: h.tokenOut, stable: h.stable, factory: h.factory});
            IAerodromeRouter(h.target).swapExactTokensForTokens(amountIn, 0, routes, address(this), deadline);
        } else if (h.dex == DexType.AERODROME_CL) {
            ISlipstreamRouter(h.target)
                .exactInputSingle(
                    ISlipstreamRouter.ExactInputSingleParams({
                        tokenIn: h.tokenIn,
                        tokenOut: h.tokenOut,
                        tickSpacing: h.tickSpacing,
                        recipient: address(this),
                        deadline: deadline,
                        amountIn: amountIn,
                        amountOutMinimum: 0,
                        sqrtPriceLimitX96: 0
                    })
                );
        } else if (h.dex == DexType.UNISWAP_V2) {
            address[] memory path = new address[](2);
            path[0] = h.tokenIn;
            path[1] = h.tokenOut;
            IUniswapV2Router(h.target).swapExactTokensForTokens(amountIn, 0, path, address(this), deadline);
        } else if (h.dex == DexType.CURVE_INT128) {
            ICurvePoolInt128(h.target).exchange(h.i, h.j, amountIn, 0);
        } else if (h.dex == DexType.CURVE_UINT256) {
            // Indizes sind klein und nicht-negativ → verlustfreie Umwandlung
            // forge-lint: disable-next-line(unsafe-typecast)
            ICurvePoolUint256(h.target).exchange(uint256(int256(h.i)), uint256(int256(h.j)), amountIn, 0);
        } else {
            ICurvePoolInt128(h.target).exchange_underlying(h.i, h.j, amountIn, 0);
        }

        amountOut = IERC20(h.tokenOut).balanceOf(address(this)) - before;
    }

    // forge-lint: disable-end(calls-loop, unused-return)

    // ───────────── Notfall: steckengebliebene Mittel retten ─────────────

    /// @notice Owner holt ERC20-Tokens aus dem Contract (amount = 0 → kompletter Bestand).
    function withdrawToken(address token, uint256 amount) external onlyOwner {
        if (amount == 0) amount = IERC20(token).balanceOf(address(this));
        emit Withdrawn(token, owner(), amount);
        IERC20(token).safeTransfer(owner(), amount);
    }

    /// @notice Owner holt ETH aus dem Contract.
    /// @dev Keine receive()-Funktion: normale ETH-Überweisungen scheitern. ETH kann aber
    ///      "erzwungen" ankommen (z. B. selfdestruct eines anderen Contracts).
    function withdrawETH() external onlyOwner {
        uint256 bal = address(this).balance;
        emit Withdrawn(address(0), owner(), bal);
        (bool ok,) = owner().call{value: bal}("");
        if (!ok) revert EthTransferFailed();
    }
}
