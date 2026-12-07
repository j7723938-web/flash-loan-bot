// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {SafeCast} from "@openzeppelin/contracts/utils/math/SafeCast.sol";

/// @title Hilfsfunktionen für den Arbitrage-Contract
/// @notice Alle Funktionen sind `internal` → der Compiler kopiert sie in den
///         aufrufenden Contract (kein separates Deployment nötig).
library ArbitrageLib {
    using SafeERC20 for IERC20;

    /// @dev Die Swap-Deadline ist abgelaufen.
    error DeadlineExpired(uint256 deadline, uint256 nowTs);
    /// @dev Nach Rückzahlung bliebe weniger als der verlangte Mindestprofit übrig.
    error InsufficientProfit(uint256 balanceAfter, uint256 required);

    // ───────────── Token-Approvals ─────────────

    /// @notice Erlaubt `spender`, genau `amount` Tokens von diesem Contract abzuziehen.
    /// @dev Warum nicht einfach token.approve()?
    ///      - Manche Tokens (z. B. USDT) liefern kein bool zurück oder verlangen,
    ///        dass die Allowance erst auf 0 gesetzt wird.
    ///      - forceApprove von OpenZeppelin behandelt all diese Sonderfälle.
    ///      Wir genehmigen nur den exakten Betrag statt "unendlich" → kein Restrisiko,
    ///      falls ein Router jemals kompromittiert wird.
    function approveExact(address token, address spender, uint256 amount) internal {
        IERC20(token).forceApprove(spender, amount);
    }

    /// @notice Setzt eine Allowance nach dem Swap wieder auf 0 (Aufräumen).
    function revokeApproval(address token, address spender) internal {
        IERC20(token).forceApprove(spender, 0);
    }

    // ───────────── Deadlines ─────────────

    /// @notice Bricht ab, wenn die vom Bot gesetzte Deadline überschritten ist.
    /// @dev Der Bot berechnet die Deadline off-chain ("jetzt + 60 s"). Bleibt die
    ///      Transaktion länger im Mempool hängen, sind die Preise veraltet → lieber
    ///      abbrechen als zu schlechten Kursen handeln.
    function checkDeadline(uint256 deadline) internal view {
        // Der Sequencer kann block.timestamp nur um Sekunden verschieben – für eine
        // Deadline im Minutenbereich unkritisch.
        // forge-lint: disable-next-line(block-timestamp)
        if (block.timestamp > deadline) revert DeadlineExpired(deadline, block.timestamp);
    }

    /// @notice Deadline für einen Router-Aufruf: "jetzt + Puffer".
    /// @dev Innerhalb EINER Transaktion ist block.timestamp konstant; der echte Schutz
    ///      ist checkDeadline() oben. Router verlangen aber trotzdem einen Wert.
    function deadlineFromNow(uint256 bufferSeconds) internal view returns (uint256) {
        return block.timestamp + bufferSeconds;
    }

    // ───────────── Profit-Berechnung ─────────────

    /// @notice Gewinn = was wir am Ende haben − was wir vorher hatten − Schulden.
    /// @param balanceBefore Bestand des Assets VOR Erhalt des Flash Loans
    /// @param balanceAfter  Bestand NACH beiden Swaps (noch vor Rückzahlung)
    /// @param debt          amount + premium (Aave-Gebühr)
    /// @return profit       Nettogewinn im geliehenen Asset (kann negativ sein)
    function calcProfit(uint256 balanceBefore, uint256 balanceAfter, uint256 debt)
        internal
        pure
        returns (int256 profit)
    {
        // Umwandlung in int256, damit ein Verlust als negative Zahl dargestellt
        // wird statt einen Unterlauf-Revert auszulösen. SafeCast revertet, falls ein
        // Wert nicht in int256 passt (statt still abzuschneiden).
        profit = SafeCast.toInt256(balanceAfter) - SafeCast.toInt256(balanceBefore) - SafeCast.toInt256(debt);
    }

    /// @notice Revertet, wenn der Profit unter `minProfit` liegt (also auch bei Verlust).
    /// @return profit garantiert >= minProfit
    function requireMinProfit(uint256 balanceBefore, uint256 balanceAfter, uint256 debt, uint256 minProfit)
        internal
        pure
        returns (uint256 profit)
    {
        uint256 required = balanceBefore + debt + minProfit;
        if (balanceAfter < required) revert InsufficientProfit(balanceAfter, required);
        profit = balanceAfter - balanceBefore - debt;
    }
}
