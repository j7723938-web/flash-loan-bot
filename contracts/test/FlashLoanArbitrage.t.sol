// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {FlashLoanArbitrage} from "../src/FlashLoanArbitrage.sol";
import {ArbitrageLib} from "../src/libraries/ArbitrageLib.sol";
import {IFlashLoanRecipient} from "../src/interfaces/IBalancerVault.sol";
import {
    MockERC20,
    MockAavePool,
    MockAddressesProvider,
    MockUniswapRouter,
    MockAerodromeRouter,
    MockSwapRouterV3,
    MockSlipstreamRouter,
    MockV2Router,
    MockCurvePool,
    MockBalancerVault
} from "./mocks/Mocks.sol";

/// @notice Unit-Tests mit Mocks: schnell, ohne Internet.
/// Kurse sind 1e18-skaliert: out = amountIn * rate / 1e18 (Dezimalstellen sind eingerechnet).
contract FlashLoanArbitrageTest is Test {
    FlashLoanArbitrage internal arb;
    MockAavePool internal pool;
    MockAddressesProvider internal provider;
    MockBalancerVault internal vault;

    MockUniswapRouter internal uni; //       DexType.UNISWAP_V3_ROUTER02
    MockSwapRouterV3 internal pancake; //    DexType.UNISWAP_V3_ROUTER
    MockAerodromeRouter internal aero; //    DexType.AERODROME_V2
    MockSlipstreamRouter internal slip; //   DexType.AERODROME_CL
    MockV2Router internal baseswap; //       DexType.UNISWAP_V2
    MockCurvePool internal curve; //         DexType.CURVE_* (coins: [USDC, DAI])

    MockERC20 internal weth;
    MockERC20 internal usdc;
    MockERC20 internal dai;

    address internal owner = makeAddr("owner");
    address internal stranger = makeAddr("stranger");
    address internal aeroFactory = makeAddr("aeroFactory");

    uint256 internal constant LOAN = 10 ether; // 10 WETH
    uint256 internal constant PREMIUM = (LOAN * 5) / 10_000; // Aave: 0,05 % = 0,005 WETH
    uint256 internal constant LIQ = 1_000 ether;

    // Kurzschreibweisen
    FlashLoanArbitrage.FlashSource internal constant AAVE = FlashLoanArbitrage.FlashSource.AAVE;
    FlashLoanArbitrage.FlashSource internal constant BALANCER = FlashLoanArbitrage.FlashSource.BALANCER;

    event ArbitrageExecuted(
        FlashLoanArbitrage.FlashSource indexed source,
        address indexed asset,
        uint256 amount,
        uint256 fee,
        uint256 hops,
        uint256 profit
    );

    function setUp() public {
        weth = new MockERC20("Wrapped Ether", "WETH", 18);
        usdc = new MockERC20("USD Coin", "USDC", 6);
        dai = new MockERC20("Dai", "DAI", 18);
        pool = new MockAavePool();
        provider = new MockAddressesProvider(address(pool));
        vault = new MockBalancerVault();

        uni = new MockUniswapRouter();
        pancake = new MockSwapRouterV3();
        aero = new MockAerodromeRouter();
        slip = new MockSlipstreamRouter();
        baseswap = new MockV2Router();
        address[] memory coins = new address[](2);
        coins[0] = address(usdc);
        coins[1] = address(dai);
        curve = new MockCurvePool(coins);

        address[] memory targets = new address[](6);
        targets[0] = address(uni);
        targets[1] = address(pancake);
        targets[2] = address(aero);
        targets[3] = address(slip);
        targets[4] = address(baseswap);
        targets[5] = address(curve);
        arb = new FlashLoanArbitrage(address(provider), address(vault), owner, targets);

        // Pool und Vault brauchen Liquidität zum Verleihen
        weth.mint(address(pool), LIQ);
        weth.mint(address(vault), LIQ);
    }

    // ───────── Hilfsfunktionen ─────────

    /// Setzt auf `dex` den Kurs 1 WETH = price USDC (beide Richtungen).
    function _wethUsdc(address dex, uint256 price) internal {
        MockUniswapRouter(dex).setRate(address(weth), address(usdc), price * 1e6);
        MockUniswapRouter(dex).setRate(address(usdc), address(weth), uint256(1e30) / price);
    }

    function _hop(FlashLoanArbitrage.DexType dex, address target, address tin, address tout)
        internal
        view
        returns (FlashLoanArbitrage.Hop memory h)
    {
        h.dex = dex;
        h.target = target;
        h.tokenIn = tin;
        h.tokenOut = tout;
        h.fee = 500;
        h.tickSpacing = 100;
        h.factory = aeroFactory;
        h.i = tin == address(usdc) ? int128(0) : int128(1); // Curve-Coins: [USDC, DAI]
        h.j = tout == address(usdc) ? int128(0) : int128(1);
    }

    function _params(FlashLoanArbitrage.Hop[] memory hops, uint256 minProfit)
        internal
        view
        returns (FlashLoanArbitrage.ArbParams memory)
    {
        return FlashLoanArbitrage.ArbParams({hops: hops, minProfit: minProfit, deadline: vm.getBlockTimestamp() + 60});
    }

    /// Direkte Route: WETH → USDC auf Uniswap, USDC → WETH auf Aerodrome V2.
    function _directRoute() internal view returns (FlashLoanArbitrage.Hop[] memory hops) {
        hops = new FlashLoanArbitrage.Hop[](2);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, address(uni), address(weth), address(usdc));
        hops[1] = _hop(FlashLoanArbitrage.DexType.AERODROME_V2, address(aero), address(usdc), address(weth));
    }

    /// Erwarteter Rückfluss der direkten Route (exakt wie die Mocks rechnen).
    function _directBack(uint256 amount, uint256 uniPrice, uint256 aeroPrice) internal pure returns (uint256) {
        uint256 mid = (amount * (uniPrice * 1e6)) / 1e18;
        return (mid * (uint256(1e30) / aeroPrice)) / 1e18;
    }

    function _execute(FlashLoanArbitrage.FlashSource src, FlashLoanArbitrage.ArbParams memory p) internal {
        vm.prank(owner);
        arb.executeArbitrage(src, address(weth), LOAN, p);
    }

    // ───────── Deployment & Verwaltung ─────────

    function test_Deploy_SetsOwnerAndAddresses() public view {
        assertEq(arb.owner(), owner);
        assertEq(address(arb.POOL()), address(pool), "Pool muss ueber Provider ermittelt werden");
        assertEq(address(arb.ADDRESSES_PROVIDER()), address(provider));
        assertEq(address(arb.BALANCER_VAULT()), address(vault));
        assertEq(arb.MAX_HOPS(), 4);
        assertTrue(arb.allowedTarget(address(uni)));
        assertTrue(arb.allowedTarget(address(curve)));
        assertFalse(arb.allowedTarget(stranger));
    }

    function test_RevertWhen_ProviderZero() public {
        vm.expectRevert(FlashLoanArbitrage.ZeroAddress.selector);
        new FlashLoanArbitrage(address(0), address(vault), owner, new address[](0));
    }

    function test_SetAllowedTarget_OnlyOwner() public {
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.setAllowedTarget(stranger, true);

        vm.prank(owner);
        arb.setAllowedTarget(address(uni), false);
        assertFalse(arb.allowedTarget(address(uni)));
    }

    // ───────── Erfolgreiche Arbitrage ─────────

    function test_DirectRoute_Aave_ProfitGoesToOwner() public {
        _wethUsdc(address(uni), 3000); // auf Uniswap teuer verkaufen …
        _wethUsdc(address(aero), 2900); // … auf Aerodrome billig zurückkaufen
        uint256 expected = _directBack(LOAN, 3000, 2900) - LOAN - PREMIUM;

        vm.expectEmit(true, true, false, true, address(arb));
        emit ArbitrageExecuted(AAVE, address(weth), LOAN, PREMIUM, 2, expected);
        _execute(AAVE, _params(_directRoute(), 0));

        assertEq(weth.balanceOf(owner), expected, "Profit an Owner");
        assertEq(weth.balanceOf(address(pool)), LIQ + PREMIUM, "Aave vollstaendig bezahlt");
        assertEq(weth.balanceOf(address(arb)), 0, "nichts bleibt im Contract");
        assertEq(weth.allowance(address(arb), address(uni)), 0, "keine Rest-Allowance");
    }

    function test_DirectRoute_Balancer_NoFee() public {
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 2900);
        uint256 expected = _directBack(LOAN, 3000, 2900) - LOAN; // keine Flash-Loan-Gebühr

        _execute(BALANCER, _params(_directRoute(), 0));

        assertEq(weth.balanceOf(owner), expected);
        assertEq(weth.balanceOf(address(vault)), LIQ, "Vault zurueckgezahlt");
        assertGt(expected, _directBack(LOAN, 3000, 2900) - LOAN - PREMIUM, "Balancer billiger als Aave");
    }

    function test_DirectRoute_Balancer_WithFee() public {
        vault.setFeeBps(10); // falls Balancer die Gebühr je einschaltet
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 2900);
        uint256 fee = (LOAN * 10) / 10_000;

        _execute(BALANCER, _params(_directRoute(), 0));

        assertEq(weth.balanceOf(owner), _directBack(LOAN, 3000, 2900) - LOAN - fee);
        assertEq(weth.balanceOf(address(vault)), LIQ + fee);
    }

    /// Dreieck über drei verschiedene DEX-Typen: PancakeSwap V3 → Curve (int128) → Slipstream
    function test_Triangular_MixedDexes() public {
        _wethUsdc(address(pancake), 3000); // WETH → USDC
        curve.setRate(address(usdc), address(dai), 1.01e30); // 1 USDC → 1,01 DAI (6 → 18 Dezimalstellen)
        slip.setRate(address(dai), address(weth), uint256(1e18) / 2950); // DAI → WETH

        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](3);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER, address(pancake), address(weth), address(usdc));
        hops[1] = _hop(FlashLoanArbitrage.DexType.CURVE_INT128, address(curve), address(usdc), address(dai));
        hops[2] = _hop(FlashLoanArbitrage.DexType.AERODROME_CL, address(slip), address(dai), address(weth));

        uint256 u = (LOAN * 3000e6) / 1e18;
        uint256 d = (u * 1.01e30) / 1e18;
        uint256 back = (d * (uint256(1e18) / 2950)) / 1e18;

        _execute(AAVE, _params(hops, 0));
        assertEq(weth.balanceOf(owner), back - LOAN - PREMIUM);
        assertEq(slip.lastTickSpacing(), 100, "tickSpacing durchgereicht");
    }

    /// 4 Hops (Maximum): BaseSwap → Curve uint256 → Curve underlying → Uniswap
    function test_FourHops_RemainingDexTypes() public {
        _wethUsdc(address(baseswap), 3000);
        curve.setRate(address(usdc), address(dai), 1e30); // 1:1
        curve.setRate(address(dai), address(usdc), 1e6); // 1:1
        _wethUsdc(address(uni), 2900);

        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](4);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V2, address(baseswap), address(weth), address(usdc));
        hops[1] = _hop(FlashLoanArbitrage.DexType.CURVE_UINT256, address(curve), address(usdc), address(dai));
        hops[2] = _hop(FlashLoanArbitrage.DexType.CURVE_UNDERLYING, address(curve), address(dai), address(usdc));
        hops[3] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, address(uni), address(usdc), address(weth));

        _execute(AAVE, _params(hops, 0));
        assertEq(weth.balanceOf(owner), _directBack(LOAN, 3000, 2900) - LOAN - PREMIUM);
    }

    // ───────── Profit- und Slippage-Schutz ─────────

    function test_RevertWhen_Unprofitable() public {
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 3000); // gleiche Preise → Flash-Loan-Gebühr nicht gedeckt
        uint256 back = _directBack(LOAN, 3000, 3000);
        vm.expectRevert(abi.encodeWithSelector(ArbitrageLib.InsufficientProfit.selector, back, LOAN + PREMIUM));
        _execute(AAVE, _params(_directRoute(), 0));
    }

    function test_RevertWhen_BelowMinProfit() public {
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 2900);
        uint256 profit = _directBack(LOAN, 3000, 2900) - LOAN - PREMIUM;
        vm.expectRevert(); // InsufficientProfit
        _execute(AAVE, _params(_directRoute(), profit + 1));
    }

    function test_RevertWhen_HopOutputTooLow() public {
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 2900);
        FlashLoanArbitrage.Hop[] memory hops = _directRoute();
        hops[0].minAmountOut = 30_001e6; // mehr als der erste Swap liefert
        vm.expectRevert(
            abi.encodeWithSelector(FlashLoanArbitrage.InsufficientHopOutput.selector, 0, 30_000e6, 30_001e6)
        );
        _execute(AAVE, _params(hops, 0));
    }

    function test_RevertWhen_DeadlineExpired() public {
        FlashLoanArbitrage.ArbParams memory p = _params(_directRoute(), 0);
        vm.warp(vm.getBlockTimestamp() + 61);
        vm.expectRevert(
            abi.encodeWithSelector(ArbitrageLib.DeadlineExpired.selector, p.deadline, vm.getBlockTimestamp())
        );
        _execute(AAVE, p);
    }

    // ───────── Routen-Validierung ─────────

    function test_RevertWhen_TooFewOrTooManyHops() public {
        FlashLoanArbitrage.Hop[] memory one = new FlashLoanArbitrage.Hop[](1);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.InvalidHopCount.selector, 1));
        _execute(AAVE, _params(one, 0));

        FlashLoanArbitrage.Hop[] memory five = new FlashLoanArbitrage.Hop[](5);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.InvalidHopCount.selector, 5));
        _execute(AAVE, _params(five, 0));
    }

    function test_RevertWhen_RouteDoesNotReturnToAsset() public {
        FlashLoanArbitrage.Hop[] memory hops = _directRoute();
        hops[1].tokenOut = address(dai);
        vm.expectRevert(FlashLoanArbitrage.RouteMustStartAndEndWithAsset.selector);
        _execute(AAVE, _params(hops, 0));
    }

    function test_RevertWhen_RouteBroken() public {
        FlashLoanArbitrage.Hop[] memory hops = new FlashLoanArbitrage.Hop[](3);
        hops[0] = _hop(FlashLoanArbitrage.DexType.UNISWAP_V3_ROUTER02, address(uni), address(weth), address(usdc));
        hops[1] = _hop(FlashLoanArbitrage.DexType.CURVE_INT128, address(curve), address(dai), address(usdc)); // Lücke!
        hops[2] = _hop(FlashLoanArbitrage.DexType.AERODROME_V2, address(aero), address(usdc), address(weth));
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.BrokenRoute.selector, 1));
        _execute(AAVE, _params(hops, 0));
    }

    function test_RevertWhen_TargetNotAllowed() public {
        FlashLoanArbitrage.Hop[] memory hops = _directRoute();
        hops[1].target = stranger; // z. B. ein bösartiger "Router", der Allowances abgreifen will
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.TargetNotAllowed.selector, stranger));
        _execute(AAVE, _params(hops, 0));
    }

    // ───────── Zugriffsschutz ─────────

    function test_RevertWhen_NotOwner() public {
        FlashLoanArbitrage.ArbParams memory p = _params(_directRoute(), 0);
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.executeArbitrage(AAVE, address(weth), LOAN, p);
    }

    function test_RevertWhen_AaveCallbackNotFromPool() public {
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.CallerNotPool.selector, stranger));
        arb.executeOperation(address(weth), LOAN, PREMIUM, address(arb), abi.encode(_params(_directRoute(), 0)));
    }

    function test_RevertWhen_AaveLoanStartedBySomeoneElse() public {
        // Angriff: jemand ruft den echten Pool mit UNSEREM Contract als receiver auf → initiator = Angreifer
        bytes memory data = abi.encode(_params(_directRoute(), 0));
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.InvalidInitiator.selector, stranger));
        pool.flashLoanSimple(address(arb), address(weth), LOAN, data, 0);
    }

    function test_RevertWhen_BalancerCallbackNotFromVault() public {
        address[] memory tokens = new address[](1);
        uint256[] memory amounts = new uint256[](1);
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.CallerNotVault.selector, stranger));
        arb.receiveFlashLoan(tokens, amounts, amounts, "");
    }

    function test_RevertWhen_BalancerLoanStartedBySomeoneElse() public {
        // Balancer kennt keinen initiator – der Angreifer ruft den echten Vault mit uns als Empfänger auf
        _wethUsdc(address(uni), 3000);
        _wethUsdc(address(aero), 2900);
        address[] memory tokens = new address[](1);
        uint256[] memory amounts = new uint256[](1);
        tokens[0] = address(weth);
        amounts[0] = LOAN;
        bytes memory data = abi.encode(_params(_directRoute(), 0));
        vm.prank(stranger);
        vm.expectRevert(FlashLoanArbitrage.UnexpectedFlashLoan.selector);
        vault.flashLoan(IFlashLoanRecipient(address(arb)), tokens, amounts, data);
    }

    function test_RevertWhen_BalancerNotConfigured() public {
        FlashLoanArbitrage noVault = new FlashLoanArbitrage(address(provider), address(0), owner, new address[](0));
        vm.prank(owner);
        noVault.setAllowedTarget(address(uni), true);
        vm.prank(owner);
        noVault.setAllowedTarget(address(aero), true);
        FlashLoanArbitrage.ArbParams memory p = _params(_directRoute(), 0);
        vm.prank(owner);
        vm.expectRevert(FlashLoanArbitrage.FlashSourceUnavailable.selector);
        noVault.executeArbitrage(BALANCER, address(weth), LOAN, p);
    }

    // ───────── Withdraw ─────────

    function test_WithdrawToken_AllAndPartial() public {
        usdc.mint(address(arb), 100e6);
        vm.prank(owner);
        arb.withdrawToken(address(usdc), 40e6);
        assertEq(usdc.balanceOf(owner), 40e6);
        vm.prank(owner);
        arb.withdrawToken(address(usdc), 0); // 0 = alles
        assertEq(usdc.balanceOf(owner), 100e6);
        assertEq(usdc.balanceOf(address(arb)), 0);
    }

    function test_RevertWhen_WithdrawByStranger() public {
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.withdrawToken(address(usdc), 0);
    }

    function test_WithdrawETH() public {
        vm.deal(address(arb), 1 ether); // "erzwungenes" ETH
        vm.prank(owner);
        arb.withdrawETH();
        assertEq(owner.balance, 1 ether);
    }

    // ───────── Fuzzing ─────────

    /// Für beliebige Kreditgrößen, Preise und beide Quellen gilt: Entweder revert, oder der
    /// Owner bekommt exakt den berechneten Gewinn und der Verleiher ist vollständig bezahlt.
    function testFuzz_ProfitAccounting(uint256 amount, uint256 uniPrice, uint256 aeroPrice, bool useBalancer) public {
        amount = bound(amount, 0.01 ether, 500 ether);
        uniPrice = bound(uniPrice, 1000, 5000);
        aeroPrice = bound(aeroPrice, 1000, 5000);
        _wethUsdc(address(uni), uniPrice);
        _wethUsdc(address(aero), aeroPrice);

        FlashLoanArbitrage.FlashSource src = useBalancer ? BALANCER : AAVE;
        uint256 fee = useBalancer ? 0 : (amount * 5) / 10_000;
        uint256 back = _directBack(amount, uniPrice, aeroPrice);
        FlashLoanArbitrage.ArbParams memory p = _params(_directRoute(), 0);

        vm.prank(owner);
        if (back < amount + fee) {
            vm.expectRevert();
            arb.executeArbitrage(src, address(weth), amount, p);
        } else {
            arb.executeArbitrage(src, address(weth), amount, p);
            assertEq(weth.balanceOf(owner), back - amount - fee);
            assertEq(weth.balanceOf(useBalancer ? address(vault) : address(pool)), LIQ + fee);
        }
    }

    function testFuzz_CalcProfitSign(uint128 before_, uint128 after_, uint128 debt) public pure {
        int256 p = ArbitrageLib.calcProfit(before_, after_, debt);
        assertEq(p, int256(uint256(after_)) - int256(uint256(before_)) - int256(uint256(debt)));
    }
}
