// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title Bekannte Contract-Adressen auf Base
/// @notice Alle Adressen wurden am 2026-12-07 on-chain gegen die öffentlichen RPCs geprüft
///         (z. B. provider.getPool(), router.factory(), token.symbol()).
/// @dev Eine Library mit `constant`s kostet beim Deployment nichts extra:
///      Der Compiler setzt die Werte direkt in den Bytecode ein.
library BaseAddresses {
    // ───────────── Base Mainnet (Chain ID 8453) ─────────────
    uint256 internal constant MAINNET_CHAIN_ID = 8453;

    // Aave V3 – der AddressesProvider ist der stabile "Einstiegspunkt";
    // die Pool-Adresse fragt man darüber ab (sie könnte sich durch Upgrades ändern).
    address internal constant AAVE_ADDRESSES_PROVIDER = 0xe20fCBdBfFC4Dd138cE8b2E6FBb6CB49777ad64D;
    address internal constant AAVE_POOL = 0xA238Dd80C259a72e81d7e4664a9801593F98d1c5;

    address internal constant UNISWAP_V3_FACTORY = 0x33128a8fC17869897dcE68Ed026d694621f6FDfD;
    address internal constant UNISWAP_V3_ROUTER = 0x2626664c2603336E57B271c5C0b26F421741e481; // SwapRouter02
    address internal constant UNISWAP_V3_QUOTER_V2 = 0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a;

    address internal constant AERODROME_ROUTER = 0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43;
    address internal constant AERODROME_FACTORY = 0x420DD381b31aEf6683db6B902084cB0FFECe40Da;
    address internal constant AERODROME_CL_ROUTER = 0xBE6D8f0d05cC4be24d5167a3eF062215bE6D18a5; // Slipstream

    // v2: weitere DEXes (on-chain geprüft am 2026-12-08)
    address internal constant PANCAKESWAP_V3_ROUTER = 0x1b81D678ffb9C0263b24A97847620C99d213eB14; // mit deadline
    address internal constant SUSHISWAP_V3_ROUTER = 0xFB7eF66a7e61224DD6FcD0D7d9C3be5C8B049b9f; // mit deadline
    address internal constant BASESWAP_ROUTER = 0x327Df1E6de05895d2ab08513aaDD9313Fe505d86; // Uniswap-V2-Fork
    address internal constant CURVE_4POOL = 0xf6C5F01C7F3148891ad0e19DF78743D31E390D1f; // USDC/USDbC/axlUSDC/crvUSD
    address internal constant CURVE_CBETH_WETH = 0x11C1fBd4b3De66bC0565779b35171a6CF3E71f59; // [WETH, cbETH]

    // Balancer V2 Vault: Flash Loans mit 0 % Gebühr (gleiche Adresse auf vielen Chains)
    address internal constant BALANCER_VAULT = 0xBA12222222228d8Ba445958a75a0704d566BF2C8;

    // v3: Morpho Blue – Lending und zugleich Flash Loans mit 0 % Gebühr (on-chain geprüft am 2026-12-12)
    address internal constant MORPHO_BLUE = 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb;
    address internal constant CBBTC = 0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf;

    address internal constant WETH = 0x4200000000000000000000000000000000000006;
    address internal constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    address internal constant USDBC = 0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA;
    address internal constant DAI = 0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb;
    address internal constant CBETH = 0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22;

    // ───────────── Base Sepolia (Chain ID 84532) ─────────────
    uint256 internal constant SEPOLIA_CHAIN_ID = 84532;

    address internal constant SEPOLIA_AAVE_ADDRESSES_PROVIDER = 0xE4C23309117Aa30342BFaae6c95c6478e0A4Ad00;
    address internal constant SEPOLIA_AAVE_POOL = 0x8bAB6d1b75f19e9eD9fCe8b9BD338844fF79aE27;

    address internal constant SEPOLIA_UNISWAP_V3_FACTORY = 0x4752ba5DBc23f44D87826276BF6Fd6b1C372aD24;
    address internal constant SEPOLIA_UNISWAP_V3_ROUTER = 0x94cC0AaC535CCDB3C01d6787D6413C739ae12bc4;

    // Aerodrome ist auf Base Sepolia NICHT deployt (Codegröße an der Mainnet-Adresse = 0).
    // Für Sepolia-Tests muss man einen eigenen Router angeben oder address(0) lassen.
    address internal constant SEPOLIA_AERODROME_ROUTER = address(0);
    address internal constant SEPOLIA_AERODROME_FACTORY = address(0);
}
