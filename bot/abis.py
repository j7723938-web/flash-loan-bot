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
