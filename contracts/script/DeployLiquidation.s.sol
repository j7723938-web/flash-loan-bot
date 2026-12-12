// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {LiquidationExecutor} from "../src/LiquidationExecutor.sol";
import {BaseAddresses as B} from "../src/libraries/BaseAddresses.sol";

/// @title Deployment von LiquidationExecutor (nur Base Mainnet – auf Sepolia fehlen Morpho-Markets und DEXes)
/// @notice Zum SIMULIEREN ist kein Deployment nötig (der Bot nutzt State-Overrides).
///
/// Trockenlauf (sendet nichts):
///   CONFIRM_MAINNET=true forge script contracts/script/DeployLiquidation.s.sol --rpc-url base
/// Wirklich deployen (kostet echtes ETH): zusätzlich --broadcast
/// Danach die Adresse als LIQUIDATION_CONTRACT_ADDRESS in die .env eintragen.
contract DeployLiquidation is Script {
    function run() external returns (LiquidationExecutor liq) {
        require(block.chainid == B.MAINNET_CHAIN_ID, "Nur Base Mainnet");
        require(vm.envOr("CONFIRM_MAINNET", false), "Mainnet-Deploy: CONFIRM_MAINNET=true setzen");
        uint256 deployerKey = vm.envUint("PRIVATE_KEY");
        address deployer = vm.addr(deployerKey);

        // Gleiche Liste wie swap_targets() in bot/liquidation/executor.py
        address[] memory targets = new address[](8);
        targets[0] = B.UNISWAP_V3_ROUTER;
        targets[1] = B.PANCAKESWAP_V3_ROUTER;
        targets[2] = B.SUSHISWAP_V3_ROUTER;
        targets[3] = B.AERODROME_ROUTER;
        targets[4] = B.AERODROME_CL_ROUTER;
        targets[5] = B.BASESWAP_ROUTER;
        targets[6] = B.CURVE_4POOL;
        targets[7] = B.CURVE_CBETH_WETH;

        console.log("Deployer/Owner:  ", deployer);
        console.log("Deployer-Balance:", deployer.balance);
        vm.startBroadcast(deployerKey);
        liq = new LiquidationExecutor(B.AAVE_ADDRESSES_PROVIDER, B.BALANCER_VAULT, B.MORPHO_BLUE, deployer, targets);
        vm.stopBroadcast();
        console.log("LiquidationExecutor:", address(liq));
    }
}
