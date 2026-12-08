// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Klassischer Uniswap-V3-SwapRouter MIT deadline im Struct
/// @notice So sehen die Router von PancakeSwap V3 und SushiSwap V3 auf Base aus.
///         Uniswap selbst nutzt auf Base den SwapRouter02 OHNE deadline (IUniswapV3Router).
/// @dev On-chain geprüft (Selector 0x414bf389 im Bytecode):
///      PancakeSwap V3: 0x1b81D678ffb9C0263b24A97847620C99d213eB14
///      SushiSwap V3:   0xFB7eF66a7e61224DD6FcD0D7d9C3be5C8B049b9f
interface ISwapRouterV3 {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}
