// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Curve-Pools: Tausch über Coin-INDIZES statt Adressen
/// @notice Zwei Generationen mit unterschiedlichen Index-Typen:
///   - Stableswap (z. B. 4pool USDC/USDbC/axlUSDC/crvUSD): int128
///   - Cryptoswap / NG (z. B. WETH/cbETH):                  uint256
///   exchange_underlying tauscht die "Basis"-Tokens eines Metapools/Lending-Pools.
interface ICurvePoolInt128 {
    function exchange(int128 i, int128 j, uint256 dx, uint256 minDy) external returns (uint256);
    function exchange_underlying(int128 i, int128 j, uint256 dx, uint256 minDy) external returns (uint256);
}

interface ICurvePoolUint256 {
    function exchange(uint256 i, uint256 j, uint256 dx, uint256 minDy) external returns (uint256);
}
