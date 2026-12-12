// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {LiquidationExecutor as LE} from "../src/LiquidationExecutor.sol";
import {ArbitrageLib} from "../src/libraries/ArbitrageLib.sol";
import {SwapLib} from "../src/libraries/SwapLib.sol";
import {MarketParams} from "../src/interfaces/IMorpho.sol";
import {IFlashLoanRecipient} from "../src/interfaces/IBalancerVault.sol";
import {
    MockERC20,
    MockAddressesProvider,
    MockLendingPool,
    MockMorpho,
    MockBalancerVault,
    MockUniswapRouter,
    MockAerodromeRouter
} from "./mocks/Mocks.sol";

/// @notice Unit-Tests mit Mocks. Szenario: Schuld 1000 USDC, Collateral WETH (Preis 2000 $),
///         Bonus 5 % → für 1000 USDC gibt es 0,525 WETH = 1050 USDC, also 50 USDC brutto.
contract LiquidationExecutorTest is Test {
    LE internal liq;
    MockLendingPool internal pool;
    MockMorpho internal morpho;
    MockBalancerVault internal vault;
    MockUniswapRouter internal uni;
    MockAerodromeRouter internal aero;
    MockERC20 internal weth;
    MockERC20 internal usdc;
    MockERC20 internal dai;

    address internal owner = makeAddr("owner");
    address internal stranger = makeAddr("stranger");
    address internal borrower = makeAddr("borrower");

    uint256 internal constant DEBT = 1000e6;

    function setUp() public {
        weth = new MockERC20("Wrapped Ether", "WETH", 18);
        usdc = new MockERC20("USD Coin", "USDC", 6);
        dai = new MockERC20("Dai", "DAI", 18);
        pool = new MockLendingPool();
        morpho = new MockMorpho();
        vault = new MockBalancerVault();
        uni = new MockUniswapRouter();
        aero = new MockAerodromeRouter();

        address[] memory targets = new address[](2);
        targets[0] = address(uni);
        targets[1] = address(aero);
        liq = new LE(address(new MockAddressesProvider(address(pool))), address(vault), address(morpho), owner, targets);

        // 0,525e18 wei / 1000e6 Einheiten × 1e18
        uint256 seizeRate = uint256(0.525e18) * 1e18 / DEBT;
        pool.configure(seizeRate, type(uint256).max);
        morpho.configure(seizeRate);
        // 1 WETH → 2000 USDC
        uni.setRate(address(weth), address(usdc), 2000e6);

        usdc.mint(address(pool), 1e15);
        usdc.mint(address(morpho), 1e15);
        usdc.mint(address(vault), 1e15);
    }

    // ───────── Hilfsfunktionen ─────────

    function _params() internal view returns (LE.LiquidationParams memory p) {
        p.collateralToken = address(weth);
        p.borrower = borrower;
        p.hops = new SwapLib.Hop[](1);
        p.hops[0] = _hop(address(uni), address(weth), address(usdc));
        p.deadline = block.timestamp + 60;
    }

    function _hop(address target, address tin, address tout) internal pure returns (SwapLib.Hop memory h) {
        h.dex = SwapLib.DexType.UNISWAP_V3_ROUTER02;
        h.target = target;
        h.tokenIn = tin;
        h.tokenOut = tout;
        h.fee = 500;
    }

    function _morphoParams() internal view returns (LE.LiquidationParams memory p) {
        p = _params();
        p.market = MarketParams(address(usdc), address(weth), address(1), address(2), 0.86e18);
        p.repaidShares = DEBT;
    }

    function _exec(LE.LiquidationType kind, LE.FlashSource src, uint256 amount, LE.LiquidationParams memory p)
        internal
        returns (uint256 profit, uint256 repaid, uint256 received)
    {
        vm.prank(owner);
        return liq.executeLiquidation(kind, address(usdc), amount, src, abi.encode(p));
    }

    function _assertClean() internal view {
        assertEq(usdc.balanceOf(address(liq)), 0, "USDC-Rest");
        assertEq(weth.balanceOf(address(liq)), 0, "WETH-Rest");
        assertEq(usdc.allowance(address(liq), address(pool)), 0, "Allowance Pool");
        assertEq(usdc.allowance(address(liq), address(morpho)), 0, "Allowance Morpho");
    }

    // ───────── Erfolgsfälle: jedes Protokoll × jede Flash-Quelle ─────────

    function test_Aave_AllFlashSources() public {
        uint256 total;
        for (uint8 s = 0; s < 3; s++) {
            (uint256 profit, uint256 repaid, uint256 received) =
                _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource(s), DEBT, _params());
            assertEq(repaid, DEBT);
            assertEq(received, 0.525 ether);
            assertEq(profit, s == 0 ? 49.5e6 : 50e6); // Aave: 0,05 % Gebühr
            total += profit;
            assertEq(usdc.balanceOf(owner), total);
            _assertClean();
        }
    }

    function test_Morpho_AllFlashSources() public {
        for (uint8 s = 0; s < 3; s++) {
            (uint256 profit, uint256 repaid,) =
                _exec(LE.LiquidationType.MORPHO_BLUE, LE.FlashSource(s), DEBT, _morphoParams());
            assertEq(repaid, DEBT);
            assertEq(profit, s == 0 ? 49.5e6 : 50e6);
            _assertClean();
        }
    }

    function test_Morpho_BySeizedAssets() public {
        LE.LiquidationParams memory p = _morphoParams();
        p.repaidShares = 0;
        p.seizedAssets = 0.2625 ether;
        (uint256 profit, uint256 repaid,) = _exec(LE.LiquidationType.MORPHO_BLUE, LE.FlashSource.MORPHO, DEBT, p);
        assertEq(repaid, 500e6); // Rest des Flash Loans ungenutzt zurück
        assertEq(profit, 25e6);
        _assertClean();
    }

    /// Aave nimmt nur die Hälfte (Close Factor) → der Rest des Flash Loans geht einfach zurück
    function test_Aave_CloseFactorCapsRepayment() public {
        pool.configure(pool.seizeRate(), DEBT / 2);
        (uint256 profit, uint256 repaid,) = _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, _params());
        assertEq(repaid, DEBT / 2);
        assertEq(profit, 25e6);
        _assertClean();
    }

    function test_TwoHopSwap() public {
        uni.setRate(address(weth), address(dai), 2000e18);
        aero.setRate(address(dai), address(usdc), 1e6);
        LE.LiquidationParams memory p = _params();
        p.hops = new SwapLib.Hop[](2);
        p.hops[0] = _hop(address(uni), address(weth), address(dai));
        p.hops[1] = _hop(address(aero), address(dai), address(usdc));
        p.hops[1].dex = SwapLib.DexType.AERODROME_V2;
        (uint256 profit,,) = _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
        assertEq(profit, 50e6);
        _assertClean();
    }

    /// Collateral = Schuld-Token (z. B. USDC gegen USDC): kein Swap nötig
    function test_SameToken_NoSwap() public {
        pool.configure(1.05e18, type(uint256).max);
        LE.LiquidationParams memory p = _params();
        p.collateralToken = address(usdc);
        p.hops = new SwapLib.Hop[](0);
        (uint256 profit,, uint256 received) = _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
        assertEq(profit, 50e6);
        assertEq(received, 1050e6);
        _assertClean();
    }

    /// Altbestand im Contract zählt nicht als Gewinn und wird nicht mit ausgezahlt
    function test_ExistingBalanceIsNotProfit() public {
        usdc.mint(address(liq), 7e6);
        (uint256 profit,,) = _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.BALANCER, DEBT, _params());
        assertEq(profit, 50e6);
        assertEq(usdc.balanceOf(address(liq)), 7e6);
    }

    // ───────── Sicherheit ─────────

    function testOnlyOwnerCanExecute() public {
        bytes memory data = abi.encode(_params());
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        liq.executeLiquidation(LE.LiquidationType.AAVE_V3, address(usdc), DEBT, LE.FlashSource.AAVE, data);
    }

    function testOnlyPoolCanCallback() public {
        vm.startPrank(stranger);
        vm.expectRevert(abi.encodeWithSelector(LE.CallerNotPool.selector, stranger));
        liq.executeOperation(address(usdc), 1, 0, address(liq), "");
        vm.expectRevert(abi.encodeWithSelector(LE.CallerNotVault.selector, stranger));
        liq.receiveFlashLoan(new address[](1), new uint256[](1), new uint256[](1), "");
        vm.expectRevert(abi.encodeWithSelector(LE.CallerNotMorpho.selector, stranger));
        liq.onMorphoFlashLoan(1, "");
        vm.stopPrank();
    }

    /// Fremder fordert beim echten Pool/Vault einen Flash Loan AUF unseren Contract an
    function test_RevertWhen_ForeignFlashLoanTargetsUs() public {
        bytes memory data = abi.encode(LE.LiquidationType.AAVE_V3, LE.FlashSource.BALANCER, address(usdc), _params());
        vm.startPrank(stranger);
        vm.expectRevert(abi.encodeWithSelector(LE.InvalidInitiator.selector, stranger));
        pool.flashLoanSimple(address(liq), address(usdc), DEBT, data, 0);

        address[] memory t = new address[](1);
        uint256[] memory a = new uint256[](1);
        (t[0], a[0]) = (address(usdc), DEBT);
        vm.expectRevert(LE.UnexpectedFlashLoan.selector);
        vault.flashLoan(IFlashLoanRecipient(address(liq)), t, a, data);
        vm.stopPrank();
    }

    function testRevertOnZeroProfit() public {
        uni.setRate(address(weth), address(usdc), 1900e6); // Collateral nur 997,5 USDC wert
        vm.expectRevert(abi.encodeWithSelector(ArbitrageLib.InsufficientProfit.selector, 997.5e6, 1000e6));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, _params());
    }

    function test_RevertWhen_BelowMinProfit() public {
        LE.LiquidationParams memory p = _params();
        p.minProfit = 50e6 + 1;
        vm.expectRevert(abi.encodeWithSelector(ArbitrageLib.InsufficientProfit.selector, 1050e6, 1050e6 + 1));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
    }

    function testWhitelistedExchangesOnly() public {
        vm.prank(owner);
        liq.setAllowedTarget(address(uni), false);
        vm.expectRevert(abi.encodeWithSelector(LE.TargetNotAllowed.selector, address(uni)));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, _params());
    }

    function test_RevertWhen_BadRoutes() public {
        LE.LiquidationParams memory p = _params();
        p.hops[0].tokenOut = address(dai);
        vm.expectRevert(LE.RouteMustConnectCollateralToDebt.selector);
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);

        p = _params();
        p.hops = new SwapLib.Hop[](0);
        vm.expectRevert(abi.encodeWithSelector(LE.InvalidHopCount.selector, 0));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);

        p.hops = new SwapLib.Hop[](2);
        p.hops[0] = _hop(address(uni), address(weth), address(dai));
        p.hops[1] = _hop(address(uni), address(weth), address(usdc));
        vm.expectRevert(abi.encodeWithSelector(LE.BrokenRoute.selector, 1));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
    }

    function test_RevertWhen_HopSlippage() public {
        LE.LiquidationParams memory p = _params();
        p.hops[0].minAmountOut = 1051e6;
        vm.expectRevert(abi.encodeWithSelector(LE.InsufficientHopOutput.selector, 0, 1050e6, 1051e6));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
    }

    function test_RevertWhen_MarketMismatch() public {
        LE.LiquidationParams memory p = _morphoParams();
        p.market.loanToken = address(dai);
        vm.expectRevert(LE.MarketMismatch.selector);
        _exec(LE.LiquidationType.MORPHO_BLUE, LE.FlashSource.MORPHO, DEBT, p);
    }

    function test_RevertWhen_DeadlineExpired() public {
        vm.warp(1000);
        LE.LiquidationParams memory p = _params();
        p.deadline = 999;
        vm.expectRevert(abi.encodeWithSelector(ArbitrageLib.DeadlineExpired.selector, 999, 1000));
        _exec(LE.LiquidationType.AAVE_V3, LE.FlashSource.MORPHO, DEBT, p);
    }

    function test_RevertWhen_SourceUnavailable() public {
        LE bare =
            new LE(address(new MockAddressesProvider(address(pool))), address(0), address(0), owner, new address[](0));
        vm.prank(owner);
        bare.setAllowedTarget(address(uni), true);
        bytes memory data = abi.encode(_params());
        vm.startPrank(owner);
        vm.expectRevert(LE.FlashSourceUnavailable.selector);
        bare.executeLiquidation(LE.LiquidationType.AAVE_V3, address(usdc), DEBT, LE.FlashSource.MORPHO, data);
        vm.expectRevert(LE.FlashSourceUnavailable.selector);
        bare.executeLiquidation(LE.LiquidationType.AAVE_V3, address(usdc), DEBT, LE.FlashSource.BALANCER, data);
        vm.stopPrank();
    }

    function test_Withdraw_OnlyOwner() public {
        usdc.mint(address(liq), 5e6);
        vm.deal(address(liq), 1 ether);
        vm.startPrank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        liq.withdrawToken(address(usdc), 0);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        liq.withdrawETH();
        vm.stopPrank();
        vm.startPrank(owner);
        liq.withdrawToken(address(usdc), 0);
        liq.withdrawETH();
        vm.stopPrank();
        assertEq(usdc.balanceOf(owner), 5e6);
        assertEq(owner.balance, 1 ether);
    }

    /// Der Bot verlässt sich bei State-Overrides auf diese Storage-Slots
    function test_StorageLayoutForStateOverrides() public view {
        assertEq(address(uint160(uint256(vm.load(address(liq), bytes32(uint256(0)))))), owner);
        bytes32 slot = keccak256(abi.encode(address(uni), uint256(1)));
        assertEq(uint256(vm.load(address(liq), slot)), 1);
    }
}
