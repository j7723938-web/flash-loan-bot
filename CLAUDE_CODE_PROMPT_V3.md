# Flash-Loan-Bot v3: Liquidation Bot Upgrade

## Ziel
Erweiterung des bestehenden Flash-Loan-Bots um ein **Liquidation-Monitoring- und Execution-Modul**. Der Bot soll unterbesicherte Positionen auf Aave V3 und Morpho Blue (Base L2) erkennen und per Flash Loan liquidieren, um den Liquidation-Bonus (5–10%) als Gewinn einzustreichen.

**Warum Liquidation statt DEX-Arbitrage?**
- DEX-Arbitrage auf Base ist von MEV-Bots mit Sub-Millisekunden-Latenz dominiert → 0 profitable Routes nach 500+ Scans
- Liquidation-Bonus ist fix (5–7,5% auf Aave V3), nicht von Millisekunden-Timing abhängig
- Flash Loans = null Kapital nötig für die Ausführung
- Base hat $3B+ Lending-TVL über 76 Protokolle
- Weniger Konkurrenz auf L2-Lending-Protokollen als bei DEX-Arbitrage

---

## Architektur-Überblick

```
Bestehend (behalten):
├── bot/config.py              ← erweitern um Liquidation-Parameter
├── bot/database.py            ← erweitern um Liquidation-Tabellen
├── bot/main.py                ← erweitern um Liquidation-Loop
├── bot/ws_monitor.py          ← Block-Events für Liquidation nutzen
├── bot/rpc.py                 ← RPC-Utils wiederverwenden
├── bot/abis.py                ← erweitern um Lending-ABIs
└── contracts/src/FlashLoanArbitrage.sol  ← bestehender Contract

Neu:
├── bot/liquidation/
│   ├── __init__.py
│   ├── monitor.py             ← Health-Factor-Monitoring aller Positionen
│   ├── executor.py            ← Liquidation via Flash Loan ausführen
│   ├── aave_v3.py             ← Aave V3 spezifische Logik
│   ├── morpho_blue.py         ← Morpho Blue spezifische Logik
│   └── price_feed.py          ← Oracle-Preise für Profit-Kalkulation
├── contracts/src/LiquidationExecutor.sol  ← Neuer Liquidation-Contract
└── contracts/test/LiquidationExecutor.t.sol
```

---

## Schritt 1: Aave V3 Liquidation Monitor (`bot/liquidation/aave_v3.py`)

### Aave V3 auf Base — Contract-Adressen

**WICHTIG:** Die exakten Adressen für Aave V3 auf Base müssen per `aave-address-book` oder direkt von der Aave-Governance-Seite bezogen werden. Hier die bekannten Adressen (Stand Dezember 2026, bitte verifizieren):

```python
# Aave V3 Base Adressen — VOR Verwendung on-chain verifizieren!
# Quelle: https://docs.aave.com/developers/deployed-contracts/v3-mainnet/base
AAVE_V3_POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"  # Base Pool
AAVE_V3_POOL_DATA_PROVIDER = "0x2d8A3C5677189723C4cB8873CfC9C8976FDF38Ac"  # PoolDataProvider
AAVE_V3_ORACLE = "0x2Cc0Fc26eD4563A5ce5e8bdcfe1A2878676Ae156"  # AaveOracle

# Alternativ: npm install @bgd-labs/aave-address-book und die Adressen programmatisch laden
```

### getUserAccountData() — Health Factor abfragen

```python
# Pool.getUserAccountData(address user) returns:
# (totalCollateralBase,     # uint256 — Gesamtwert Sicherheiten in Base-Währung
#  totalDebtBase,           # uint256 — Gesamtwert Schulden in Base-Währung  
#  availableBorrowsBase,    # uint256 — Verfügbarer Kreditrahmen
#  currentLiquidationThreshold,  # uint256 — Gewichteter Liquidation-Schwellenwert
#  ltv,                     # uint256 — Loan-to-Value
#  healthFactor)            # uint256 — Health Factor (18 Dezimalstellen)
#
# Health Factor < 1.0 (= 1e18 in wei) → Position ist liquidierbar
```

### Implementierung

```python
"""
Aave V3 Liquidation Monitor für Base L2.

Funktionsweise:
1. Alle Borrower-Adressen sammeln (via Events: Borrow, Supply, Repay)
2. Regelmäßig getUserAccountData() für jeden Borrower aufrufen
3. Positionen mit Health Factor < 1.0 als liquidierbar markieren
4. Für liquidierbare Positionen: optimale Liquidation berechnen

Liquidation auf Aave V3:
- liquidationCall(collateralAsset, debtAsset, user, debtToCover, receiveAToken)
- debtToCover: max 50% der Schulden (100% bei Stablecoins mit HF < 0.95)
- Liquidation Bonus: 5-7.5% je nach Asset auf Base
  - ETH/WETH: 5%
  - USDC: 5%  
  - USDbC: 5%
  - DAI: 5%
  - cbETH: 7.5%
  - wstETH: 7%

Profit = (Collateral erhalten * Preis) - (Schulden bezahlt * Preis) - Gas
       = Liquidation Bonus - Flash Loan Fee (0.05% Aave, 0% Balancer) - Gas
"""

class AaveV3Monitor:
    def __init__(self, web3, pool_address, data_provider_address, oracle_address):
        # Pool-Contract initialisieren
        # Borrower-Liste aus Events aufbauen
        pass
    
    async def scan_borrowers(self):
        """
        Alle aktiven Borrower finden via getLogs():
        - Event: Borrow(address indexed reserve, address user, ...)
        - Filter: von Block X bis latest
        - Deduplizieren und in Set speichern
        
        OPTIMIERUNG: Nicht alle Borrower bei jedem Scan prüfen.
        1. Zuerst: getUserAccountData() per Multicall für alle Borrower
        2. Nur Positionen mit HF < 1.5 in "Watch List" aufnehmen
        3. Watch List häufiger prüfen (alle 2 Blöcke)
        4. Rest seltener prüfen (alle 50 Blöcke)
        """
        pass
    
    async def get_liquidatable_positions(self):
        """
        Returns: Liste von Positionen mit HF < 1.0
        Jede Position enthält:
        - borrower: address
        - health_factor: float
        - total_collateral_usd: float
        - total_debt_usd: float
        - collateral_assets: list[dict]  # {token, amount, price}
        - debt_assets: list[dict]        # {token, amount, price}
        - best_liquidation: dict         # optimale Liquidation
        """
        pass
    
    async def calculate_optimal_liquidation(self, position):
        """
        Für eine liquidierbare Position die profitabelste Liquidation berechnen:
        1. Welches Collateral hat den höchsten Liquidation Bonus?
        2. Welche Schuld hat die höchste Balance (mehr Volumen = mehr Profit)?
        3. Max debtToCover = 50% der Schuld (100% bei Stablecoins mit HF < 0.95)
        4. Profit = (collateral_received * price) - (debt_paid * price) - gas - flash_fee
        5. Nur ausführen wenn Profit > MIN_PROFIT_USD
        """
        pass
```

### Borrower-Discovery via Events

```python
# Events die wir tracken müssen:
BORROW_EVENT = "Borrow(address,address,address,uint256,uint8,uint256,uint16)"
# topic0: keccak256(BORROW_EVENT)

# Effizientes Scannen:
# 1. Beim ersten Start: Alle Borrow-Events seit Pool-Deployment scannen
#    → Base Block für Aave V3 Deployment recherchieren
# 2. Danach: Nur neue Blöcke scannen (inkrementell)
# 3. Borrower-Set in SQLite cachen

# Multicall für Batch-Abfragen:
# Statt 1000 einzelne getUserAccountData() Calls:
# → Multicall3 (0xcA11bde05977b3631167028862bE2a173976CA11) verwenden
# → Alle in einem RPC-Call bündeln
```

---

## Schritt 2: Morpho Blue Liquidation Monitor (`bot/liquidation/morpho_blue.py`)

### Morpho Blue auf Base

```python
# Morpho Blue Contract auf Base
# WICHTIG: Adresse on-chain verifizieren!
MORPHO_BLUE_BASE = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"

# Morpho Blue funktioniert anders als Aave:
# - Markets statt Pools (jeder Market = ein Collateral/Debt-Paar mit spezifischem Oracle und LLTV)
# - Keine globale Health Factor — stattdessen pro-Market Position
# - Liquidation wenn: borrowShares * price > collateral * LLTV
# - Kein fester Liquidation Bonus — stattdessen Liquidation Incentive Factor (LIF)
#   basierend auf LLTV des Markets

# Morpho hat ein offizielles Open-Source Liquidation-Bot-Repo:
# https://github.com/morpho-org/morpho-blue-liquidation-bot
# → Als Referenz nutzen, aber eigene Implementierung in Python bauen
```

### Morpho Blue Liquidation Mechanik

```python
"""
Morpho Blue Liquidation:

1. Markets auflisten:
   - Morpho.idToMarketParams(id) für jeden aktiven Market
   - Oder: CreateMarket Events scannen
   
2. Positionen pro Market prüfen:
   - Morpho.position(id, borrower) → (supplyShares, borrowShares, collateral)
   - Market-Daten: Morpho.market(id) → (totalSupplyAssets, totalSupplyShares, 
     totalBorrowAssets, totalBorrowShares, lastUpdate, fee)
   
3. Liquidierbar wenn:
   - borrowAssets = borrowShares * totalBorrowAssets / totalBorrowShares
   - collateralValue = collateral * oraclePrice
   - borrowValue = borrowAssets * 1
   - Position ist liquidierbar wenn: borrowValue > collateralValue * LLTV
   
4. Liquidation ausführen:
   - Morpho.liquidate(MarketParams, borrower, seizedAssets, repaidShares, data)
   - Flash Loan callback in `data` für atomare Ausführung

5. Liquidation Incentive:
   - LIF = min(maxLIF, 1 / (1 - cursor * (1 - 1/LLTV)))
   - Typisch: 5-15% je nach LLTV des Markets
   - Höherer LLTV → niedrigerer Bonus (weniger Risiko = weniger Belohnung)
"""

class MorphoBlueMonitor:
    def __init__(self, web3, morpho_address):
        pass
    
    async def get_active_markets(self):
        """Alle aktiven Morpho Blue Markets auf Base finden."""
        pass
    
    async def scan_market_positions(self, market_id):
        """Alle Borrower in einem Market scannen."""
        pass
    
    async def check_liquidatable(self, market_id, borrower):
        """Prüfen ob eine Position liquidierbar ist."""
        pass
```

---

## Schritt 3: Liquidation Smart Contract (`contracts/src/LiquidationExecutor.sol`)

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/**
 * LiquidationExecutor — Flash-Loan-basierte Liquidation auf Base L2
 * 
 * Ablauf für Aave V3 Liquidation:
 * 1. Flash Loan aufnehmen (Debt-Token des Borrowers)
 * 2. Aave Pool.liquidationCall() ausführen
 * 3. Collateral-Token erhalten (mit Liquidation Bonus)
 * 4. Collateral auf DEX in Debt-Token swappen
 * 5. Flash Loan + Fee zurückzahlen
 * 6. Profit = Überschuss behalten
 *
 * Ablauf für Morpho Blue Liquidation:
 * 1. Flash Loan aufnehmen (Loan-Token des Markets)
 * 2. Morpho.liquidate() ausführen  
 * 3. Collateral-Token erhalten
 * 4. Collateral auf DEX in Loan-Token swappen
 * 5. Flash Loan + Fee zurückzahlen
 * 6. Profit behalten
 *
 * WICHTIG: Beide Abläufe nutzen die bestehenden DEX-Router 
 * aus FlashLoanArbitrage.sol für den Collateral-Swap.
 */

// Interfaces die benötigt werden:
// - IPool (Aave V3): liquidationCall()
// - IMorpho: liquidate()
// - IFlashLoanSimpleReceiver (Aave): executeOperation()
// - IFlashLoanRecipient (Balancer): receiveFlashLoan()
// - DEX Router Interfaces (bereits in FlashLoanArbitrage.sol)

// Contract-Struktur:
// - Erbt von IFlashLoanSimpleReceiver und IFlashLoanRecipient
// - Owner-only Funktionen (wie FlashLoanArbitrage.sol)
// - Whitelisted Exchanges für Collateral-Swap
// - Unterstützt Aave V3 UND Balancer als Flash-Loan-Quelle
//   (Balancer hat 0% Fee → bevorzugen wenn Token verfügbar)

// Funktionen:
// 1. executeLiquidation(
//      LiquidationType liquidationType,  // AAVE_V3 oder MORPHO_BLUE
//      address flashLoanToken,           // Token für Flash Loan
//      uint256 flashLoanAmount,          // Menge
//      FlashSource flashSource,          // AAVE oder BALANCER
//      bytes calldata liquidationData    // Encoded Liquidation-Parameter
//    )
//
// 2. executeOperation() — Aave Flash Loan Callback
//    → Dekodiert liquidationData
//    → Führt liquidationCall() oder morpho.liquidate() aus
//    → Swappt Collateral → Debt-Token via DEX
//    → Zahlt Flash Loan zurück
//
// 3. receiveFlashLoan() — Balancer Flash Loan Callback
//    → Gleiche Logik wie executeOperation()

// Sicherheit:
// - Nur Owner kann executeLiquidation() aufrufen
// - Nur Pool/Vault dürfen Callbacks aufrufen
// - Token-Approvals nur an whitelisted Exchanges
// - Profit-Check: Revert wenn kein Profit nach Gas
```

### Foundry Tests

```
contracts/test/LiquidationExecutor.t.sol:
- Unit Tests (Anvil):
  - testOnlyOwnerCanExecute()
  - testOnlyPoolCanCallback()
  - testRevertOnZeroProfit()
  - testWhitelistedExchangesOnly()
  
- Fork Tests (Base Mainnet Fork):
  - testAaveLiquidation_Fork() 
    → Simuliert unterbesicherte Position
    → Führt Liquidation durch
    → Prüft Profit
  - testMorphoLiquidation_Fork()
  - testBalancerFlashLoan_Fork()
  - testCollateralSwapViaUniswap_Fork()
```

---

## Schritt 4: Liquidation Executor (`bot/liquidation/executor.py`)

```python
"""
Führt profitable Liquidationen aus.

Ablauf:
1. Monitor findet liquidierbare Position
2. Executor berechnet optimale Parameter:
   - Welcher Flash-Loan-Token? (der Debt-Token)
   - Welche Flash-Loan-Quelle? (Balancer bevorzugt wegen 0% Fee)
   - Welchen DEX für Collateral-Swap? (bester Preis via bestehende DEX-Registry)
   - Wie viel Debt abdecken? (max 50% bei Aave, variabel bei Morpho)
3. Profit-Simulation via eth_call (Dry Run)
4. Wenn profitabel: Transaktion senden
5. Ergebnis in Datenbank loggen

Gas-Strategie auf Base:
- Base L2 hat extrem niedrige Gas-Kosten (<$0.01 pro Tx)
- Gas Price: typ. 0.001-0.01 Gwei
- Priorität: Schnelligkeit > Gas-Sparen
- Gas Limit: 3.000.000 (wie bestehend)
"""

class LiquidationExecutor:
    def __init__(self, web3, contract, dex_registry, config):
        pass
    
    async def execute_liquidation(self, position, protocol="aave_v3"):
        """
        1. Optimale Swap-Route für Collateral → Debt finden
        2. Flash-Loan-Parameter encodieren
        3. eth_call Simulation
        4. Wenn profitabel: sendTransaction
        5. Receipt prüfen und loggen
        """
        pass
    
    async def simulate_profit(self, params):
        """
        Dry-Run via eth_call:
        - Simuliert die gesamte Transaktion
        - Gibt erwarteten Profit zurück
        - Revert = nicht profitabel
        """
        pass
    
    def encode_liquidation_data(self, position, swap_route, protocol):
        """
        ABI-encode der Liquidation-Parameter für den Smart Contract.
        """
        pass
```

---

## Schritt 5: Oracle/Preis-Feed (`bot/liquidation/price_feed.py`)

```python
"""
Preis-Feeds für Liquidation-Profit-Berechnung.

Quellen:
1. Aave Oracle (on-chain) — für Health-Factor-Berechnung
2. DEX-Preise (bestehende Adapter) — für Swap-Profit-Berechnung
3. Chainlink Feeds (optional) — als Cross-Check

Wichtig: Die Oracle-Preise bestimmen, WANN eine Position liquidierbar ist.
Die DEX-Preise bestimmen, OB die Liquidation PROFITABEL ist.
Diskrepanz zwischen Oracle und DEX = Risiko (oder Chance).
"""

class PriceFeed:
    def __init__(self, web3, aave_oracle, dex_registry):
        pass
    
    async def get_oracle_price(self, token_address):
        """Aave Oracle Preis in USD (Base-Währung)."""
        pass
    
    async def get_dex_price(self, token_in, token_out, amount):
        """Bester DEX-Preis via bestehende DEX-Registry."""
        pass
    
    async def calculate_liquidation_profit(self, position, protocol):
        """
        Berechnet erwarteten Profit einer Liquidation:
        
        Für Aave V3:
        profit = (collateral_amount * (1 + liquidation_bonus) * dex_price) 
               - (debt_amount * oracle_price)
               - flash_loan_fee
               - estimated_gas_cost
               
        Für Morpho Blue:
        profit = (seized_collateral * dex_price)
               - (repaid_debt * oracle_price)  
               - flash_loan_fee
               - estimated_gas_cost
        """
        pass
```

---

## Schritt 6: Datenbank-Erweiterung (`bot/database.py`)

```sql
-- Neue Tabellen hinzufügen:

CREATE TABLE IF NOT EXISTS borrowers (
    address TEXT PRIMARY KEY,
    protocol TEXT NOT NULL,          -- 'aave_v3' oder 'morpho_blue'
    market_id TEXT,                  -- Nur für Morpho Blue
    health_factor REAL,
    total_collateral_usd REAL,
    total_debt_usd REAL,
    last_checked TIMESTAMP,
    watch_priority TEXT DEFAULT 'normal'  -- 'high' wenn HF < 1.5
);

CREATE TABLE IF NOT EXISTS liquidations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    protocol TEXT NOT NULL,
    borrower TEXT NOT NULL,
    collateral_token TEXT,
    debt_token TEXT,
    debt_repaid REAL,
    collateral_received REAL,
    profit_usd REAL,
    gas_cost_usd REAL,
    flash_source TEXT,              -- 'aave' oder 'balancer'
    tx_hash TEXT,
    status TEXT,                    -- 'success', 'reverted', 'simulated'
    health_factor_before REAL,
    health_factor_after REAL
);

CREATE TABLE IF NOT EXISTS monitored_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    protocol TEXT NOT NULL,
    borrower TEXT NOT NULL,
    market_id TEXT,
    health_factor REAL,
    potential_profit_usd REAL,
    checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    liquidatable BOOLEAN DEFAULT FALSE
);
```

---

## Schritt 7: Config-Erweiterung (`bot/config.py`)

```python
# Neue .env Parameter (zu .env und .env.example hinzufügen):

# ── v3: Liquidation Bot ──
ENABLE_LIQUIDATION=true
LIQUIDATION_PROTOCOLS=aave_v3,morpho_blue
MIN_LIQUIDATION_PROFIT_USD=0.50
MAX_LIQUIDATION_GAS=5000000
BORROWER_SCAN_INTERVAL=50          # Alle X Blöcke neue Borrower suchen
HEALTH_CHECK_INTERVAL=2            # Alle X Blöcke Watch-List prüfen
HEALTH_WATCH_THRESHOLD=1.5         # HF unter diesem Wert → Watch List
LIQUIDATION_DRY_RUN=true           # Erst simulieren, nicht ausführen

# Aave V3 Base Adressen
AAVE_V3_POOL=0xA238Dd80C259a72e81d7e4664a9801593F98d1c5
AAVE_V3_DATA_PROVIDER=0x2d8A3C5677189723C4cB8873CfC9C8976FDF38Ac
AAVE_V3_ORACLE=0x2Cc0Fc26eD4563A5ce5e8bdcfe1A2878676Ae156

# Morpho Blue Base
MORPHO_BLUE_ADDRESS=0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb
```

---

## Schritt 8: Main-Loop Integration (`bot/main.py`)

```python
"""
Erweiterung des bestehenden Main-Loops:

Aktuell:
1. DEX-Preise scannen (Arbitrage)
2. Profitable Routes suchen
3. (Noch nie profitabel gewesen)

Neu (parallel):
1. DEX-Arbitrage weiter laufen lassen (kostet nichts)
2. Liquidation-Monitor starten:
   a. Borrower-Discovery (alle BORROWER_SCAN_INTERVAL Blöcke)
   b. Health-Factor-Check (alle HEALTH_CHECK_INTERVAL Blöcke)
   c. Liquidierbare Positionen → Profit berechnen → ausführen

Der bestehende WebSocket-Monitor (ws_monitor.py) liefert bereits
Block-Events. Diese für den Liquidation-Monitor mitnutzen:
- Neuer Block → Health Factors der Watch List prüfen
- Neuer Block → Neue Liquidation-Möglichkeiten?
"""
```

---

## Schritt 9: Token-Adressen auf Base

```python
# Häufig verwendete Token auf Base (für Liquidation-Swaps):
BASE_TOKENS = {
    "WETH":   "0x4200000000000000000000000000000000000006",
    "USDC":   "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "USDbC":  "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA",  # Bridged USDC
    "DAI":    "0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb",
    "cbETH":  "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22",
    "wstETH": "0xc1CBa3fCea344f92D9239c08C0568f6F2F0ee452",
    "AERO":   "0x940181a94A35A4569E4529A3CDfB74e38FD98631",
    "rETH":   "0xB6fe221Fe9EeF5aBa221c348bA20A1Bf5e73624c",
}

# HINWEIS: Alle Adressen VOR Verwendung on-chain verifizieren!
# Besonders Morpho Blue Adresse und Aave V3 Pool auf Base.
```

---

## Schritt 10: Ausführungsreihenfolge

1. **Contracts**: `LiquidationExecutor.sol` schreiben + Tests
2. **ABIs**: Lending-Protocol-ABIs zu `bot/abis.py` hinzufügen
3. **Config**: Neue Parameter in `config.py`, `.env`, `.env.example`
4. **Database**: Neue Tabellen in `database.py`
5. **Price Feed**: `bot/liquidation/price_feed.py`
6. **Aave Monitor**: `bot/liquidation/aave_v3.py`
7. **Morpho Monitor**: `bot/liquidation/morpho_blue.py`
8. **Executor**: `bot/liquidation/executor.py`
9. **Main Integration**: `bot/main.py` erweitern
10. **Tests**: Alles testen (Unit + Fork Tests)

---

## Wichtige Hinweise

### Contract-Adressen verifizieren
Alle Contract-Adressen in diesem Prompt sind aus der Recherche vom Dezember 2026. **Vor dem Deployment müssen alle Adressen on-chain verifiziert werden:**
```bash
# Aave V3 Pool auf Base verifizieren:
cast call <POOL_ADDRESS> "getReservesList()(address[])" --rpc-url $BASE_RPC_URL

# Morpho Blue auf Base verifizieren:
cast call <MORPHO_ADDRESS> "owner()(address)" --rpc-url $BASE_RPC_URL
```

### Dry-Run-Modus
Der Bot startet im `LIQUIDATION_DRY_RUN=true` Modus:
- Monitort Positionen und berechnet Profits
- Führt eth_call Simulationen durch
- Loggt alles in die Datenbank
- Sendet aber KEINE echten Transaktionen
- Erst nach Validierung der Ergebnisse auf `false` setzen

### Morpho Blue Referenz
Das offizielle Morpho-Liquidation-Bot-Repo ist eine gute Referenz:
https://github.com/morpho-org/morpho-blue-liquidation-bot
→ In TypeScript geschrieben, aber die Logik ist übertragbar

### Bestehende Infrastruktur nutzen
- DEX-Registry + Adapter für Collateral-Swaps wiederverwenden
- WebSocket-Monitor für Block-Events wiederverwenden
- Multicall für Batch-Abfragen wiederverwenden
- SQLite-Datenbank erweitern (nicht ersetzen)
- Flash-Loan-Logik (Aave + Balancer) aus bestehendem Contract übernehmen

### Gas auf Base
- Typische Liquidation-Transaktion: 500.000–2.000.000 Gas
- Gas-Kosten auf Base: <$0.01 pro Transaktion
- Flash-Loan-Fee: 0.05% (Aave) oder 0% (Balancer)
- Selbst kleine Liquidationen ($50+) können profitabel sein

---

## Zusammenfassung

Dieses Upgrade fügt dem bestehenden Flash-Loan-Bot ein Liquidation-Modul hinzu, das:
1. **Aave V3** und **Morpho Blue** auf Base L2 überwacht
2. Unterbesicherte Positionen (Health Factor < 1.0) erkennt
3. Per **Flash Loan** liquidiert (null eigenes Kapital nötig)
4. Den **Liquidation Bonus** (5–10%) als Profit einstreicht
5. Die bestehende DEX-Infrastruktur für Collateral-Swaps nutzt
6. Im **Dry-Run-Modus** startet zur sicheren Validierung

Der Bot läuft weiterhin parallel mit dem DEX-Arbitrage-Scanner. Beide Module teilen sich die RPC-Verbindung, WebSocket-Events und Datenbank.
