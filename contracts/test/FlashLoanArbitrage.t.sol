// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {FlashLoanArbitrage} from "../src/FlashLoanArbitrage.sol";
import {ArbitrageLib} from "../src/libraries/ArbitrageLib.sol";
import {
    MockERC20,
    MockAavePool,
    MockAddressesProvider,
    MockUniswapRouter,
    MockAerodromeRouter
} from "./mocks/Mocks.sol";

/// @notice Unit-Tests mit Mocks: schnell, ohne Internet.
contract FlashLoanArbitrageTest is Test {
    FlashLoanArbitrage internal arb;
    MockAavePool internal pool;
    MockAddressesProvider internal provider;
    MockUniswapRouter internal uni;
    MockAerodromeRouter internal aero;
    MockERC20 internal weth;
    MockERC20 internal usdc;

    address internal owner = makeAddr("owner");
    address internal stranger = makeAddr("stranger");
    address internal aeroFactory = makeAddr("aeroFactory");

    uint256 internal constant LOAN = 10 ether; // 10 WETH
    uint256 internal constant PREMIUM = (LOAN * 5) / 10_000; // 0,05 % = 0,005 WETH

    event ArbitrageExecuted(
        address indexed asset, address indexed tokenOut, uint256 amount, uint256 premium, uint256 profit
    );

    function setUp() public {
        weth = new MockERC20("Wrapped Ether", "WETH", 18);
        usdc = new MockERC20("USD Coin", "USDC", 6);
        pool = new MockAavePool();
        provider = new MockAddressesProvider(address(pool));
        uni = new MockUniswapRouter();
        aero = new MockAerodromeRouter();

        arb = new FlashLoanArbitrage(address(provider), address(uni), address(aero), aeroFactory, owner);

        // Der Mock-Pool braucht Liquidität zum Verleihen
        weth.mint(address(pool), 1_000 ether);
    }

    // ───────── Hilfsfunktionen ─────────

    /// Setzt Kurse: auf Uniswap 1 WETH = uniPrice USDC, auf Aerodrome 1 WETH = aeroPrice USDC.
    /// (Kurse sind 1e18-skaliert und berücksichtigen 18 → 6 Dezimalstellen.)
    function _setPrices(uint256 uniPrice, uint256 aeroPrice) internal {
        uni.setRate(address(weth), address(usdc), uniPrice * 1e6); // 1e18 WETH-Wei → uniPrice * 1e6 USDC-Einheiten
        uni.setRate(address(usdc), address(weth), 1e30 / uniPrice);
        aero.setRate(address(weth), address(usdc), aeroPrice * 1e6);
        aero.setRate(address(usdc), address(weth), 1e30 / aeroPrice);
    }

    function _params(bool uniFirst, uint256 minProfit) internal view returns (FlashLoanArbitrage.ArbParams memory) {
        return FlashLoanArbitrage.ArbParams({
            tokenOut: address(usdc),
            uniswapFee: 500,
            aerodromeStable: false,
            uniswapFirst: uniFirst,
            minOutFirstSwap: 0,
            minProfit: minProfit,
            deadline: vm.getBlockTimestamp() + 60
        });
    }

    // ───────── Deployment ─────────

    function test_Deploy_SetsOwnerAndAddresses() public view {
        assertEq(arb.owner(), owner);
        assertEq(address(arb.POOL()), address(pool), "Pool muss ueber Provider ermittelt werden");
        assertEq(address(arb.ADDRESSES_PROVIDER()), address(provider));
        assertEq(address(arb.uniswapRouter()), address(uni));
        assertEq(address(arb.aerodromeRouter()), address(aero));
        assertEq(arb.aerodromeFactory(), aeroFactory);
    }

    function test_Deploy_RevertWhen_ZeroProvider() public {
        vm.expectRevert(FlashLoanArbitrage.ZeroAddress.selector);
        new FlashLoanArbitrage(address(0), address(uni), address(aero), aeroFactory, owner);
    }

    // ───────── Withdraw ─────────

    function test_WithdrawToken_OwnerCanRescue() public {
        weth.mint(address(arb), 3 ether); // "steckengebliebene" Tokens
        vm.prank(owner);
        arb.withdrawToken(address(weth), 1 ether);
        assertEq(weth.balanceOf(owner), 1 ether);

        vm.prank(owner);
        arb.withdrawToken(address(weth), 0); // 0 = alles
        assertEq(weth.balanceOf(owner), 3 ether);
        assertEq(weth.balanceOf(address(arb)), 0);
    }

    function test_WithdrawToken_RevertWhen_NotOwner() public {
        weth.mint(address(arb), 1 ether);
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.withdrawToken(address(weth), 1 ether);
    }

    function test_WithdrawETH_OwnerOnly() public {
        vm.deal(address(arb), 2 ether); // ETH "erzwungen" in den Contract legen

        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.withdrawETH();

        vm.prank(owner);
        arb.withdrawETH();
        assertEq(owner.balance, 2 ether);
        assertEq(address(arb).balance, 0);
    }

    // ───────── Flash Loan: Erfolgsfall ─────────

    function test_FlashLoan_CallbackIsCalledByPool() public {
        _setPrices(3000, 2900); // Uniswap teurer → WETH auf Uniswap verkaufen, auf Aerodrome zurückkaufen
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);

        // Erwartet: Pool ruft executeOperation mit genau diesen Argumenten auf
        vm.expectCall(
            address(arb),
            abi.encodeCall(arb.executeOperation, (address(weth), LOAN, PREMIUM, address(arb), abi.encode(p)))
        );
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, p);
    }

    function test_FlashLoan_ProfitGoesToOwner_UniswapFirst() public {
        _setPrices(3000, 2900);
        // 10 WETH → 30 000 USDC (Uni) → 30 000 / 2900 = 10,3448… WETH (Aero)
        uint256 expectedBack = (uint256(30_000e6) * (uint256(1e30) / 2900)) / 1e18;
        uint256 expectedProfit = expectedBack - LOAN - PREMIUM;

        vm.expectEmit(true, true, false, true, address(arb));
        emit ArbitrageExecuted(address(weth), address(usdc), LOAN, PREMIUM, expectedProfit);

        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, _params(true, 0));

        assertEq(weth.balanceOf(owner), expectedProfit, "Profit an Owner");
        assertEq(weth.balanceOf(address(pool)), 1_000 ether + PREMIUM, "Pool inkl. Gebuehr zurueckgezahlt");
        assertEq(weth.balanceOf(address(arb)), 0, "nichts bleibt im Contract");
        assertEq(usdc.balanceOf(address(arb)), 0);
    }

    function test_FlashLoan_ProfitGoesToOwner_AerodromeFirst() public {
        _setPrices(2900, 3000); // jetzt ist Aerodrome teurer → dort zuerst verkaufen
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, _params(false, 0));
        assertGt(weth.balanceOf(owner), 0);
        assertEq(weth.balanceOf(address(pool)), 1_000 ether + PREMIUM);
    }

    function test_FlashLoan_ExistingBalanceIsNotCountedAsProfit() public {
        weth.mint(address(arb), 5 ether); // schon vorhandener Bestand
        _setPrices(3000, 2900);
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, _params(true, 0));
        // Owner bekommt nur den echten Arbitrage-Gewinn, die 5 WETH bleiben im Contract
        assertEq(weth.balanceOf(address(arb)), 5 ether);
        assertLt(weth.balanceOf(owner), 1 ether);
    }

    // ───────── Flash Loan: Fehlerfälle ─────────

    function test_RevertWhen_ProfitNegative() public {
        _setPrices(3000, 3000); // kein Spread → nach Aave-Gebühr Verlust
        // 10 WETH → 30 000 USDC → 30 000 / 3000 WETH (Rundung des 1e18-Kurses → minimal weniger)
        uint256 back = (uint256(30_000e6) * (uint256(1e30) / 3000)) / 1e18;
        vm.expectRevert(
            abi.encodeWithSelector(ArbitrageLib.InsufficientProfit.selector, back, LOAN + PREMIUM)
        );
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, _params(true, 0));

        // Wegen des Reverts hat sich nichts verändert
        assertEq(weth.balanceOf(owner), 0);
        assertEq(weth.balanceOf(address(pool)), 1_000 ether);
    }

    function test_RevertWhen_ProfitBelowMinProfit() public {
        _setPrices(3000, 2990); // kleiner Spread: ~0,0285 WETH Gewinn
        vm.expectRevert(); // Selektor genügt hier; Werte prüft der Test oben
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, _params(true, 0.1 ether)); // verlangt 0,1 WETH
    }

    function test_RevertWhen_RequestNotOwner() public {
        _setPrices(3000, 2900);
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        arb.requestFlashLoan(address(weth), LOAN, p);
    }

    function test_RevertWhen_CallbackNotFromPool() public {
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.CallerNotPool.selector, stranger));
        arb.executeOperation(address(weth), LOAN, PREMIUM, address(arb), abi.encode(_params(true, 0)));
    }

    function test_RevertWhen_FlashLoanStartedBySomeoneElse() public {
        // Angriff: Jemand ruft den echten Pool mit UNSEREM Contract als receiver auf.
        // Dann ist initiator = Angreifer → muss abgelehnt werden.
        _setPrices(3000, 2900);
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(FlashLoanArbitrage.InvalidInitiator.selector, stranger));
        pool.flashLoanSimple(address(arb), address(weth), LOAN, abi.encode(p), 0);
    }

    function test_RevertWhen_DeadlineExpired() public {
        _setPrices(3000, 2900);
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);
        vm.warp(vm.getBlockTimestamp() + 61); // Zeit vorspulen
        vm.expectRevert(
            abi.encodeWithSelector(ArbitrageLib.DeadlineExpired.selector, p.deadline, vm.getBlockTimestamp())
        );
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, p);
    }

    function test_RevertWhen_FirstSwapSlippage() public {
        _setPrices(3000, 2900);
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);
        p.minOutFirstSwap = 30_001e6; // mehr als der Swap liefert
        vm.expectRevert(bytes("MockDex: slippage"));
        vm.prank(owner);
        arb.requestFlashLoan(address(weth), LOAN, p);
    }

    function test_RevertWhen_AerodromeNotConfigured() public {
        FlashLoanArbitrage sepoliaStyle =
            new FlashLoanArbitrage(address(provider), address(uni), address(0), address(0), owner);
        _setPrices(3000, 2900);
        FlashLoanArbitrage.ArbParams memory p = _params(true, 0);
        vm.expectRevert(FlashLoanArbitrage.DexNotConfigured.selector);
        vm.prank(owner);
        sepoliaStyle.requestFlashLoan(address(weth), LOAN, p);
    }

    // ───────── Fuzzing ─────────

    /// Für beliebige Kreditgrößen und Preise gilt: Entweder revert, oder der Owner
    /// bekommt exakt den berechneten Gewinn und der Pool ist vollständig bezahlt.
    function testFuzz_ProfitAccounting(uint256 amount, uint256 uniPrice, uint256 aeroPrice) public {
        amount = bound(amount, 0.01 ether, 500 ether);
        uniPrice = bound(uniPrice, 1000, 5000);
        aeroPrice = bound(aeroPrice, 1000, 5000);
        _setPrices(uniPrice, aeroPrice);

        uint256 premium = (amount * 5) / 10_000;
        uint256 mid = (amount * (uniPrice * 1e6)) / 1e18;
        uint256 back = (mid * (1e30 / aeroPrice)) / 1e18;

        vm.prank(owner);
        if (back < amount + premium) {
            vm.expectRevert();
            arb.requestFlashLoan(address(weth), amount, _params(true, 0));
        } else {
            arb.requestFlashLoan(address(weth), amount, _params(true, 0));
            assertEq(weth.balanceOf(owner), back - amount - premium);
            assertEq(weth.balanceOf(address(pool)), 1_000 ether + premium);
        }
    }

    function testFuzz_CalcProfitSign(uint128 before_, uint128 after_, uint128 debt) public pure {
        int256 p = ArbitrageLib.calcProfit(before_, after_, debt);
        assertEq(p, int256(uint256(after_)) - int256(uint256(before_)) - int256(uint256(debt)));
    }
}
