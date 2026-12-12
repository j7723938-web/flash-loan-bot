// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console} from "forge-std/Test.sol";
import {IPool} from "@aave/core-v3/contracts/interfaces/IPool.sol";
import {IPoolAddressesProvider} from "@aave/core-v3/contracts/interfaces/IPoolAddressesProvider.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {LiquidationExecutor as LE} from "../src/LiquidationExecutor.sol";
import {SwapLib} from "../src/libraries/SwapLib.sol";
import {IMorpho, IMorphoOracle, MarketParams} from "../src/interfaces/IMorpho.sol";
import {BaseAddresses as B} from "../src/libraries/BaseAddresses.sol";

interface IAaveOracleView {
    function getAssetPrice(address asset) external view returns (uint256);
}

/// @notice Fork-Tests gegen die ECHTEN Aave-, Morpho-, Balancer- und Uniswap-Contracts (nur lokal):
///        BASE_FORK_URL=https://base-rpc.publicnode.com forge test --match-contract LiquidationExecutorFork -vv
/// @dev Nur der Oracle-Preis des Collaterals wird per vm.mockCall gesenkt, damit eine frisch angelegte
///      Position unter Health Factor 1 fällt. Der DEX-Preis bleibt dabei gleich – die hier gemessenen
///      GEWINNE sind deshalb zu hoch und kein Maß für echte Liquidationen. Bewiesen wird die Mechanik.
contract LiquidationExecutorForkTest is Test {
    using SafeERC20 for IERC20;

    /// cbBTC/USDC, LLTV 86 % – der größte Morpho-Market auf Base
    bytes32 internal constant MORPHO_CBBTC_USDC = 0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836;

    LE internal liq;
    IMorpho internal morpho = IMorpho(B.MORPHO_BLUE);
    address internal owner = makeAddr("owner");
    address internal borrower = makeAddr("borrower");

    function setUp() public {
        string memory url = vm.envOr("BASE_FORK_URL", string(""));
        if (bytes(url).length == 0) {
            vm.skip(true);
            return;
        }
        vm.createSelectFork(url);
        assertEq(block.chainid, B.MAINNET_CHAIN_ID);
        address[] memory targets = new address[](2);
        targets[0] = B.UNISWAP_V3_ROUTER;
        targets[1] = B.AERODROME_CL_ROUTER;
        liq = new LE(B.AAVE_ADDRESSES_PROVIDER, B.BALANCER_VAULT, B.MORPHO_BLUE, owner, targets);
    }

    // ───────── Positionen aufbauen und unter Wasser drücken ─────────

    function _openAavePosition() internal returns (uint256 debt) {
        IPool pool = IPool(B.AAVE_POOL);
        deal(B.WETH, borrower, 5 ether);
        vm.startPrank(borrower);
        IERC20(B.WETH).forceApprove(address(pool), 5 ether);
        pool.supply(B.WETH, 5 ether, borrower, 0);
        (,, uint256 availableBase,,,) = pool.getUserAccountData(borrower);
        debt = availableBase / 100 * 99 / 100; // 8 → 6 Dezimalstellen, 99 % des Rahmens
        pool.borrow(B.USDC, debt, 2, 0, borrower);
        vm.stopPrank();

        // LTV 81 % → Liquidationsschwelle 84 %: 6 % Preisrückgang reicht
        address oracle = IPoolAddressesProvider(B.AAVE_ADDRESSES_PROVIDER).getPriceOracle();
        uint256 price = IAaveOracleView(oracle).getAssetPrice(B.WETH);
        vm.mockCall(oracle, abi.encodeCall(IAaveOracleView.getAssetPrice, (B.WETH)), abi.encode(price * 94 / 100));
        (,,,,, uint256 hf) = pool.getUserAccountData(borrower);
        assertLt(hf, 1e18, "Position muss liquidierbar sein");
        console.log("Health Factor vorher (1e18):", hf);
    }

    function _openMorphoPosition() internal returns (MarketParams memory m, uint256 shares, uint256 debt) {
        m = morpho.idToMarketParams(MORPHO_CBBTC_USDC);
        assertEq(m.loanToken, B.USDC);
        assertEq(m.collateralToken, B.CBBTC);
        uint256 coll = 0.1e8;
        uint256 price = IMorphoOracle(m.oracle).price();
        debt = coll * price / 1e36 * 85 / 100; // LLTV ist 86 %
        deal(B.CBBTC, borrower, coll);
        vm.startPrank(borrower);
        IERC20(B.CBBTC).forceApprove(address(morpho), coll);
        morpho.supplyCollateral(m, coll, borrower, "");
        morpho.borrow(m, debt, 0, borrower, borrower);
        vm.stopPrank();
        (, uint128 s,) = morpho.position(MORPHO_CBBTC_USDC, borrower);
        shares = s;
        vm.mockCall(m.oracle, abi.encodeCall(IMorphoOracle.price, ()), abi.encode(price * 97 / 100));
    }

    function _params(address collateral, uint24 fee) internal view returns (LE.LiquidationParams memory p) {
        p.collateralToken = collateral;
        p.borrower = borrower;
        p.deadline = block.timestamp + 60;
        p.hops = new SwapLib.Hop[](1);
        p.hops[0].dex = SwapLib.DexType.UNISWAP_V3_ROUTER02;
        p.hops[0].target = B.UNISWAP_V3_ROUTER;
        p.hops[0].tokenIn = collateral;
        p.hops[0].tokenOut = B.USDC;
        p.hops[0].fee = fee;
    }

    function _run(string memory name, LE.LiquidationType kind, LE.FlashSource src, uint256 amount, bytes memory data)
        internal
        returns (uint256 repaid)
    {
        uint256 profit;
        uint256 received;
        uint256 gasBefore = gasleft();
        vm.prank(owner);
        (profit, repaid, received) = liq.executeLiquidation(kind, B.USDC, amount, src, data);
        console.log(name, "Gas (ca.):", gasBefore - gasleft());
        console.log("   Profit (USDC 1e6), zurueckgezahlt, Collateral:", profit, repaid, received);
        assertGt(profit, 0);
        assertEq(IERC20(B.USDC).balanceOf(owner), profit);
        assertEq(IERC20(B.USDC).balanceOf(address(liq)), 0);
    }

    // ───────── Tests ─────────

    function testAaveLiquidation_Fork() public {
        uint256 debt = _openAavePosition();
        uint256 repaid = _run(
            "Aave-Liq, Aave-Flash",
            LE.LiquidationType.AAVE_V3,
            LE.FlashSource.AAVE,
            debt / 2,
            abi.encode(_params(B.WETH, 500))
        );
        assertApproxEqAbs(repaid, debt / 2, 2);
        (,,,,, uint256 hf) = IPool(B.AAVE_POOL).getUserAccountData(borrower);
        console.log("Health Factor nachher (1e18):", hf);
    }

    /// Position über 2000 $ und HF > 0,95 → Aave nimmt höchstens 50 %, der Rest geht zurück an Morpho
    function testAaveLiquidation_MorphoFlash_CloseFactor_Fork() public {
        uint256 debt = _openAavePosition();
        uint256 repaid = _run(
            "Aave-Liq, Morpho-Flash",
            LE.LiquidationType.AAVE_V3,
            LE.FlashSource.MORPHO,
            debt,
            abi.encode(_params(B.WETH, 500))
        );
        assertApproxEqRel(repaid, debt / 2, 0.001e18);
    }

    function testBalancerFlashLoan_Fork() public {
        uint256 debt = _openAavePosition();
        _run(
            "Aave-Liq, Balancer-Flash",
            LE.LiquidationType.AAVE_V3,
            LE.FlashSource.BALANCER,
            debt / 2,
            abi.encode(_params(B.WETH, 500))
        );
    }

    function testMorphoLiquidation_Fork() public {
        (MarketParams memory m, uint256 shares, uint256 debt) = _openMorphoPosition();
        LE.LiquidationParams memory p = _params(B.CBBTC, 500);
        p.market = m;
        p.repaidShares = shares;
        _run(
            "Morpho-Liq, Morpho-Flash", LE.LiquidationType.MORPHO_BLUE, LE.FlashSource.MORPHO, debt + 10, abi.encode(p)
        );
        (, uint128 left,) = morpho.position(MORPHO_CBBTC_USDC, borrower);
        assertEq(left, 0, "Schuld komplett getilgt");
    }

    function testCollateralSwapViaUniswap_Fork() public {
        uint256 debt = _openAavePosition();
        LE.LiquidationParams memory p = _params(B.WETH, 500);
        // Slippage-Schutz greift mit echten Kursen
        p.hops[0].minAmountOut = type(uint128).max;
        vm.prank(owner);
        vm.expectPartialRevert(LE.InsufficientHopOutput.selector);
        liq.executeLiquidation(LE.LiquidationType.AAVE_V3, B.USDC, debt / 2, LE.FlashSource.MORPHO, abi.encode(p));
    }

    /// Gesunde Position: Aave lehnt ab, nichts passiert
    function testHealthyPositionReverts_Fork() public {
        uint256 debt = _openAavePosition();
        vm.clearMockedCalls();
        bytes memory data = abi.encode(_params(B.WETH, 500));
        vm.prank(owner);
        vm.expectRevert();
        liq.executeLiquidation(LE.LiquidationType.AAVE_V3, B.USDC, debt / 2, LE.FlashSource.MORPHO, data);
    }
}
