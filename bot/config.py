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


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    return raw in ("1", "true", "yes", "ja") if raw else default


def _env_addr(name: str, default: Optional[str] = None) -> Optional[str]:
    raw = os.getenv(name, "").strip()
    return Web3.to_checksum_address(raw.lower()) if raw else default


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

# Ausweich-RPCs (öffentlich, ohne Key; am 2026-12-08 auf Erreichbarkeit geprüft).
# Werden der Reihe nach genutzt, wenn der Haupt-RPC drosselt (429) oder ausfällt.
RPC_FALLBACKS: List[str] = [
    u.strip() for u in os.getenv(
        "BASE_RPC_FALLBACK_URLS",
        "https://mainnet.base.org,https://base-rpc.publicnode.com,https://base.drpc.org",
    ).split(",") if u.strip()
]

def _ws_url() -> str:
    """WS_URL aus .env; sonst Alchemy (falls echter Key gesetzt), sonst publicnode (öffentlich)."""
    url = os.getenv("WS_URL", "").strip()
    if url:
        return url
    key = os.getenv("ALCHEMY_API_KEY", "").strip()
    if key and "your_alchemy_api_key" not in key:
        return f"wss://base-mainnet.g.alchemy.com/v2/{key}"
    return "wss://base.publicnode.com"  # am 2026-12-08 getestet: newHeads ok


# Balancer V2 Vault (Base Mainnet): Flash Loans mit 0 % Gebühr, aber wenig Liquidität
BALANCER_VAULT = "0xBA12222222228d8Ba445958a75a0704d566BF2C8"


# Morpho Blue (Base Mainnet): Lending-Protokoll UND Flash Loans mit 0 % Gebühr.
# Offizielle Adresse, on-chain geprüft am 2026-12-12 (owner(), idToMarketParams(), Codegröße).
MORPHO_BLUE = cs("0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb")

LENDING_PROTOCOLS = ("aave_v3", "morpho_blue")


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
    # Symbol: Token(Symbol, Adresse, Dezimalstellen, ist_stable, Testmenge für Preisabfragen)
    # Alle Adressen, Symbole und Dezimalstellen on-chain geprüft.
    "WETH": Token("WETH", cs("0x4200000000000000000000000000000000000006"), 18, False, 0.01),
    "USDC": Token("USDC", cs("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"), 6, True, 10),
    "USDbC": Token("USDbC", cs("0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA"), 6, True, 10),
    "DAI": Token("DAI", cs("0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb"), 18, True, 10),
    "cbETH": Token("cbETH", cs("0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22"), 18, False, 0.01),
    "axlUSDC": Token("axlUSDC", cs("0xEB466342C4d449BC9f53A865D5Cb90586f405215"), 6, True, 10),
    "AERO": Token("AERO", cs("0x940181a94A35A4569E4529A3CDfB74e38FD98631"), 18, False, 10),
    "DEGEN": Token("DEGEN", cs("0x4ed4E862860beD51a9570b96d89aF5E1B0Efefed"), 18, False, 5_000),
    "BRETT": Token("BRETT", cs("0x532f27101965dd16442E59d40670FaF5eBB142E4"), 18, False, 200),
    "TOSHI": Token("TOSHI", cs("0xAC1Bd2486aAf3B5C0fc3Fd868558b082a531B2B4"), 18, False, 50_000),
    # v3: Collateral-/Schuld-Tokens der Lending-Protokolle (Aave getReservesList(), geprüft 2026-12-12).
    # Sie stehen in keinem Paar aus PAIRS → der Arbitrage-Scanner ist davon unberührt.
    "wstETH": Token("wstETH", cs("0xc1CBa3fCea344f92D9239c08C0568f6F2F0ee452"), 18, False, 0.01),
    "weETH": Token("weETH", cs("0x04C0599Ae5A44757c0af6F9eC3b93da8976c150A"), 18, False, 0.01),
    "cbBTC": Token("cbBTC", cs("0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"), 8, False, 0.0005),
    "ezETH": Token("ezETH", cs("0x2416092f143378750bb29b79eD961ab195CcEea5"), 18, False, 0.01),
    "wrsETH": Token("wrsETH", cs("0xEDfa23602D0EC14714057867A78d01e94176BEA0"), 18, False, 0.01),
    "LBTC": Token("LBTC", cs("0xecAc9C5F704e954931349Da37F60E39f515c11c1"), 8, False, 0.0005),
    "tBTC": Token("tBTC", cs("0x236aa50979D5f3De3Bd1Eeb40E81137F22ab794b"), 18, False, 0.0005),
    "EURC": Token("EURC", cs("0x60a3E35Cc302bFA44Cb288Bc5a4F316Fdb1adb42"), 6, False, 10),
    "GHO": Token("GHO", cs("0x6Bb7a212910682DCFdbd5BCBb3e28FB4E8da10Ee"), 18, True, 10),
    "AAVE": Token("AAVE", cs("0x63706e401c06ac8513145b7687A14804d17f814b"), 18, False, 0.1),
    "rETH": Token("rETH", cs("0xB6fe221Fe9EeF5aBa221c348bA20A1Bf5e73624c"), 18, False, 0.01),
    # Collaterals der größten Morpho-Markets (Adressen aus idToMarketParams(), Symbol/Dezimalen geprüft)
    "cbXRP": Token("cbXRP", cs("0xcb585250f852C6c6bf90434AB21A00f02833a4af"), 6, False, 10),
    "SOL": Token("SOL", cs("0x311935Cd80B76769bF2ecC9D8Ab7635b2139cf82"), 9, False, 0.1),
    "JitoSOL": Token("JitoSOL", cs("0x97bE14Dd8f994A5364573BC035D85309E7CB34de"), 9, False, 0.1),
    "cbZEC": Token("cbZEC", cs("0xB2000000000000000000008501b13360000cb2EC"), 8, False, 0.05),
    "cbDOGE": Token("cbDOGE", cs("0xcbD06E5A2B0C65597161de254AA074E489dEb510"), 8, False, 100),
    "cbADA": Token("cbADA", cs("0xcbADA732173e39521CDBE8bf59a6Dc85A9fc7b8c"), 6, False, 20),
    "cbHYPE": Token("cbHYPE", cs("0xB200000000000000000000451d033a5000cb479e"), 18, False, 0.5),
    "cbLTC": Token("cbLTC", cs("0xcb17C9Db87B595717C857a08468793f5bAb6445F"), 8, False, 0.1),
    "VVV": Token("VVV", cs("0xacfE6019Ed1A7Dc6f7B508C02d1b04ec88cC21bf"), 18, False, 5),
    "PAXG": Token("PAXG", cs("0xe904AEA5E1b110c9174728fA2efFc8aeD19E98Ef"), 18, False, 0.005),
}

# Welche Tokens Aave auf Base per Flash Loan verleiht (on-chain: pool.getReservesList()).
# DAI ist NICHT dabei → bei DAI-Paaren muss token_a das andere Token sein.
AAVE_FLASH_LOANABLE = {"WETH", "USDC", "USDbC", "cbETH"}

# USD-Preis nicht-stabiler Tokens: gegen welches Token (dessen USD-Preis bekannt ist)
# gemessen wird. Der Preis ist der Median über alle liquiden Pools aller DEXes.
USD_PRICE_REF: Dict[str, str] = {
    "WETH": "USDC",
    "cbETH": "WETH",
    "AERO": "USDC",
    "DEGEN": "WETH",
    "BRETT": "WETH",
    "TOSHI": "WETH",
    "wstETH": "WETH",
    "weETH": "WETH",
    "ezETH": "WETH",
    "wrsETH": "WETH",
    "rETH": "WETH",
    "cbBTC": "USDC",
    "LBTC": "cbBTC",
    "tBTC": "cbBTC",
    "EURC": "USDC",
    "AAVE": "WETH",
    "cbXRP": "USDC",
    "SOL": "USDC",
    "JitoSOL": "SOL",
    "cbZEC": "USDC",
    "cbDOGE": "USDC",
    "cbADA": "USDC",
    "cbHYPE": "USDC",
    "cbLTC": "USDC",
    "VVV": "WETH",
    "PAXG": "USDC",
}


# ───────────────────────────── Paare ─────────────────────────────

@dataclass(frozen=True)
class PairConfig:
    """token_a = das Token, das per Flash Loan geliehen wird (muss Aave-verleihbar sein).

    Welche Pools es gibt, finden die DEX-Adapter selbst heraus.
    """

    token_a: str
    token_b: str

    @property
    def name(self) -> str:
        return f"{self.token_a}/{self.token_b}"


PAIRS: List[PairConfig] = [
    PairConfig("WETH", "USDC"),
    PairConfig("WETH", "USDbC"),
    PairConfig("WETH", "cbETH"),
    PairConfig("WETH", "DAI"),
    PairConfig("WETH", "AERO"),
    PairConfig("WETH", "DEGEN"),
    PairConfig("WETH", "BRETT"),
    PairConfig("WETH", "TOSHI"),
    PairConfig("USDC", "USDbC"),
    PairConfig("USDC", "DAI"),
    PairConfig("USDC", "axlUSDC"),
    PairConfig("USDC", "AERO"),
    PairConfig("USDC", "cbETH"),
    PairConfig("USDbC", "axlUSDC"),
    # für Dreiecke aus der Spec: WETH/USDC/DEGEN und WETH/USDbC/axlUSDC
    PairConfig("USDC", "DEGEN"),
    PairConfig("WETH", "axlUSDC"),
]

ALL_DEXES = ("uniswap_v3", "aerodrome", "pancakeswap", "sushiswap", "baseswap", "curve", "maverick")


# ───────────────────────────── Bot-Parameter ─────────────────────────────

@dataclass
class BotSettings:
    network: str = field(default_factory=lambda: os.getenv("NETWORK", "mainnet").strip())
    # Mindest-Nettogewinn in USD, ab dem ein Trade als "profitabel" gilt
    min_profit_usd: float = field(default_factory=lambda: _env_float("MIN_PROFIT_USD", 0.5))
    # ... oder MIN_PROFIT_PCT % des Volumens, je nachdem was größer ist
    min_profit_pct: float = field(default_factory=lambda: _env_float("MIN_PROFIT_PCT", 0.1))
    # Ab welchem Round-Trip-Spread (in %, NACH Swap-Gebühren, bei Testgröße) genauer gerechnet wird
    min_spread_pct: float = field(default_factory=lambda: _env_float("MIN_SPREAD_PCT", 0.0))
    # Trade-Größe (dynamisch, siehe trade_sizer.py): Grenzen
    min_trade_usd: float = field(default_factory=lambda: _env_float("MIN_TRADE_USD", 100))
    max_trade_usd: float = field(default_factory=lambda: _env_float("MAX_TRADE_USD", 20_000))
    max_pool_impact_pct: float = field(default_factory=lambda: _env_float("MAX_POOL_IMPACT_PCT", 2.0))
    # Dreiecks-Arbitrage
    enable_triangular: bool = field(default_factory=lambda: os.getenv("ENABLE_TRIANGULAR", "true").strip().lower()
                                    in ("1", "true", "yes", "ja"))
    max_hops: int = field(default_factory=lambda: _env_int("MAX_HOPS", 3))
    # Max. Gas-Einheiten pro Trade. Fork-Tests: direkt ~530k, Dreieck mit Curve 4pool ~2,15 Mio.
    # (Gas-Schätzung pro DEX: siehe HOP_GAS in route_encoder.py)
    max_gas_per_trade: int = field(default_factory=lambda: _env_int("MAX_GAS_PER_TRADE", 3_000_000))
    # Flash-Loan-Quelle: auto (Balancer 0 %, wenn der Vault genug hat, sonst Aave), aave, balancer
    flash_source: str = field(default_factory=lambda: os.getenv("FLASH_SOURCE", "auto").strip().lower())
    # Max. Gas-Ausgaben pro Tag in ETH – darüber werden keine Trades mehr ausgelöst
    daily_gas_limit_eth: float = field(default_factory=lambda: _env_float("DAILY_GAS_LIMIT", 0.005))
    # Sekunden zwischen zwei Scans im Polling-Modus (= Fallback, wenn WebSocket getrennt)
    polling_interval: float = field(default_factory=lambda: _env_float("POLLING_INTERVAL", 10))
    # WebSocket: neue Blöcke lösen Scans aus
    use_websocket: bool = field(default_factory=lambda: os.getenv("USE_WEBSOCKET", "true").strip().lower()
                                in ("1", "true", "yes", "ja"))
    ws_url: str = field(default_factory=_ws_url, repr=False)  # repr=False: kann einen API-Key enthalten
    watch_pending: bool = field(default_factory=lambda: os.getenv("WATCH_PENDING", "true").strip().lower()
                                in ("1", "true", "yes", "ja"))
    # Mindestabstand zwischen zwei Scans (schont den RPC; Base hat ~5 Blöcke/s)
    min_scan_interval: float = field(default_factory=lambda: _env_float("MIN_SCAN_INTERVAL", 2))
    # Adresse des deployten FlashLoanArbitrage-Contracts (optional, für eth_estimateGas)
    arb_contract: Optional[str] = field(default_factory=lambda: os.getenv("ARB_CONTRACT_ADDRESS", "").strip() or None)
    # Welche DEXes abgefragt werden (Namen siehe ALL_DEXES)
    active_dexes: Tuple[str, ...] = field(default_factory=lambda: tuple(
        d.strip() for d in os.getenv("ACTIVE_DEXES", ",".join(ALL_DEXES)).split(",") if d.strip()))
    # Pools mit weniger Liquidität werden ignoriert (tote Pools liefern absurde Preise)
    min_pool_liquidity_usd: float = field(default_factory=lambda: _env_float("MIN_POOL_LIQUIDITY_USD", 5_000))
    # Max. parallele RPC-Requests (öffentliche RPCs: klein halten, sonst 429 Too Many Requests)
    rpc_workers: int = field(default_factory=lambda: _env_int("RPC_WORKERS", 2))
    # Größe der Test-Quote für Preise in USD (klein = kaum Preiseinfluss)
    probe_size_usd: float = field(default_factory=lambda: _env_float("PROBE_SIZE_USD", 25))
    # Wie viele der besten Routen pro Scan genau (mit Quotes bei voller Größe) gerechnet werden
    max_opps_per_scan: int = field(default_factory=lambda: _env_int("MAX_OPPS_PER_SCAN", 10))
    # ── v3: Liquidationen (Aave V3, Morpho Blue) ──
    enable_liquidation: bool = field(default_factory=lambda: _env_bool("ENABLE_LIQUIDATION", True))
    liquidation_protocols: Tuple[str, ...] = field(default_factory=lambda: tuple(
        p.strip() for p in os.getenv("LIQUIDATION_PROTOCOLS", ",".join(LENDING_PROTOCOLS)).split(",") if p.strip()))
    min_liquidation_profit_usd: float = field(default_factory=lambda: _env_float("MIN_LIQUIDATION_PROFIT_USD", 0.5))
    max_liquidation_gas: int = field(default_factory=lambda: _env_int("MAX_LIQUIDATION_GAS", 5_000_000))
    # Alle X Blöcke: neue Borrower suchen + ein Stück der übrigen Borrower prüfen (50 Blöcke = 10 s)
    borrower_scan_interval: int = field(default_factory=lambda: _env_int("BORROWER_SCAN_INTERVAL", 50))
    # Alle X Blöcke: Watch-List prüfen (Base: 0,2 s pro Block)
    health_check_interval: int = field(default_factory=lambda: _env_int("HEALTH_CHECK_INTERVAL", 2))
    health_watch_threshold: float = field(default_factory=lambda: _env_float("HEALTH_WATCH_THRESHOLD", 1.5))
    # Borrower mit weniger Schulden lohnen sich nie → nur selten prüfen
    min_borrower_debt_usd: float = field(default_factory=lambda: _env_float("MIN_BORROWER_DEBT_USD", 25))
    # Wie viele Borrower außerhalb der Watch-List pro BORROWER_SCAN_INTERVAL geprüft werden (rollierend)
    health_scan_batch: int = field(default_factory=lambda: _env_int("HEALTH_SCAN_BATCH", 400))
    # Wie viele Blöcke rückwärts nach Borrowern gesucht wird (0 = bis zum Deployment; braucht Archiv-RPC)
    borrower_lookback_blocks: int = field(default_factory=lambda: _env_int("BORROWER_LOOKBACK_BLOCKS", 13_000_000))
    # True = nur simulieren. Auf False wird erst gesendet, wenn zusätzlich LIQUIDATION_CONTRACT_ADDRESS
    # und PRIVATE_KEY (= Owner) gesetzt sind.
    liquidation_dry_run: bool = field(default_factory=lambda: _env_bool("LIQUIDATION_DRY_RUN", True))
    liquidation_contract: Optional[str] = field(default_factory=lambda: _env_addr("LIQUIDATION_CONTRACT_ADDRESS"))
    # Aave-Adressen kommen normalerweise on-chain vom AddressesProvider; hier nur zum Überschreiben
    aave_data_provider: Optional[str] = field(default_factory=lambda: _env_addr("AAVE_V3_DATA_PROVIDER"))
    aave_oracle: Optional[str] = field(default_factory=lambda: _env_addr("AAVE_V3_ORACLE"))
    morpho_address: str = field(default_factory=lambda: _env_addr("MORPHO_BLUE_ADDRESS", MORPHO_BLUE))
    pool_cache_path: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "pools.json")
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
