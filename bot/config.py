"""Zentrale Konfiguration des Bots.

Alle Werte, die sich je nach Umgebung ändern (Keys, URLs, Schwellenwerte), kommen aus
der .env. Fest verdrahtet sind nur öffentliche Contract- und Token-Adressen – die wurden
am 2026-12-07 on-chain geprüft (siehe contracts/src/libraries/BaseAddresses.sol).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv
from web3 import Web3

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")  # liest .env aus dem Projekt-Root, egal von wo gestartet

cs = Web3.to_checksum_address  # Adressen mit korrekter Groß/Kleinschreibung (Prüfsumme)


# ───────────────────────────── Hilfsfunktionen ─────────────────────────────

def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _rpc_url(env_name: str, public_fallback: str) -> Tuple[str, bool]:
    """Gibt (url, ist_öffentlicher_fallback) zurück.

    Solange in der .env noch der Platzhalter steht, nutzen wir den öffentlichen
    Base-RPC. Der ist rate-limitiert, reicht aber zum Ausprobieren.
    """
    url = os.getenv(env_name, "").strip()
    if not url or "your_alchemy_api_key" in url:
        return public_fallback, True
    return url, False


# ───────────────────────────── Netzwerke ─────────────────────────────

@dataclass(frozen=True)
class NetworkConfig:
    name: str
    chain_id: int
    rpc_url: str
    using_public_rpc: bool
    aave_addresses_provider: str
    aave_pool: str
    uniswap_v3_factory: str
    uniswap_v3_router: str
    uniswap_v3_quoter: Optional[str]
    aerodrome_router: Optional[str]  # None = auf diesem Netz nicht deployt
    aerodrome_factory: Optional[str]


_mainnet_rpc, _mainnet_public = _rpc_url("BASE_RPC_URL", "https://mainnet.base.org")
_sepolia_rpc, _sepolia_public = _rpc_url("BASE_SEPOLIA_RPC_URL", "https://sepolia.base.org")

NETWORKS: Dict[str, NetworkConfig] = {
    "mainnet": NetworkConfig(
        name="Base Mainnet",
        chain_id=8453,
        rpc_url=_mainnet_rpc,
        using_public_rpc=_mainnet_public,
        aave_addresses_provider=cs("0xe20fCBdBfFC4Dd138cE8b2E6FBb6CB49777ad64D"),
        aave_pool=cs("0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"),
        uniswap_v3_factory=cs("0x33128a8fC17869897dcE68Ed026d694621f6FDfD"),
        uniswap_v3_router=cs("0x2626664c2603336E57B271c5C0b26F421741e481"),  # SwapRouter02
        uniswap_v3_quoter=cs("0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"),  # QuoterV2
        aerodrome_router=cs("0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43"),
        aerodrome_factory=cs("0x420DD381b31aEf6683db6B902084cB0FFECe40Da"),
    ),
    "sepolia": NetworkConfig(
        name="Base Sepolia",
        chain_id=84532,
        rpc_url=_sepolia_rpc,
        using_public_rpc=_sepolia_public,
        aave_addresses_provider=cs("0xE4C23309117Aa30342BFaae6c95c6478e0A4Ad00"),
        aave_pool=cs("0x8bAB6d1b75f19e9eD9fCe8b9BD338844fF79aE27"),
        uniswap_v3_factory=cs("0x4752ba5DBc23f44D87826276BF6Fd6b1C372aD24"),
        uniswap_v3_router=cs("0x94cC0AaC535CCDB3C01d6787D6413C739ae12bc4"),
        uniswap_v3_quoter=None,
        aerodrome_router=None,  # Aerodrome existiert auf Base Sepolia nicht
        aerodrome_factory=None,
    ),
}

# Base-Systemcontract: berechnet die L1-Datengebühr (Base postet Transaktionen auf Ethereum)
GAS_PRICE_ORACLE = cs("0x420000000000000000000000000000000000000F")


# ───────────────────────────── Tokens (Base Mainnet) ─────────────────────────────

@dataclass(frozen=True)
class Token:
    symbol: str
    address: str
    decimals: int
    is_stable: bool  # USD-Stablecoin → Preis ≈ 1 $
    quote_amount: float  # kleine Menge für Preisabfragen (wenig Preiseinfluss)


TOKENS: Dict[str, Token] = {
    "WETH": Token("WETH", cs("0x4200000000000000000000000000000000000006"), 18, False, 0.01),
    "USDC": Token("USDC", cs("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"), 6, True, 10),
    "USDbC": Token("USDbC", cs("0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA"), 6, True, 10),
    "DAI": Token("DAI", cs("0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb"), 18, True, 10),
    "cbETH": Token("cbETH", cs("0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22"), 18, False, 0.01),
}

# Welche Tokens Aave auf Base per Flash Loan verleiht (on-chain: pool.getReservesList()).
# DAI ist NICHT dabei → bei DAI-Paaren muss token_a das andere Token sein.
AAVE_FLASH_LOANABLE = {"WETH", "USDC", "USDbC", "cbETH"}

# USD-Preis nicht-stabiler Tokens: über welchen Uniswap-Pool (Gegen-Token, Fee-Tier)
USD_PRICE_ROUTES: Dict[str, Tuple[str, int]] = {
    "WETH": ("USDC", 500),
    "cbETH": ("WETH", 100),  # cbETH → WETH → USDC
}


# ───────────────────────────── Paare ─────────────────────────────

@dataclass(frozen=True)
class PairConfig:
    """token_a = das Token, das per Flash Loan geliehen wird."""

    token_a: str
    token_b: str
    uniswap_fees: Tuple[int, ...]  # zu vergleichende Uniswap-Fee-Tiers
    aerodrome_stable: bool  # Aerodrome-Pool-Typ

    @property
    def name(self) -> str:
        return f"{self.token_a}/{self.token_b}"


# Ausgewählt nach on-chain gemessener Liquidität (Pools mit nennenswerten Reserven)
PAIRS: List[PairConfig] = [
    PairConfig("WETH", "USDC", (500, 3000), aerodrome_stable=False),
    PairConfig("WETH", "USDbC", (500,), aerodrome_stable=False),
    PairConfig("USDC", "USDbC", (100,), aerodrome_stable=True),
    PairConfig("USDC", "DAI", (100,), aerodrome_stable=True),
    PairConfig("WETH", "cbETH", (100, 500), aerodrome_stable=False),
]


# ───────────────────────────── Bot-Parameter ─────────────────────────────

@dataclass
class BotSettings:
    network: str = field(default_factory=lambda: os.getenv("NETWORK", "mainnet").strip())
    # Mindest-Nettogewinn in USD, ab dem ein Trade als "profitabel" gilt
    min_profit_usd: float = field(default_factory=lambda: _env_float("MIN_PROFIT_USD", 5.0))
    # Ab welcher Preisdifferenz (in %) überhaupt genauer gerechnet wird
    min_spread_pct: float = field(default_factory=lambda: _env_float("MIN_SPREAD_PCT", 0.05))
    # Fiktive Handelsgröße für die Profit-Rechnung
    trade_size_usd: float = field(default_factory=lambda: _env_float("TRADE_SIZE_USD", 10_000))
    # Max. Gas-Einheiten pro Trade (Fork-Test: ~477 000 für einen Round-Trip)
    max_gas_per_trade: int = field(default_factory=lambda: _env_int("MAX_GAS_PER_TRADE", 700_000))
    # Fallback-Schätzung, wenn eth_estimateGas nicht möglich ist
    default_gas_units: int = field(default_factory=lambda: _env_int("DEFAULT_GAS_UNITS", 480_000))
    # Max. Gas-Ausgaben pro Tag in ETH – darüber werden keine Trades mehr ausgelöst
    daily_gas_limit_eth: float = field(default_factory=lambda: _env_float("DAILY_GAS_LIMIT", 0.005))
    # Sekunden zwischen zwei Scans
    polling_interval: float = field(default_factory=lambda: _env_float("POLLING_INTERVAL", 10))
    # Adresse des deployten FlashLoanArbitrage-Contracts (optional, für eth_estimateGas)
    arb_contract: Optional[str] = field(default_factory=lambda: os.getenv("ARB_CONTRACT_ADDRESS", "").strip() or None)
    db_path: Path = field(default_factory=lambda: PROJECT_ROOT / os.getenv("DB_PATH", "data/bot.sqlite"))
    log_file: Path = field(default_factory=lambda: PROJECT_ROOT / os.getenv("LOG_FILE", "logs/bot.log"))

    @property
    def net(self) -> NetworkConfig:
        if self.network not in NETWORKS:
            raise ValueError(f"Unbekanntes NETWORK '{self.network}' – erlaubt: {', '.join(NETWORKS)}")
        return NETWORKS[self.network]


def private_key() -> Optional[str]:
    """Private Key aus der .env – None, solange nur der Platzhalter (lauter Nullen) drinsteht.

    Wird absichtlich NICHT in BotSettings gespeichert, damit er nie versehentlich
    geloggt oder ausgegeben wird.
    """
    key = os.getenv("PRIVATE_KEY", "").strip()
    if not key or set(key.lower().removeprefix("0x")) <= {"0"}:
        return None
    return key
