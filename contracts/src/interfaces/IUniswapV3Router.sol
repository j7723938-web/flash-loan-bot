// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Interface für den Uniswap V3 SwapRouter02 auf Base
/// @notice Auf Base ist nur "SwapRouter02" deployt (nicht der ältere SwapRouter).
///         Wichtiger Unterschied: exactInputSingle hat hier KEIN deadline-Feld.
///         Die Deadline prüfen wir deshalb selbst im Arbitrage-Contract.
/// @dev Base Mainnet: 0x2626664c2603336E57B271c5C0b26F421741e481
///      Base Sepolia: 0x94cC0AaC535CCDB3C01d6787D6413C739ae12bc4
///      (beide on-chain geprüft: router.factory() == Uniswap V3 Factory)
interface IUniswapV3Router {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee; // Fee-Tier des Pools in Hundertstel-Basispunkten: 100 = 0,01 %, 500 = 0,05 %, 3000 = 0,3 %
        address recipient; // wer die Output-Tokens bekommt
        uint256 amountIn; // exakt so viele Input-Tokens werden verkauft
        uint256 amountOutMinimum; // Slippage-Schutz: weniger Output → revert
        uint160 sqrtPriceLimitX96; // 0 = kein Preislimit
    }

    /// @notice Tauscht eine feste Menge tokenIn gegen möglichst viel tokenOut (ein Pool).
    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);

    function factory() external view returns (address);
}
