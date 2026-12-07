# flash-loan-bot

Flash-Loan-Arbitrage zwischen **Uniswap V3** und **Aerodrome** auf **Base L2**
(Chain ID 8453, Testnet Base Sepolia 84532).

> ⚠️ Lern- und Experimentierprojekt. Der Python-Bot handelt (noch) nicht, er beobachtet nur.
> Keine echten Private Keys im Repository; Deployments nur auf Base Sepolia.

## Architektur

```
 Python-Bot (off-chain)                        FlashLoanArbitrage (on-chain)
 ───────────────────────                       ─────────────────────────────
 PriceMonitor   slot0 / getAmountOut ──┐       requestFlashLoan()  [onlyOwner]
 ProfitCalculator  Modell + Quotes     │         └─ Aave V3 flashLoanSimple
 Database       SQLite + Logs          │              └─ executeOperation()
 main.py        Polling-Loop ──────────┘                   1. Swap DEX A
                (Trigger: kommt später)                    2. Swap DEX B zurück
                                                           3. Profit ≥ minProfit? sonst revert
                                                           4. Rückzahlung genehmigen, Profit → Owner
```

## Struktur

```
contracts/src/          FlashLoanArbitrage.sol, SimpleStorage.sol
contracts/src/interfaces/   IUniswapV3Router, IAerodromeRouter
contracts/src/libraries/    ArbitrageLib (Approvals, Deadline, Profit), BaseAddresses
contracts/test/         Unit-Tests (Mocks) + Mainnet-Fork-Test
contracts/script/       Deploy.s.sol
bot/                    Python: config, price_monitor, profit_calculator, database, main
lib/                    forge-std, aave-v3-core, openzeppelin-contracts (git submodules)
```

## Befehle

```bash
# Solidity
forge build
forge test -vvv
BASE_FORK_URL=https://mainnet.base.org forge test --match-contract Fork -vvv   # echter Fork

# Deployment Base Sepolia (PRIVATE_KEY + BASE_SEPOLIA_RPC_URL in .env)
forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia             # Trockenlauf
forge script contracts/script/Deploy.s.sol --rpc-url base_sepolia --broadcast # wirklich

# Python-Bot
source .venv/bin/activate
python bot/main.py --once     # ein Scan
python bot/main.py            # Dauerschleife, Ctrl+C beendet sauber
python bot/main.py --debug    # mit allen Einzelpreisen
```

Daten landen in `data/bot.sqlite`, Logs in `logs/bot.log` (beides git-ignoriert).

## Wichtige Erkenntnisse

- **Aerodrome gibt es nicht auf Base Sepolia.** Die volle Arbitrage ist nur auf Mainnet
  bzw. einem Mainnet-Fork testbar. Der Bot liest deshalb Mainnet-Preise (nur lesen = kostenlos).
- **Aave verleiht auf Base kein DAI** → bei DAI-Paaren ist das andere Token das Flash-Loan-Asset.
- **Aave-Gebühr:** 5 bps (0,05 %), wird zur Laufzeit on-chain gelesen.
- **Gas:** Ein Round-Trip im Fork-Test verbraucht ~477 000 Gas.
- **Spread ≠ Gewinn:** Viele Aerodrome-Pools sind klein. Der Bot prüft deshalb zusätzlich mit
  echten DEX-Quotes, die den Preiseinfluss des eigenen Trades enthalten.
