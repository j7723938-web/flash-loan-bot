// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Interface für den Aerodrome Router (Velodrome-V2-Fork) auf Base
/// @dev Base Mainnet: 0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43
///      PoolFactory:   0x420DD381b31aEf6683db6B902084cB0FFECe40Da (= router.defaultFactory())
///      ⚠️ Auf Base Sepolia gibt es KEIN offizielles Aerodrome-Deployment.
interface IAerodromeRouter {
    /// @notice Ein Hop einer Swap-Route.
    /// @dev stable = true  → Stableswap-Kurve (für gleichwertige Tokens, z. B. USDC/USDbC)
    ///      stable = false → klassische x*y=k-Kurve (volatile Paare, z. B. WETH/USDC)
    ///      factory        → normalerweise defaultFactory()
    struct Route {
        address from;
        address to;
        bool stable;
        address factory;
    }

    /// @notice Tauscht exakt amountIn entlang der Route; revert, wenn Output < amountOutMin.
    /// @return amounts Menge nach jedem Hop; amounts[amounts.length - 1] = Endbetrag
    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        Route[] calldata routes,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts);

    /// @notice Angebot (Quote) ohne zu tauschen – praktisch für den Off-Chain-Bot.
    function getAmountsOut(uint256 amountIn, Route[] memory routes) external view returns (uint256[] memory amounts);

    function defaultFactory() external view returns (address);
}
