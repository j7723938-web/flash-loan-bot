"""v3: Liquidationen auf Aave V3 und Morpho Blue (Base), finanziert per Flash Loan.

    discovery   Borrower aus Events finden (vorwärts + rückwärts, Fortschritt in SQLite)
    aave_v3     Health Factors und mögliche Liquidationen bei Aave
    morpho_blue dasselbe für Morpho (pro Market)
    price_feed  Oracle-Preise, beste Swap-Route, Profit
    executor    Simulation per eth_call und – nur wenn ausdrücklich aktiviert – Senden
    engine      verbindet alles (zwei Threads: Scanner und Watcher)
"""
