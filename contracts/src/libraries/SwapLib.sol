// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

import {IUniswapV3Router} from "../interfaces/IUniswapV3Router.sol";
import {ISwapRouterV3} from "../interfaces/ISwapRouterV3.sol";
import {IAerodromeRouter} from "../interfaces/IAerodromeRouter.sol";
import {ISlipstreamRouter} from "../interfaces/ISlipstreamRouter.sol";
import {IUniswapV2Router} from "../interfaces/IUniswapV2Router.sol";
import {ICurvePoolInt128, ICurvePoolUint256} from "../interfaces/ICurvePool.sol";
import {ArbitrageLib} from "./ArbitrageLib.sol";

/// @title Ein Swap über einen beliebigen unterstützten DEX
/// @notice Gleiche Logik, gleiche Enum-Reihenfolge und gleiches Hop-Struct wie in FlashLoanArbitrage.sol –
///         so funktioniert bot/route_encoder.py für beide Contracts. FlashLoanArbitrage selbst bleibt
///         unverändert (eigene Kopie), damit sich dessen geprüfter Bytecode nicht ändert.
/// @dev Der Aufrufer MUSS vorher prüfen, dass h.target freigeschaltet ist.
library SwapLib {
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

    // forge-lint: disable-start(calls-loop, unused-return)

    /// @dev Führt einen Hop aus. Der Output wird über die Bestandsänderung gemessen statt über
    ///      Rückgabewerte – das funktioniert für jeden DEX gleich (manche Curve-Pools geben nichts zurück).
    function swap(Hop memory h, uint256 amountIn, uint256 deadline) internal returns (uint256 amountOut) {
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
}
