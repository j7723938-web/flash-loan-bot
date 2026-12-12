"""Minimale ABIs – nur die Funktionen, die der Bot wirklich aufruft.

Ein ABI sagt web3.py, wie Funktionsaufrufe kodiert und Rückgaben dekodiert werden.
"""


def _fn(name, inputs, outputs, mutability="view"):
    return {
        "type": "function",
        "name": name,
        "stateMutability": mutability,
        "inputs": [{"name": n, "type": t} for n, t in inputs],
        "outputs": [{"name": n, "type": t} for n, t in outputs],
    }


UNISWAP_V3_FACTORY = [
    _fn("getPool", [("tokenA", "address"), ("tokenB", "address"), ("fee", "uint24")], [("pool", "address")]),
]

UNISWAP_V3_POOL = [
    _fn(
        "slot0",
        [],
        [
            ("sqrtPriceX96", "uint160"),
            ("tick", "int24"),
            ("observationIndex", "uint16"),
            ("observationCardinality", "uint16"),
            ("observationCardinalityNext", "uint16"),
            ("feeProtocol", "uint8"),
            ("unlocked", "bool"),
        ],
    ),
    _fn("token0", [], [("", "address")]),
    _fn("liquidity", [], [("", "uint128")]),
]

UNISWAP_V3_QUOTER_V2 = [
    {
        "type": "function",
        "name": "quoteExactInputSingle",
        "stateMutability": "nonpayable",  # wird nur per eth_call (Simulation) aufgerufen
        "inputs": [
            {
                "name": "params",
                "type": "tuple",
                "components": [
                    {"name": "tokenIn", "type": "address"},
                    {"name": "tokenOut", "type": "address"},
                    {"name": "amountIn", "type": "uint256"},
                    {"name": "fee", "type": "uint24"},
                    {"name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
            }
        ],
        "outputs": [
            {"name": "amountOut", "type": "uint256"},
            {"name": "sqrtPriceX96After", "type": "uint160"},
            {"name": "initializedTicksCrossed", "type": "uint32"},
            {"name": "gasEstimate", "type": "uint256"},
        ],
    }
]

AERODROME_FACTORY = [
    _fn("getPool", [("tokenA", "address"), ("tokenB", "address"), ("stable", "bool")], [("pool", "address")]),
    _fn("getFee", [("pool", "address"), ("stable", "bool")], [("", "uint256")]),  # in Basispunkten
]

AERODROME_POOL = [
    _fn("getAmountOut", [("amountIn", "uint256"), ("tokenIn", "address")], [("", "uint256")]),
    _fn("getReserves", [], [("reserve0", "uint256"), ("reserve1", "uint256"), ("blockTimestampLast", "uint256")]),
]

AAVE_POOL = [
    _fn("FLASHLOAN_PREMIUM_TOTAL", [], [("", "uint128")]),  # in Basispunkten
]

GAS_PRICE_ORACLE = [
    _fn("getL1Fee", [("data", "bytes")], [("", "uint256")]),
]

_HOP = {"name": "hops", "type": "tuple[]", "components": [
    {"name": "dex", "type": "uint8"},
    {"name": "target", "type": "address"},
    {"name": "tokenIn", "type": "address"},
    {"name": "tokenOut", "type": "address"},
    {"name": "fee", "type": "uint24"},
    {"name": "tickSpacing", "type": "int24"},
    {"name": "stable", "type": "bool"},
    {"name": "factory", "type": "address"},
    {"name": "i", "type": "int128"},
    {"name": "j", "type": "int128"},
    {"name": "minAmountOut", "type": "uint256"},
]}

# FlashLoanArbitrage v2 (Multi-Hop, Aave oder Balancer)
FLASH_LOAN_ARBITRAGE = [
    {
        "type": "function",
        "name": "executeArbitrage",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "source", "type": "uint8"},  # 0 = Aave, 1 = Balancer
            {"name": "asset", "type": "address"},
            {"name": "amount", "type": "uint256"},
            {"name": "p", "type": "tuple", "components": [
                _HOP,
                {"name": "minProfit", "type": "uint256"},
                {"name": "deadline", "type": "uint256"},
            ]},
        ],
        "outputs": [],
    },
    _fn("owner", [], [("", "address")]),
    _fn("allowedTarget", [("target", "address")], [("", "bool")]),
]

# Balancer V2 Vault: Flash-Loan-Gebühr steht im ProtocolFeesCollector
BALANCER_VAULT = [
    _fn("getProtocolFeesCollector", [], [("", "address")]),
]
BALANCER_FEES_COLLECTOR = [
    _fn("getFlashLoanFeePercentage", [], [("", "uint256")]),  # 1e18 = 100 %
]


# ───────────── Erweiterung v2: weitere DEXes ─────────────

ERC20 = [
    _fn("balanceOf", [("account", "address")], [("", "uint256")]),
    _fn("decimals", [], [("", "uint8")]),
    _fn("symbol", [], [("", "string")]),
]

# Aerodrome Slipstream (Concentrated Liquidity): Pools nach tickSpacing
SLIPSTREAM_FACTORY = [
    _fn("getPool", [("tokenA", "address"), ("tokenB", "address"), ("tickSpacing", "int24")], [("", "address")]),
]

SLIPSTREAM_QUOTER = [{
    "type": "function", "name": "quoteExactInputSingle", "stateMutability": "nonpayable",
    "inputs": [{"name": "params", "type": "tuple", "components": [
        {"name": "tokenIn", "type": "address"},
        {"name": "tokenOut", "type": "address"},
        {"name": "amountIn", "type": "uint256"},
        {"name": "tickSpacing", "type": "int24"},
        {"name": "sqrtPriceLimitX96", "type": "uint160"},
    ]}],
    "outputs": [
        {"name": "amountOut", "type": "uint256"},
        {"name": "sqrtPriceX96After", "type": "uint160"},
        {"name": "initializedTicksCrossed", "type": "uint32"},
        {"name": "gasEstimate", "type": "uint256"},
    ],
}]

# Uniswap-V2-Forks (BaseSwap)
UNISWAP_V2_FACTORY = [
    _fn("getPair", [("tokenA", "address"), ("tokenB", "address")], [("pair", "address")]),
]
UNISWAP_V2_ROUTER = [
    _fn("getAmountsOut", [("amountIn", "uint256"), ("path", "address[]")], [("amounts", "uint256[]")]),
]

# Curve: Stableswap nutzt int128-Indizes, Cryptoswap/NG uint256
CURVE_POOL_INT128 = [
    _fn("get_dy", [("i", "int128"), ("j", "int128"), ("dx", "uint256")], [("", "uint256")]),
    _fn("fee", [], [("", "uint256")]),
]
CURVE_POOL_UINT256 = [
    _fn("get_dy", [("i", "uint256"), ("j", "uint256"), ("dx", "uint256")], [("", "uint256")]),
    _fn("fee", [], [("", "uint256")]),
]

# Maverick V2
MAVERICK_FACTORY = [
    _fn("lookup", [("tokenA", "address"), ("tokenB", "address"), ("startIndex", "uint256"),
                   ("endIndex", "uint256")], [("pools", "address[]")]),
]
MAVERICK_POOL = [
    _fn("tokenA", [], [("", "address")]),
    _fn("tokenB", [], [("", "address")]),
]
MAVERICK_QUOTER = [
    _fn("calculateSwap",
        [("pool", "address"), ("amount", "uint128"), ("tokenAIn", "bool"), ("exactOutput", "bool"),
         ("tickLimit", "int32")],
        [("amountIn", "uint256"), ("amountOut", "uint256"), ("gasEstimate", "uint256")],
        mutability="nonpayable"),
]


# ───────────── Erweiterung v3: Lending (Aave V3, Morpho Blue) ─────────────

AAVE_ADDRESSES_PROVIDER = [
    _fn("getPool", [], [("", "address")]),
    _fn("getPoolDataProvider", [], [("", "address")]),
    _fn("getPriceOracle", [], [("", "address")]),
]

AAVE_POOL_LENDING = [
    _fn("getUserAccountData", [("user", "address")],
        [("totalCollateralBase", "uint256"), ("totalDebtBase", "uint256"), ("availableBorrowsBase", "uint256"),
         ("currentLiquidationThreshold", "uint256"), ("ltv", "uint256"), ("healthFactor", "uint256")]),
    _fn("getReservesList", [], [("", "address[]")]),
    _fn("getUserEMode", [("user", "address")], [("", "uint256")]),
    _fn("getEModeCategoryCollateralConfig", [("id", "uint8")],
        [("ltv", "uint16"), ("liquidationThreshold", "uint16"), ("liquidationBonus", "uint16")]),
    _fn("getEModeCategoryCollateralBitmap", [("id", "uint8")], [("", "uint128")]),
]

AAVE_DATA_PROVIDER = [
    _fn("getReserveConfigurationData", [("asset", "address")],
        [("decimals", "uint256"), ("ltv", "uint256"), ("liquidationThreshold", "uint256"),
         ("liquidationBonus", "uint256"), ("reserveFactor", "uint256"), ("usageAsCollateralEnabled", "bool"),
         ("borrowingEnabled", "bool"), ("stableBorrowRateEnabled", "bool"), ("isActive", "bool"),
         ("isFrozen", "bool")]),
    _fn("getLiquidationProtocolFee", [("asset", "address")], [("", "uint256")]),
    _fn("getUserReserveData", [("asset", "address"), ("user", "address")],
        [("currentATokenBalance", "uint256"), ("currentStableDebt", "uint256"), ("currentVariableDebt", "uint256"),
         ("principalStableDebt", "uint256"), ("scaledVariableDebt", "uint256"), ("stableBorrowRate", "uint256"),
         ("liquidityRate", "uint256"), ("stableRateLastUpdated", "uint40"), ("usageAsCollateralEnabled", "bool")]),
]

AAVE_ORACLE = [
    _fn("getAssetPrice", [("asset", "address")], [("", "uint256")]),  # 8 Dezimalstellen, USD
]

MARKET_PARAMS_TYPES = ["address", "address", "address", "address", "uint256"]  # loan, collateral, oracle, irm, lltv
_MARKET_PARAMS = [
    {"name": "loanToken", "type": "address"},
    {"name": "collateralToken", "type": "address"},
    {"name": "oracle", "type": "address"},
    {"name": "irm", "type": "address"},
    {"name": "lltv", "type": "uint256"},
]
MORPHO_MARKET_TYPES = ["uint128"] * 6
MORPHO_BLUE = [
    _fn("idToMarketParams", [("id", "bytes32")], [(c["name"], c["type"]) for c in _MARKET_PARAMS]),
    _fn("market", [("id", "bytes32")],
        [("totalSupplyAssets", "uint128"), ("totalSupplyShares", "uint128"), ("totalBorrowAssets", "uint128"),
         ("totalBorrowShares", "uint128"), ("lastUpdate", "uint128"), ("fee", "uint128")]),
    _fn("position", [("id", "bytes32"), ("user", "address")],
        [("supplyShares", "uint256"), ("borrowShares", "uint128"), ("collateral", "uint128")]),
]
MORPHO_ORACLE = [_fn("price", [], [("", "uint256")])]
MORPHO_IRM = [{
    "type": "function", "name": "borrowRateView", "stateMutability": "view",
    "inputs": [
        {"name": "marketParams", "type": "tuple", "components": _MARKET_PARAMS},
        {"name": "market", "type": "tuple", "components": [
            {"name": n, "type": "uint128"} for n in
            ("totalSupplyAssets", "totalSupplyShares", "totalBorrowAssets", "totalBorrowShares",
             "lastUpdate", "fee")]},
    ],
    "outputs": [{"name": "", "type": "uint256"}],  # Zins pro Sekunde, 1e18-skaliert
}]

# LiquidationExecutor: liquidationData = abi.encode(LiquidationParams)
HOP_TUPLE = "(uint8,address,address,address,uint24,int24,bool,address,int128,int128,uint256)"
LIQUIDATION_PARAMS_TYPE = ("(address,address,(address,address,address,address,uint256),uint256,uint256,"
                           + HOP_TUPLE + "[],uint256,uint256)")
LIQUIDATION_EXECUTOR = [
    {
        "type": "function", "name": "executeLiquidation", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "liquidationType", "type": "uint8"},  # 0 = Aave V3, 1 = Morpho Blue
            {"name": "flashLoanToken", "type": "address"},
            {"name": "flashLoanAmount", "type": "uint256"},
            {"name": "flashSource", "type": "uint8"},  # 0 = Aave, 1 = Balancer, 2 = Morpho
            {"name": "liquidationData", "type": "bytes"},
        ],
        "outputs": [{"name": "profit", "type": "uint256"}, {"name": "debtRepaid", "type": "uint256"},
                    {"name": "collateralReceived", "type": "uint256"}],
    },
    _fn("owner", [], [("", "address")]),
    _fn("allowedTarget", [("target", "address")], [("", "bool")]),
    {
        "type": "event", "name": "LiquidationExecuted", "anonymous": False,
        "inputs": [
            {"name": "liquidationType", "type": "uint8", "indexed": True},
            {"name": "borrower", "type": "address", "indexed": True},
            {"name": "collateralToken", "type": "address", "indexed": True},
            {"name": "debtToken", "type": "address", "indexed": False},
            {"name": "source", "type": "uint8", "indexed": False},
            {"name": "debtRepaid", "type": "uint256", "indexed": False},
            {"name": "collateralReceived", "type": "uint256", "indexed": False},
            {"name": "profit", "type": "uint256", "indexed": False},
        ],
    },
]
