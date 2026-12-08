// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Uniswap-V2-Router (BaseSwap und andere V2-Forks)
/// @dev BaseSwap: 0x327Df1E6de05895d2ab08513aaDD9313Fe505d86 (Selector 0x38ed1739 on-chain geprüft)
interface IUniswapV2Router {
    /// @param path Token-Pfad, z. B. [WETH, USDC]; amounts[i] = Menge nach Schritt i
    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts);
}
