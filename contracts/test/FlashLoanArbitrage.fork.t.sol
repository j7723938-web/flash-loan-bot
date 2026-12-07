// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {FlashLoanArbitrage} from "../src/FlashLoanArbitrage.sol";
import {ArbitrageLib} from "../src/libraries/ArbitrageLib.sol";
import {BaseAddresses as B} from "../src/libraries/BaseAddresses.sol";

/// @notice Fork-Test: Foundry kopiert den aktuellen Zustand von Base Mainnet in eine lokale
///         Simulation. Wir benutzen die ECHTEN Aave-, Uniswap- und Aerodrome-Contracts,
///         aber es fließt kein echtes Geld – alles passiert nur lokal.
/// @dev Läuft nur, wenn BASE_FORK_URL gesetzt ist, sonst wird er übersprungen:
///        BASE_FORK_URL=https://mainnet.base.org forge test --match-contract Fork -vvv
contract FlashLoanArbitrageForkTest is Test {
    FlashLoanArbitrage internal arb;
    address internal owner = makeAddr("owner");

    function setUp() public {
        string memory url = vm.envOr("BASE_FORK_URL", string(""));
        if (bytes(url).length == 0) {
            vm.skip(true);
            return;
        }
        vm.createSelectFork(url);
        assertEq(block.chainid, B.MAINNET_CHAIN_ID);

        arb = new FlashLoanArbitrage(
            B.AAVE_ADDRESSES_PROVIDER, B.UNISWAP_V3_ROUTER, B.AERODROME_ROUTER, B.AERODROME_FACTORY, owner
        );
    }

    function test_Fork_PoolResolvedFromProvider() public view {
        assertEq(address(arb.POOL()), B.AAVE_POOL);
    }

    /// Echter Flash Loan über 1 WETH: Uniswap (0,05 %) → Aerodrome (volatile).
    /// Normalerweise ist der Markt effizient → InsufficientProfit. Entscheidend:
    /// Dieser Fehler kann erst NACH beiden echten Swaps auftreten – der Test beweist
    /// also, dass Aave-Callback und beide Router-Integrationen funktionieren.
    function test_Fork_RealFlashLoanRoundTrip() public {
        FlashLoanArbitrage.ArbParams memory p = FlashLoanArbitrage.ArbParams({
            tokenOut: B.USDC,
            uniswapFee: 500,
            aerodromeStable: false,
            uniswapFirst: true,
            minOutFirstSwap: 0,
            minProfit: 0,
            deadline: block.timestamp + 60
        });

        vm.prank(owner);
        uint256 gasBefore = gasleft();
        try arb.requestFlashLoan(B.WETH, 1 ether, p) {
            console.log("Profitabel! Gewinn (wei):", IERC20(B.WETH).balanceOf(owner));
            assertGt(IERC20(B.WETH).balanceOf(owner), 0);
        } catch (bytes memory err) {
            assertEq(bytes4(err), ArbitrageLib.InsufficientProfit.selector, "unerwarteter Fehler");
            (uint256 balanceAfter, uint256 required) = abi.decode(_stripSelector(err), (uint256, uint256));
            console.log("Unprofitabel (erwartet). Zurueck (wei):", balanceAfter);
            console.log("Benoetigt (wei):                       ", required);
        }
        console.log("Gas verbraucht (ca.):", gasBefore - gasleft());
    }

    function _stripSelector(bytes memory err) internal pure returns (bytes memory out) {
        out = new bytes(err.length - 4);
        for (uint256 i = 0; i < out.length; i++) {
            out[i] = err[i + 4];
        }
    }
}
