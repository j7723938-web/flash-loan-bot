# flash-loan-bot

Flash-Loan-Arbitrage über **7 DEXes** auf **Base L2** (Chain ID 8453, Testnet Base Sepolia 84532):
Uniswap V3, Aerodrome (V2 + Slipstream), PancakeSwap V3, SushiSwap V3, BaseSwap, Curve, Maverick V2.

> ⚠️ Lern- und Experimentierprojekt. Der Python-Bot handelt **nicht**, er beobachtet nur.
> Keine echten Private Keys im Repository; Deployments nur auf Base Sepolia oder einem lokalen Fork.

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

## Struktur

```
contracts/src/              FlashLoanArbitrage.sol (v2, Multi-Hop)
contracts/src/interfaces/   Uniswap V3 (Router02 + klassisch), Aerodrome, Slipstream, V2-Router, Curve, Balancer
contracts/src/libraries/    ArbitrageLib (Approvals, Deadline, Profit), BaseAddresses (alle Adressen)
contracts/test/             Unit-Tests (Mocks, alle DEX-Typen) + Mainnet-Fork-Tests
contracts/script/           Deploy.s.sol (schaltet die Router der Chain frei)
bot/                        Python-Bot (siehe Architektur), bot/dex_adapters/ = ein Adapter pro DEX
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
```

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
