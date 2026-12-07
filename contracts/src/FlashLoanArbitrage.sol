// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

// Offizielle Aave-V3-Interfaces (lib/aave-v3-core, installiert per forge install)
import {IFlashLoanSimpleReceiver} from "@aave/core-v3/contracts/flashloan/interfaces/IFlashLoanSimpleReceiver.sol";
import {IPoolAddressesProvider} from "@aave/core-v3/contracts/interfaces/IPoolAddressesProvider.sol";
import {IPool} from "@aave/core-v3/contracts/interfaces/IPool.sol";

// OpenZeppelin: geprüfte Standard-Bausteine
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";

import {IUniswapV3Router} from "./interfaces/IUniswapV3Router.sol";
import {IAerodromeRouter} from "./interfaces/IAerodromeRouter.sol";
import {ArbitrageLib} from "./libraries/ArbitrageLib.sol";

/// @title Flash-Loan-Arbitrage zwischen Uniswap V3 und Aerodrome auf Base
/// @notice Ablauf in EINER Transaktion:
///   1. Owner ruft requestFlashLoan() auf
///   2. Aave überweist `amount` des Assets an diesen Contract
///   3. Aave ruft executeOperation() auf  ← hier passiert die Arbitrage
///        a) Swap Asset → Zwischen-Token auf DEX A
///        b) Swap Zwischen-Token → Asset auf DEX B
///        c) Profit-Check: reicht es für Rückzahlung + Mindestprofit? Sonst revert.
///        d) Aave die Rückzahlung (amount + premium) genehmigen, Profit an Owner
///   4. Aave zieht amount + premium per transferFrom zurück
///   Schlägt irgendein Schritt fehl, wird ALLES rückgängig gemacht – man verliert
///   dann nur die Gasgebühr, nie das geliehene Kapital.
contract FlashLoanArbitrage is IFlashLoanSimpleReceiver, Ownable {
    using SafeERC20 for IERC20;

    // ───────────── Konfiguration (immutable = nach Deployment fest) ─────────────
    // Die Namen ADDRESSES_PROVIDER und POOL schreibt das Aave-Interface vor.
    IPoolAddressesProvider public immutable override ADDRESSES_PROVIDER;
    IPool public immutable override POOL;
    IUniswapV3Router public immutable uniswapRouter;
    IAerodromeRouter public immutable aerodromeRouter; // address(0) auf Base Sepolia
    address public immutable aerodromeFactory;

    /// @notice Parameter, die der Bot pro Trade mitgibt (abi-kodiert durch Aave durchgereicht).
    struct ArbParams {
        address tokenOut; // Zwischen-Token (z. B. USDC, wenn WETH geliehen wird)
        uint24 uniswapFee; // Fee-Tier des Uniswap-Pools (100 / 500 / 3000 / 10000)
        bool aerodromeStable; // Aerodrome-Pool-Typ (stable oder volatile)
        bool uniswapFirst; // true: erst Uniswap, dann Aerodrome; false: umgekehrt
        uint256 minOutFirstSwap; // Slippage-Schutz für den ersten Swap
        uint256 minProfit; // Mindestgewinn im geliehenen Asset (0 = "kein Verlust")
        uint256 deadline; // Unix-Zeit; danach revert (veraltete Preise)
    }

    // ───────────── Events & Errors ─────────────
    event ArbitrageExecuted(
        address indexed asset, address indexed tokenOut, uint256 amount, uint256 premium, uint256 profit
    );
    event Withdrawn(address indexed token, address indexed to, uint256 amount);

    error CallerNotPool(address caller);
    error InvalidInitiator(address initiator);
    error ZeroAddress();
    error DexNotConfigured();
    error EthTransferFailed();

    /// @param addressesProvider Aave V3 PoolAddressesProvider (Pool wird darüber ermittelt)
    /// @param uniswapRouter_    Uniswap V3 SwapRouter02
    /// @param aerodromeRouter_  Aerodrome Router (darf auf Sepolia address(0) sein)
    /// @param aerodromeFactory_ Aerodrome PoolFactory (für die Route-Structs)
    /// @param owner_            Empfänger der Profite, einziger berechtigter Aufrufer
    constructor(
        address addressesProvider,
        address uniswapRouter_,
        address aerodromeRouter_,
        // address(0) ist hier bewusst erlaubt (Base Sepolia hat kein Aerodrome).
        // forge-lint: disable-next-line(missing-zero-check)
        address aerodromeFactory_,
        address owner_
    ) Ownable(owner_) {
        if (addressesProvider == address(0) || uniswapRouter_ == address(0)) revert ZeroAddress();
        ADDRESSES_PROVIDER = IPoolAddressesProvider(addressesProvider);
        // Pool-Adresse immer über den Provider holen – so ist sie garantiert die offizielle.
        POOL = IPool(ADDRESSES_PROVIDER.getPool());
        uniswapRouter = IUniswapV3Router(uniswapRouter_);
        aerodromeRouter = IAerodromeRouter(aerodromeRouter_);
        aerodromeFactory = aerodromeFactory_;
    }

    // ───────────── 1. Einstieg: Flash Loan anfordern ─────────────

    /// @notice Startet die Arbitrage. Nur der Owner darf das (sonst könnte jeder
    ///         unseren Contract mit schlechten Parametern Gas verbrennen lassen).
    function requestFlashLoan(address asset, uint256 amount, ArbParams calldata p) external onlyOwner {
        ArbitrageLib.checkDeadline(p.deadline);
        // receiverAddress = dieser Contract; referralCode 0 = keiner
        POOL.flashLoanSimple(address(this), asset, amount, abi.encode(p), 0);
    }

    // ───────────── 2. Callback: hier passiert die Arbitrage ─────────────

    /// @inheritdoc IFlashLoanSimpleReceiver
    function executeOperation(address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params)
        external
        override
        returns (bool)
    {
        // Sicherheits-Checks – ohne sie könnte JEDER diese Funktion direkt aufrufen
        // bzw. einen Flash Loan "für uns" starten und unsere Tokens verswappen lassen.
        if (msg.sender != address(POOL)) revert CallerNotPool(msg.sender);
        if (initiator != address(this)) revert InvalidInitiator(initiator);

        ArbParams memory p = abi.decode(params, (ArbParams));

        // Bestand VOR dem Loan (Aave hat `amount` bereits überwiesen)
        uint256 balanceBefore = IERC20(asset).balanceOf(address(this)) - amount;

        // Hin- und Rück-Swap. Der zweite Swap hat minOut = 0, weil der Profit-Check
        // unten ohnehin alles abdeckt: Reicht es nicht, revertet die ganze Transaktion.
        if (p.uniswapFirst) {
            uint256 mid = _swapUniswap(asset, p.tokenOut, p.uniswapFee, amount, p.minOutFirstSwap);
            _swapAerodrome(p.tokenOut, asset, p.aerodromeStable, mid, 0, p.deadline);
        } else {
            uint256 mid = _swapAerodrome(asset, p.tokenOut, p.aerodromeStable, amount, p.minOutFirstSwap, p.deadline);
            _swapUniswap(p.tokenOut, asset, p.uniswapFee, mid, 0);
        }

        // Mindestprofit-Check: revert, wenn nach Rückzahlung zu wenig übrig bliebe
        uint256 debt = amount + premium;
        uint256 profit = ArbitrageLib.requireMinProfit(
            balanceBefore, IERC20(asset).balanceOf(address(this)), debt, p.minProfit
        );

        // Aave zieht die Rückzahlung NACH dieser Funktion per transferFrom ein → genehmigen
        ArbitrageLib.approveExact(asset, address(POOL), debt);

        // Event VOR der Überweisung (Checks-Effects-Interactions-Muster). Die Swaps davor
        // gehen nur an fest eingetragene Router, und nur der Pool kann hier aufrufen.
        // forge-lint: disable-next-line(reentrancy-events)
        emit ArbitrageExecuted(asset, p.tokenOut, amount, premium, profit);

        // Gewinn sofort an den Owner – so liegt nie Kapital ungeschützt im Contract
        if (profit > 0) IERC20(asset).safeTransfer(owner(), profit);
        return true; // Aave erwartet true, sonst revert
    }

    // ───────────── Swaps ─────────────

    function _swapUniswap(address tokenIn, address tokenOut, uint24 fee, uint256 amountIn, uint256 minOut)
        internal
        returns (uint256 amountOut)
    {
        // Router darf genau amountIn abziehen (bei exactInput wird alles verbraucht → Allowance danach 0)
        ArbitrageLib.approveExact(tokenIn, address(uniswapRouter), amountIn);
        amountOut = uniswapRouter.exactInputSingle(
            IUniswapV3Router.ExactInputSingleParams({
                tokenIn: tokenIn,
                tokenOut: tokenOut,
                fee: fee,
                recipient: address(this),
                amountIn: amountIn,
                amountOutMinimum: minOut,
                sqrtPriceLimitX96: 0
            })
        );
    }

    function _swapAerodrome(
        address tokenIn,
        address tokenOut,
        bool stable,
        uint256 amountIn,
        uint256 minOut,
        uint256 deadline
    ) internal returns (uint256 amountOut) {
        if (address(aerodromeRouter) == address(0)) revert DexNotConfigured();
        ArbitrageLib.approveExact(tokenIn, address(aerodromeRouter), amountIn);

        IAerodromeRouter.Route[] memory routes = new IAerodromeRouter.Route[](1);
        routes[0] = IAerodromeRouter.Route({from: tokenIn, to: tokenOut, stable: stable, factory: aerodromeFactory});

        uint256[] memory amounts = aerodromeRouter.swapExactTokensForTokens(amountIn, minOut, routes, address(this), deadline);
        amountOut = amounts[amounts.length - 1];
    }

    // ───────────── Notfall: steckengebliebene Mittel retten ─────────────

    /// @notice Owner holt ERC20-Tokens aus dem Contract (amount = 0 → kompletter Bestand).
    function withdrawToken(address token, uint256 amount) external onlyOwner {
        if (amount == 0) amount = IERC20(token).balanceOf(address(this));
        emit Withdrawn(token, owner(), amount);
        IERC20(token).safeTransfer(owner(), amount);
    }

    /// @notice Owner holt ETH aus dem Contract.
    /// @dev Der Contract hat absichtlich keine receive()-Funktion, normale ETH-Überweisungen
    ///      scheitern also. ETH kann aber trotzdem "erzwungen" ankommen (z. B. selfdestruct
    ///      eines anderen Contracts) – dafür gibt es diese Funktion.
    function withdrawETH() external onlyOwner {
        uint256 bal = address(this).balance;
        emit Withdrawn(address(0), owner(), bal);
        (bool ok,) = owner().call{value: bal}("");
        if (!ok) revert EthTransferFailed();
    }
}
