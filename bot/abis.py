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

FLASH_LOAN_ARBITRAGE = [
    {
        "type": "function",
        "name": "requestFlashLoan",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "asset", "type": "address"},
            {"name": "amount", "type": "uint256"},
            {
                "name": "p",
                "type": "tuple",
                "components": [
                    {"name": "tokenOut", "type": "address"},
                    {"name": "uniswapFee", "type": "uint24"},
                    {"name": "aerodromeStable", "type": "bool"},
                    {"name": "uniswapFirst", "type": "bool"},
                    {"name": "minOutFirstSwap", "type": "uint256"},
                    {"name": "minProfit", "type": "uint256"},
                    {"name": "deadline", "type": "uint256"},
                ],
            },
        ],
        "outputs": [],
    },
    _fn("owner", [], [("", "address")]),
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
