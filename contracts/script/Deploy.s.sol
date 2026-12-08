// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {FlashLoanArbitrage} from "../src/FlashLoanArbitrage.sol";
import {BaseAddresses as B} from "../src/libraries/BaseAddresses.sol";

/// @title Deployment von FlashLoanArbitrage
/// @notice Wählt die Adressen automatisch anhand der Chain ID des RPC.
///
/// 1) Trockenlauf (simuliert nur, sendet nichts):
///      forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia
/// 2) Wirklich deployen (kostet Testnet-ETH):
///      forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia --broadcast
///
/// PRIVATE_KEY und BASE_SEPOLIA_RPC_URL kommen aus der .env (Foundry lädt sie automatisch;
/// "base_sepolia" ist in foundry.toml unter [rpc_endpoints] definiert).
contract Deploy is Script {
    function run() external returns (FlashLoanArbitrage arb) {
        // vm.envUint liest die Variable als Zahl – ein Private Key ist eine 256-Bit-Zahl.
        uint256 deployerKey = vm.envUint("PRIVATE_KEY");
        address deployer = vm.addr(deployerKey);

        (address provider, address balancerVault, address[] memory targets) = _addressesFor(block.chainid);

        // Sicherheitsbremse: Mainnet nur mit ausdrücklicher Bestätigung
        if (block.chainid == B.MAINNET_CHAIN_ID) {
            require(vm.envOr("CONFIRM_MAINNET", false), "Mainnet-Deploy: CONFIRM_MAINNET=true setzen");
        }

        console.log("Chain ID:        ", block.chainid);
        console.log("Deployer/Owner:  ", deployer);
        console.log("Deployer-Balance:", deployer.balance);
        console.log("Freigeschaltete Router/Pools:", targets.length);
        if (balancerVault == address(0)) {
            console.log("HINWEIS: Kein Balancer auf dieser Chain - nur Aave-Flash-Loans moeglich.");
        }

        // Alles zwischen start/stopBroadcast wird als echte Transaktion gesendet (mit --broadcast)
        vm.startBroadcast(deployerKey);
        arb = new FlashLoanArbitrage(provider, balancerVault, deployer, targets);
        vm.stopBroadcast();

        console.log("FlashLoanArbitrage deployt bei:", address(arb));
        console.log("Aave Pool:                     ", address(arb.POOL()));
    }

    /// @dev Pro Chain: Aave-Provider, Balancer-Vault und die Liste freigeschalteter Swap-Ziele.
    function _addressesFor(uint256 chainId)
        internal
        pure
        returns (address provider, address balancerVault, address[] memory targets)
    {
        if (chainId == B.SEPOLIA_CHAIN_ID) {
            // Auf Base Sepolia gibt es nur Uniswap V3 (kein Aerodrome, kein Balancer)
            targets = new address[](1);
            targets[0] = B.SEPOLIA_UNISWAP_V3_ROUTER;
            return (B.SEPOLIA_AAVE_ADDRESSES_PROVIDER, address(0), targets);
        }
        if (chainId == B.MAINNET_CHAIN_ID) {
            targets = new address[](8);
            targets[0] = B.UNISWAP_V3_ROUTER;
            targets[1] = B.PANCAKESWAP_V3_ROUTER;
            targets[2] = B.SUSHISWAP_V3_ROUTER;
            targets[3] = B.AERODROME_ROUTER;
            targets[4] = B.AERODROME_CL_ROUTER;
            targets[5] = B.BASESWAP_ROUTER;
            targets[6] = B.CURVE_4POOL;
            targets[7] = B.CURVE_CBETH_WETH;
            return (B.AAVE_ADDRESSES_PROVIDER, B.BALANCER_VAULT, targets);
        }
        revert("Unbekannte Chain - nur Base (8453) und Base Sepolia (84532)");
    }
}
