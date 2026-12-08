// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {FlashLoanArbitrage} from "../src/FlashLoanArbitrage.sol";
import {ArbitrageLib} from "../src/libraries/ArbitrageLib.sol";
import {BaseAddresses as B} from "../src/libraries/BaseAddresses.sol";

/// @notice Fork-Test: Foundry kopiert den aktuellen Zustand von Base Mainnet in eine lokale
///         Simulation. Wir benutzen die ECHTEN Aave-, Balancer- und DEX-Contracts,
///         aber es fließt kein echtes Geld – alles passiert nur lokal.
/// @dev Läuft nur, wenn BASE_FORK_URL gesetzt ist, sonst wird er übersprungen:
///        BASE_FORK_URL=https://mainnet.base.org forge test --match-contract Fork -vv
///
/// Jeder Test führt einen echten Flash Loan mit echten Swaps aus. Der Markt ist meist
/// effizient → erwartetes Ergebnis ist InsufficientProfit. Dieser Fehler kann aber erst NACH
/// allen Swaps auftreten – der Test beweist also, dass jede Router-Integration funktioniert.
/// (CURVE_UNDERLYING wird nur im Unit-Test geprüft: auf Base ist kein passender Pool bekannt.)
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

        address[] memory targets = new address[](8);
        targets[0] = B.UNISWAP_V3_ROUTER;
        targets[1] = B.PANCAKESWAP_V3_ROUTER;
        targets[2] = B.SUSHISWAP_V3_ROUTER;
        targets[3] = B.AERODROME_ROUTER;
        targets[4] = B.AERODROME_CL_ROUTER;
        targets[5] = B.BASESWAP_ROUTER;
        targets[6] = B.CURVE_4POOL;
        targets[7] = B.CURVE_CBETH_WETH;
        arb = new FlashLoanArbitrage(B.AAVE_ADDRESSES_PROVIDER, B.BALANCER_VAULT, owner, targets);
    }

    // ───────── Hilfsfunktionen ─────────

    function _hop(FlashLoanArbitrage.DexType dex, address target, address tin, address tout)
        internal
        pure
        returns (FlashLoanArbitrage.Hop memory h)
    {
        h.dex = dex;
        h.target = target;
        h.tokenIn = tin;
        h.tokenOut = tout;
        h.factory = B.AERODROME_FACTORY;
    }

    /// Führt die Route aus; akzeptiert Gewinn ODER InsufficientProfit, jeder andere Fehler lässt den Test scheitern.
    function _run(
        string memory name,
        FlashLoanArbitrage.FlashSource src,
        uint256 amount,
        FlashLoanArbitrage.Hop[] memory hops
    ) internal {
        FlashLoanArbitrage.ArbParams memory p =
            FlashLoanArbitrage.ArbParams({hops: hops, minProfit: 0, deadline: block.timestamp + 60});
        vm.prank(owner);
        uint256 gasBefore = gasleft();
        try arb.executeArbitrage(src, B.WETH, amount, p) {
            console.log(name, "-> PROFITABEL, Gewinn (wei):", IERC20(B.WETH).balanceOf(owner));
        } catch (bytes memory err) {
            assertEq(
                bytes4(err), ArbitrageLib.InsufficientProfit.selector, string.concat(name, ": unerwarteter Fehler")
            );
            (uint256 balanceAfter, uint256 required) = abi.decode(_stripSelector(err), (uint256, uint256));
            console.log(name, "-> unprofitabel (erwartet), Fehlbetrag (wei):", required - balanceAfter);
        }
        console.log("   Gas (ca.):", gasBefore - gasleft());
    }

    function _stripSelector(bytes memory err) internal pure returns (bytes memory out) {
        out = new bytes(err.length - 4);
        for (uint256 i = 0; i < out.length; i++) {
            out[i] = err[i + 4];
        }
    }

    // ───────── Tests ─────────

    function test_Fork_PoolResolvedFromProvider() public view {
        assertEq(address(arb.POOL()), B.AAVE_POOL);
    }

    /// Uniswap V3 (Router02) → Aerodrome V2, Aave-Flash-Loan
    function test_Fork_Direct_Aave() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](2);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, B.UNISWAP_V3_ROUTER, B.WETH, B.USDC);
        hops[0].fee = 500;
        hops[1] = _hop(FlashLoanArbitrage.DexType.AERODROME_V2, B.AERODROME_ROUTER, B.USDC, B.WETH);
        _run("Uniswap->Aerodrome (Aave)", FlashLoanArbitrage.FlashSource.AAVE, 1 ether, hops);
    }

    /// Gleiche Route mit Balancer-Flash-Loan (0 % Gebühr)
    function test_Fork_Direct_Balancer() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](2);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, B.UNISWAP_V3_ROUTER, B.WETH, B.USDC);
        hops[0].fee = 500;
        hops[1] = _hop(FlashLoanArbitrage.DexType.AERODROME_V2, B.AERODROME_ROUTER, B.USDC, B.WETH);
        _run("Uniswap->Aerodrome (Balancer)", FlashLoanArbitrage.FlashSource.BALANCER, 1 ether, hops);
    }

    /// Dreieck: PancakeSwap V3 → Curve 4pool (int128) → SushiSwap V3
    function test_Fork_Triangle_Pancake_Curve_Sushi() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](3);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER, B.PANCAKESWAP_V3_ROUTER, B.WETH, B.USDC);
        hops[0].fee = 500;
        hops[1] = _hop(FlashLoanArbitrage.DexType.CURVE_INT128, B.CURVE_4POOL, B.USDC, B.USDBC);
        hops[1].i = 0; // 4pool-Coins: [USDC, USDbC, axlUSDC, crvUSD]
        hops[1].j = 1;
        hops[2] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER, B.SUSHISWAP_V3_ROUTER, B.USDBC, B.WETH);
        hops[2].fee = 500;
        _run("Pancake->Curve->Sushi", FlashLoanArbitrage.FlashSource.AAVE, 0.1 ether, hops);
    }

    /// Aerodrome Slipstream → BaseSwap (Uniswap-V2-Fork)
    function test_Fork_Slipstream_BaseSwap() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](2);
        hops[0] = _hop(FlashLoanArbitrage.DexType.AERODROME_CL, B.AERODROME_CL_ROUTER, B.WETH, B.USDC);
        hops[0].tickSpacing = 100;
        hops[1] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V2, B.BASESWAP_ROUTER, B.USDC, B.WETH);
        _run("Slipstream->BaseSwap", FlashLoanArbitrage.FlashSource.AAVE, 0.1 ether, hops);
    }

    /// Curve cbETH/WETH (uint256-Indizes) → Uniswap V3
    function test_Fork_CurveCrypto_Uniswap() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](2);
        hops[0] = _hop(FlashLoanArbitrage.DexType.CURVE_UINT256, B.CURVE_CBETH_WETH, B.WETH, B.CBETH);
        hops[0].i = 0; // Coins: [WETH, cbETH]
        hops[0].j = 1;
        hops[1] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, B.UNISWAP_V3_ROUTER, B.CBETH, B.WETH);
        hops[1].fee = 500;
        _run("Curve(cbETH)->Uniswap", FlashLoanArbitrage.FlashSource.AAVE, 0.1 ether, hops);
    }
}
