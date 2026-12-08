// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Aerodrome Slipstream (Concentrated Liquidity) SwapRouter
/// @notice Wie Uniswap V3, aber Pools werden über tickSpacing statt Fee ausgewählt.
/// @dev Base Mainnet: 0xBE6D8f0d05cC4be24d5167a3eF062215bE6D18a5 (Selector 0xa026383e on-chain geprüft)
interface ISlipstreamRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        int24 tickSpacing;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}
