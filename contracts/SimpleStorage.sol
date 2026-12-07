// SPDX-License-Identifier: MIT
// ↑ Lizenz-Kennung. Der Compiler warnt, wenn sie fehlt.

// ── pragma ──
// Legt fest, mit welcher Compiler-Version die Datei gebaut werden darf.
// "^0.8.24" heißt: 0.8.24 oder neuer, aber unter 0.9.0.
// Ab 0.8.x prüft Solidity automatisch auf Overflow (Zahlenüberlauf) und
// bricht die Transaktion ab, statt still falsch zu rechnen.
pragma solidity ^0.8.24;

// ── contract ──
// Ein Contract ist wie eine Klasse: Code + Daten, die nach dem Deployment
// unter einer festen Adresse auf der Blockchain liegen.
contract SimpleStorage {
    // ── State Variables (Zustandsvariablen) ──
    // Liegen dauerhaft im "Storage" des Contracts auf der Blockchain.
    // Schreiben kostet Gas (≈ Gebühr), Lesen von außen ist kostenlos.

    // "public" erzeugt automatisch eine Getter-Funktion owner().
    // "immutable": wird einmal im Constructor gesetzt, danach unveränderlich
    // (und günstiger zu lesen als normale State Variables).
    address public immutable owner;

    // "private" heißt nur: andere Contracts können sie nicht direkt lesen.
    // ⚠️ Auf der Blockchain ist trotzdem ALLES öffentlich einsehbar!
    uint256 private storedNumber;

    // ── Events ──
    // Logs, die Off-Chain-Programme (z. B. unser Python-Bot) abonnieren können.
    // "indexed" macht das Feld filterbar.
    event NumberChanged(address indexed changedBy, uint256 oldValue, uint256 newValue);

    // ── Custom Errors ──
    // Günstiger als Text-Fehlermeldungen (require(..., "text")).
    error NotOwner(address caller);

    // ── Constructor ──
    // Läuft genau einmal: beim Deployment.
    // msg.sender = die Adresse, die die aktuelle Transaktion/den Aufruf ausgelöst hat.
    constructor(uint256 initialNumber) {
        owner = msg.sender;
        storedNumber = initialNumber;
    }

    // ── Modifier ──
    // Wiederverwendbare Prüfung vor einer Funktion. "_;" = hier läuft der Funktionsrumpf.
    // Genau dieses Muster brauchen wir später, damit nur WIR den Flash-Loan auslösen können.
    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner(msg.sender);
        _;
    }

    // ── Functions & Visibility ──
    // external : nur von außen aufrufbar (Wallets, andere Contracts)
    // public   : von außen UND intern aufrufbar
    // internal : nur in diesem Contract und abgeleiteten Contracts
    // private  : nur in diesem Contract

    /// @notice Speichert eine neue Zahl. Verändert den State → kostet Gas.
    function setNumber(uint256 newNumber) external onlyOwner {
        uint256 old = storedNumber;
        storedNumber = newNumber;
        emit NumberChanged(msg.sender, old, newNumber);
    }

    /// @notice Erhöht die Zahl um 1 (nutzt die interne Hilfsfunktion).
    function increment() external onlyOwner {
        _set(storedNumber + 1); // Bei Überlauf bricht Solidity ≥0.8 automatisch ab
    }

    // "view": liest den State, ändert aber nichts → von außen gratis aufrufbar.
    function getNumber() external view returns (uint256) {
        return storedNumber;
    }

    // "pure": liest nicht einmal den State, reine Berechnung.
    function double(uint256 x) public pure returns (uint256) {
        return x * 2;
    }

    // Interne Hilfsfunktion; Konvention: Unterstrich-Präfix.
    function _set(uint256 newNumber) internal {
        uint256 old = storedNumber;
        storedNumber = newNumber;
        emit NumberChanged(msg.sender, old, newNumber);
    }
}
