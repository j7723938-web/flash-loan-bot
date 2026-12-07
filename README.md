# flash-loan-bot

Flash-Loan-Arbitrage-Bot für die **Base L2** (Chain ID 8453, Testnet Base Sepolia 84532).

> ⚠️ Lern- und Experimentierprojekt. Entwicklung und Tests ausschließlich auf Base Sepolia
> bzw. lokalen Forks. Keine echten Private Keys im Repository.

## Architektur

1. **On-Chain (Solidity / Foundry):** Contract leiht per Aave V3 Flash Loan, führt Swaps auf
   DEXes aus und zahlt den Kredit samt Gebühr in derselben Transaktion zurück.
   Ist das nicht möglich, wird die gesamte Transaktion rückgängig gemacht.
2. **Off-Chain (Python):** Beobachtet Preise, rechnet Profitabilität inkl. Gas und Gebühren
   und löst die Transaktion aus.

## Struktur

```
contracts/   Solidity-Contracts
tests/       Foundry-Tests (*.t.sol)
scripts/     Deployment-Skripte (*.s.sol)
bot/         Python-Bot
config/      Konfiguration (Token-/DEX-Adressen etc.)
lib/         Solidity-Abhängigkeiten (via forge install, git submodules)
```

## Setup

```bash
# Solidity
forge install foundry-rs/forge-std
forge build
forge test

# Python (3.10+ empfohlen)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Umgebungsvariablen
cp .env.example .env   # dann Werte eintragen
```
