// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

// forge-std liefert die Test-Basisklasse und "Cheatcodes" (vm.*),
// mit denen wir z. B. vorgeben können, eine andere Adresse zu sein.
import {Test} from "forge-std/Test.sol";
import {SimpleStorage} from "../contracts/SimpleStorage.sol";

// Konvention: Testdateien heißen *.t.sol, Test-Contracts erben von Test.
contract SimpleStorageTest is Test {
    SimpleStorage internal store;

    // Eine beliebige fremde Adresse für Negativ-Tests
    address internal stranger = makeAddr("stranger");

    // Event noch einmal deklarieren, damit vm.expectEmit es vergleichen kann
    event NumberChanged(address indexed changedBy, uint256 oldValue, uint256 newValue);

    // setUp() läuft vor JEDEM Test neu → jeder Test startet mit frischem Zustand.
    // Der Test-Contract selbst ist hier msg.sender, also der owner.
    function setUp() public {
        store = new SimpleStorage(42);
    }

    // Jede Funktion, die mit "test" beginnt, ist ein Test.
    function test_InitialValue() public view {
        assertEq(store.getNumber(), 42);
        assertEq(store.owner(), address(this));
    }

    function test_SetNumber() public {
        store.setNumber(7);
        assertEq(store.getNumber(), 7);
    }

    function test_Increment() public {
        store.increment();
        assertEq(store.getNumber(), 43);
    }

    function test_SetNumber_EmitsEvent() public {
        // Erwartet: das nächste Event hat genau diese Werte
        vm.expectEmit(true, false, false, true);
        emit NumberChanged(address(this), 42, 100);
        store.setNumber(100);
    }

    // "Revert" = Transaktion wird abgebrochen und alle Änderungen zurückgerollt.
    function test_RevertWhen_NotOwner() public {
        vm.prank(stranger); // nächster Aufruf kommt von "stranger"
        vm.expectRevert(abi.encodeWithSelector(SimpleStorage.NotOwner.selector, stranger));
        store.setNumber(1);
    }

    function test_RevertWhen_IncrementOverflows() public {
        store.setNumber(type(uint256).max);
        vm.expectRevert(); // Panic 0x11: arithmetischer Überlauf
        store.increment();
    }

    // Fuzz-Test: Foundry ruft diese Funktion mit vielen zufälligen Werten auf.
    function testFuzz_SetNumber(uint256 x) public {
        store.setNumber(x);
        assertEq(store.getNumber(), x);
    }

    function testFuzz_Double(uint128 x) public view {
        assertEq(store.double(x), uint256(x) * 2);
    }
}
