# Strategie-Upgrade: Flash-Loan-Arbitrage-Bot v2

## Kontext

Der Bot lief 52 Minuten auf Base Mainnet und fand 516 Opportunities, aber 0 profitable. Analyse:
- Spreads existieren (bis 0.42%), aber nach Slippage in Low-Liquidity Aerodrome-Pools sind alle Trades unprofitabel
- Geschätzter Profit vs. tatsächlicher Quoted Profit weichen massiv ab (z.B. +$1.83 est. vs -$6,860 quoted)
- Simple Zwei-DEX-Arbitrage (Uniswap V3 <-> Aerodrome) auf Base reicht nicht

## Aktuelle DEX-Landschaft auf Base (Stand Dezember 2026)

Top DEXes nach 24h-Volumen:
1. Aerodrome (Aero): ~$500M-750M/Tag — dominiert Base mit ~60% Marktanteil
2. Uniswap V3: ~$230-340M/Tag
3. PancakeSwap: ~$60-95M/Tag
4. Weitere: SushiSwap, Curve, BaseSwap, Maverick Protocol, Alien Base, DODO

## Aufgabe

Upgrade den Bot von simpler Zwei-DEX-Arbitrage zu einer Multi-Strategie-Engine. Ziel: 4-stelliger Gewinn in einem Jahr mit 100 EUR Startkapital.

## Konkrete Änderungen

### 1. Mehr DEXes als Preisquellen (bot/dex_registry.py — NEU)

Erstelle ein modulares DEX-Registry mit Adaptern für:
- **Aerodrome** (bereits vorhanden, V2 + V3 Pools)
- **Uniswap V3** (bereits vorhanden)
- **PancakeSwap V3** auf Base (Router: 0x1b81D678ffb9C0263b24A97847620C99d213eB14)
- **SushiSwap V3** auf Base
- **BaseSwap** (Uniswap V2 Fork)
- **Curve Finance** auf Base (besonders für Stablecoin-Pools)
- **Maverick Protocol** (Concentrated Liquidity)

Jeder Adapter braucht:
- `get_price(token_in, token_out, amount_in) -> (price, estimated_output)`
- `get_quote(token_in, token_out, amount_in) -> actual_output_after_slippage`
- `get_pool_liquidity(token_a, token_b) -> liquidity_usd`
- Factory/Router-Adressen als Konstanten

### 2. Triangulare Arbitrage (bot/triangular.py — NEU)

Implementiere Multi-Hop-Arbitrage-Erkennung:
- Pfade mit 3 Tokens über 2-3 DEXes: z.B. WETH → USDC (Uniswap) → USDbC (Curve) → WETH (Aerodrome)
- Generiere alle sinnvollen Dreiecks-Routen aus den verfügbaren Token-Paaren und DEXes
- Bewerte jeden Pfad mit echten Quotes (nicht Spot-Preisen) inkl. Fees pro Hop
- Sortiere nach Netto-Profit (nach allen Fees + Gas)

Sinnvolle Dreiecke auf Base:
- WETH/USDC/USDbC (Stablecoin-Arbitrage-Dreieck)
- WETH/USDC/DAI
- WETH/cbETH/USDC
- WETH/USDC/AERO (Aerodrome-Token)
- WETH/USDC/DEGEN
- WETH/USDbC/axlUSDC

### 3. Erweiterte Token-Liste (bot/config.py — UPDATE)

Füge hinzu:
- AERO: 0x940181a94A35A4569E4529A3CDfB74e38FD98631
- DEGEN: 0x4ed4E862860beD51a9570b96d89aF5E1B0Efefed
- axlUSDC: 0xEB466342C4d449BC9f53A865D5Cb90586f405215
- BRETT: 0x532f27101965dd16442E59d40670FaF5eBB142E4
- TOSHI: 0xAC1Bd2486aAf3B5C0fc3Fd868558b082a531B2B4
- USDbC: 0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA (bereits vorhanden)

Besonders kleinere/weniger effiziente Paare können höhere Spreads haben.

### 4. Dynamische Trade-Sizing (bot/trade_sizer.py — NEU)

Statt fixem TRADE_SIZE_USD=10000:
- Lese Pool-Liquidität vor jedem Trade
- Berechne optimale Trade-Größe: max 1-2% der Pool-Liquidität
- Bei kleinen Pools (< $50k): kleinere Trades ($100-500), dafür weniger Slippage
- Bei großen Pools (> $1M): größere Trades ($5k-20k)
- Implementiere eine Funktion `optimal_trade_size(pool_liquidity, spread_pct) -> trade_amount`

### 5. Websocket-basiertes Monitoring (bot/ws_monitor.py — NEU)

Ersetze Polling (POLLING_INTERVAL=10s) durch Event-basiertes Monitoring:
- Subscribiere auf `newHeads` und `newPendingTransactions` via WebSocket
- Reagiere auf neue Blöcke sofort statt alle 10 Sekunden
- Filtere Pending Transactions nach DEX-Router-Adressen (Frontrunning-Erkennung)
- Fallback auf Polling wenn WebSocket-Verbindung abbricht
- WebSocket URL: wss://base-mainnet.g.alchemy.com/v2/{API_KEY} (wenn verfügbar) oder wss://base.publicnode.com

### 6. Profit-Kalkulation überarbeiten (bot/profit_calculator.py — UPDATE)

- Verwende immer `get_quote()` (On-Chain-Simulation) statt Spot-Preis-Schätzung
- Berechne Gas-Kosten in USD basierend auf aktuellem ETH-Preis und Base-Gas
- Mindestprofit dynamisch: max(0.5 USD, 0.1% des Trade-Volumens)
- Tracke historische Profitabilität pro Route und lerne daraus (welche Routen lohnen sich)

### 7. Smart Contract Update (contracts/src/FlashLoanArbitrage.sol — UPDATE)

Erweitere den Contract um:
- Multi-Hop-Swaps (bis zu 4 Hops in einer Transaction)
- PancakeSwap V3 Router-Integration
- SushiSwap V3 Router-Integration
- Curve Pool-Integration (exchange/exchange_underlying)
- Dynamische Router-Auswahl basierend auf DEX-Parameter
- Balancer Flash Loans als Alternative (0% Fee statt Aave 0.05%)

### 8. Datenbank erweitern (bot/database.py — UPDATE)

Neue Felder in opportunities:
- `route_type`: "direct" oder "triangular"
- `num_hops`: Anzahl der Swaps
- `dexes_used`: JSON-Array der verwendeten DEXes
- `pool_liquidity`: Liquidität des kleinsten Pools in der Route
- `gas_cost_usd`: Gas-Kosten in USD

Neue Tabelle `route_performance`:
- route_hash, avg_spread, avg_profit, success_rate, last_profitable

### 9. Hauptlogik anpassen (bot/main.py — UPDATE)

Neuer Flow:
1. Starte WebSocket-Listener für neue Blöcke
2. Bei neuem Block: Parallel alle Preise von allen DEXes abrufen
3. Generiere und bewerte alle direkten UND triangulären Routen
4. Filtere nach Profitabilität (echte Quotes, nicht Schätzungen)
5. Sortiere nach Netto-Profit
6. Führe profitabelste Route aus (wenn Private Key vorhanden)
7. Logge alles in SQLite

### 10. .env erweitern

Neue Variablen:
```
# WebSocket
WS_URL=wss://base.publicnode.com
# Trade Sizing
MIN_TRADE_USD=100
MAX_TRADE_USD=20000
MAX_POOL_IMPACT_PCT=2.0
# Triangular
ENABLE_TRIANGULAR=true
MAX_HOPS=3
# Profitability
MIN_PROFIT_USD=0.50
MIN_PROFIT_PCT=0.1
# DEXes (kommasepariert, welche aktiv sind)
ACTIVE_DEXES=uniswap_v3,aerodrome,pancakeswap,sushiswap,baseswap,curve
```

## Technische Vorgaben

- Python 3.11+, Web3.py, asyncio
- Solidity 0.8.20+, Foundry
- Alle neuen Module mit Type Hints und Docstrings
- Logging mit dem bestehenden Logger-Setup
- Fehlertoleranz: Wenn ein DEX-Adapter fehlschlägt, weitermachen mit den anderen
- RPC: Aktuell https://rpc.nodeflare.app/base/public (kein Alchemy Key vorhanden)
- Kein Private Key konfiguriert — Bot läuft erstmal nur im Monitor-Modus

## Dateistruktur nach Upgrade

```
flash-loan-bot/
├── bot/
│   ├── main.py              (UPDATE)
│   ├── config.py             (UPDATE)
│   ├── price_monitor.py      (UPDATE — nutzt dex_registry)
│   ├── profit_calculator.py  (UPDATE)
│   ├── database.py           (UPDATE)
│   ├── dex_registry.py       (NEU — DEX-Adapter-Registry)
│   ├── dex_adapters/         (NEU — Ordner)
│   │   ├── __init__.py
│   │   ├── base_adapter.py   (Abstract Base Class)
│   │   ├── uniswap_v3.py
│   │   ├── aerodrome.py
│   │   ├── pancakeswap.py
│   │   ├── sushiswap.py
│   │   ├── baseswap.py
│   │   ├── curve.py
│   │   └── maverick.py
│   ├── triangular.py         (NEU)
│   ├── trade_sizer.py        (NEU)
│   └── ws_monitor.py         (NEU)
├── contracts/
│   └── src/
│       └── FlashLoanArbitrage.sol  (UPDATE)
├── data/
│   └── bot.sqlite
├── .env
├── requirements.txt          (UPDATE — websockets hinzufügen)
└── foundry.toml
```

## Priorität

1. Zuerst: DEX-Adapter + Registry (Grundlage für alles)
2. Dann: Triangulare Arbitrage + Trade Sizing
3. Dann: WebSocket-Monitoring
4. Zuletzt: Smart Contract Update

Fang mit Schritt 1 an und arbeite dich durch. Teste nach jedem Schritt, dass der Bot noch startet und Daten sammelt.
