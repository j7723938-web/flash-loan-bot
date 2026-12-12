# flash-loan-bot

Flash-Loan-Arbitrage über **7 DEXes** auf **Base L2** (Chain ID 8453, Testnet Base Sepolia 84532):
Uniswap V3, Aerodrome (V2 + Slipstream), PancakeSwap V3, SushiSwap V3, BaseSwap, Curve, Maverick V2.

Dazu (v3) **Liquidationen auf Aave V3 und Morpho Blue**, ebenfalls per Flash Loan finanziert.

> ⚠️ Lern- und Experimentierprojekt. Standardmäßig handelt der Bot **nicht**: Der Arbitrage-Teil beobachtet nur,
> das Liquidations-Modul simuliert (`LIQUIDATION_DRY_RUN=true`). Keine echten Private Keys im Repository.

## Architektur

```
 Python-Bot (off-chain)                              FlashLoanArbitrage v2 (on-chain)
 ───────────────────────                             ────────────────────────────────
 ws_monitor     newHeads per WebSocket ─┐            executeArbitrage(quelle, asset, betrag, route) [onlyOwner]
                (Fallback: Polling)     │              ├─ Aave V3 flashLoanSimple  (0,05 %)
 dex_registry   7 DEX-Adapter, Pool-    │              └─ Balancer V2 flashLoan    (0 %)
                Discovery, Multicall    │                   └─ Callback:
 price_monitor  direkte Routen          │                        Hop 1..4: Swap über den DEX-Typ des Hops
 triangular     Dreiecks-Routen         │                        (Uniswap/Pancake/Sushi/Aerodrome/Slipstream/
 trade_sizer    optimale Trade-Größe    │                         BaseSwap/Curve), nur freigeschaltete Router
 profit_calc.   Quotes, Gas, Flash-Fee  │                        Profit ≥ minProfit? sonst revert
 route_encoder  Route → Contract-Hops   │                        Rückzahlung, Profit → Owner
 database       SQLite, Routen-Lernen   │
 main.py        Scan bei neuem Block ───┘
```

### Liquidationen (v3)

```
 liq-scanner (alle 50 Blöcke)                        liq-watcher (alle 2 Blöcke)
 ────────────────────────────                        ───────────────────────────
 discovery   Borrow/Repay-Events → borrowers-Tabelle  1 Multicall: alle Oracle-Preise
             (vorwärts + Historie rückwärts)          → nur Positionen prüfen, die dadurch unter
 aave_v3     Health Factors rollierend auffrischen      HF 1 gefallen sein können (Morpho: lokal gerechnet)
 morpho_blue HF < 1,5 → Watch-List                    → Kandidaten (Collateral × Schuld × Größe)
 price_feed  liquide Swap-Pools aktualisieren         → beste Swap-Route + Flash-Quelle → Netto-Profit
                                                      → executor: eth_call des echten Contract-Codes
```

`LiquidationExecutor.sol`: Flash Loan (Morpho 0 % / Balancer 0 % / Aave 0,05 %) → `liquidationCall` bzw.
`Morpho.liquidate` → Collateral über freigeschaltete DEXes tauschen → zurückzahlen → Gewinn an den Owner,
sonst revert. Zum Simulieren ist **kein Deployment nötig**: Der Bot blendet den Contract per State-Override ein.

## Struktur

```
contracts/src/              FlashLoanArbitrage.sol (v2, Multi-Hop), LiquidationExecutor.sol (v3)
contracts/src/interfaces/   Uniswap V3 (Router02 + klassisch), Aerodrome, Slipstream, V2-Router, Curve, Balancer
contracts/src/libraries/    ArbitrageLib (Approvals, Deadline, Profit), BaseAddresses (alle Adressen)
contracts/test/             Unit-Tests (Mocks, alle DEX-Typen) + Mainnet-Fork-Tests
contracts/script/           Deploy.s.sol (schaltet die Router der Chain frei), DeployLiquidation.s.sol
bot/                        Python-Bot (siehe Architektur), bot/dex_adapters/ = ein Adapter pro DEX
bot/liquidation/            Liquidations-Modul
tests/                      Python-Unit-Tests + live_simulation.py (Probe gegen Mainnet, sendet nichts)
lib/                        forge-std, aave-v3-core, openzeppelin-contracts (git submodules)
```

## Befehle

```bash
# Solidity
forge build
forge test -vvv
BASE_FORK_URL=https://base-rpc.publicnode.com forge test --match-contract Fork -vv   # echte DEXes, lokaler Fork

# Deployment Base Sepolia (PRIVATE_KEY + BASE_SEPOLIA_RPC_URL in .env)
forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia             # Trockenlauf
forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia --broadcast # wirklich

# Python-Bot
source .venv/bin/activate
python bot/main.py --once     # ein Scan
python bot/main.py            # Dauerschleife (WebSocket), Ctrl+C beendet sauber
python bot/main.py --debug    # mit allen Einzelpreisen
python bot/main.py --liquidation-only [--once]   # nur Liquidationen (braucht einmal `forge build`)

# Python-Tests
python -m unittest discover tests
python tests/live_simulation.py   # echte Positionen, künstlich gesenkter Oracle-Preis, nur eth_call

# Ergebnisse ansehen
sqlite3 -header -column data/bot.sqlite "SELECT timestamp, protocol, collateral_token, debt_token,
  round(profit_usd,2) profit, status, note FROM liquidations ORDER BY id DESC LIMIT 20"
```

### Liquidationen wirklich ausführen

Bewusst drei getrennte Schritte, fehlt einer, wird weiter nur simuliert: `DeployLiquidation.s.sol` auf Mainnet
ausführen, `LIQUIDATION_CONTRACT_ADDRESS` eintragen (PRIVATE_KEY = Owner, etwas ETH für Gas),
`LIQUIDATION_DRY_RUN=false`. Jede Transaktion wird vorher simuliert und revertet on-chain, wenn der Gewinn unter
Mindestprofit + Gas liegt. Reverts kosten trotzdem Gas; `DAILY_GAS_LIMIT` begrenzt das. Vorher im Dry-Run über
mehrere volatile Tage prüfen, ob die simulierten Chancen real erreichbar gewesen wären.

Daten landen in `data/bot.sqlite` (inkl. Tabelle `route_performance`), Pool-Cache in `data/pools.json`,
Logs in `logs/bot.log` (alles git-ignoriert). Alle Einstellungen: siehe `.env.example`.

## Wichtige Erkenntnisse (gemessen, Stand 2026-12-08)

- **Nach Gebühren ist aktuell keine Route profitabel.** Die "Spreads" zwischen DEXes verschwinden,
  sobald Swap-Gebühren und der Preiseinfluss des eigenen Trades eingerechnet sind. Bester direkter
  Round-Trip ≈ −0,001 %, bestes Dreieck ≈ −0,02 %. Der Bot entscheidet daher nur auf Basis echter Quotes.
- **Base hat einen privaten Mempool.** Öffentliche WebSocket-Endpunkte liefern keine Pending-Transaktionen –
  Frontrunning-Erkennung ist so nicht möglich. `newHeads` funktioniert (~5 Blöcke/s).
- **Balancer-Flash-Loans kosten 0 %**, der Vault auf Base hält aber nur ~23 WETH / ~48k USDC.
  `FLASH_SOURCE=auto` nimmt Balancer, wenn genug da ist, sonst Aave (0,05 %).
- **Gas (Fork-Tests):** direkt ~530k, Curve-cbETH + Uniswap ~660k, Dreieck über den Curve-4pool ~2,15 Mio.
  Auf Base kostet das trotzdem nur ~0,005–0,02 $.
- **Router-Unterschiede:** Uniswap nutzt auf Base den SwapRouter02 (ohne `deadline`),
  PancakeSwap/SushiSwap den klassischen Router (mit `deadline`) – on-chain per Selector geprüft.
- **Maverick** wird beobachtet, kann vom Contract aber nicht gehandelt werden (eigene Router-Logik).
- **Aerodrome und Balancer gibt es nicht auf Base Sepolia** → volle Tests nur per Mainnet-Fork.
- **Aave verleiht auf Base kein DAI** → bei DAI-Paaren ist das andere Token das Flash-Loan-Asset.
- **Öffentliche RPCs** limitieren stark (HTTP 429) → der Bot wechselt automatisch zwischen mehreren Endpunkten.

### Liquidationen (gemessen, Stand 2026-12-12)

- **Sie kommen in Schüben.** In 30 Tagen gab es auf Base 4 340 Aave- und 36 479 Morpho-Liquidationen, davon 90 % bzw.
  75 % an nur drei Tagen. An ruhigen Tagen sind es oft nur eine Handvoll.
- **Es gibt Konkurrenz:** 154 Liquidatoren bei Aave, 521 bei Morpho; die Top 5 holen je ~70 % des Volumens.
- **Tempo:** Bei 150 zufälligen Aave-Liquidationen mit WETH-Collateral lag das letzte Oracle-Update im Median 18 Blöcke
  (3,6 s) zurück, nur 2 waren im selben Block. Sekunden zählen also, Mikrosekunden eher nicht.
- **Bonus ist nicht gleich Gewinn:** Aave behält 10 % des Bonus. Im E-Mode beträgt er oft nur 1–2 % statt 5–10 %.
- **Morpho ist die beste Flash-Loan-Quelle:** 0 % Gebühr, ~88 700 WETH und ~226 Mio. USDC verfügbar.
- **Aaves Regeln (seit v3.3):** max. 50 % der Gesamtschuld, außer HF ≤ 0,95 oder Collateral/Schuld < 2 000 $; bei
  Teil-Liquidation müssen auf beiden Seiten ≥ 1 000 $ übrig bleiben (`MustNotLeaveDust`).
- **Öffentliche RPCs liefern nur ~31 Tage Event-Historie.** Borrower ohne Aktivität seitdem fehlen. Mit einem
  Archiv-RPC `BORROWER_LOOKBACK_BLOCKS=0` setzen.
