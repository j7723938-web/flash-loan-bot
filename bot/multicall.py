"""Bündelt viele Lese-Aufrufe in EINEN RPC-Request (Multicall3).

Ohne Bündelung bräuchte ein Scan über 7 DEXes und ~14 Paare mehrere hundert einzelne
RPC-Aufrufe – langsam und schnell im Rate-Limit öffentlicher RPCs. Multicall3 ist ein
Standard-Contract (auf fast allen EVM-Chains an derselben Adresse), der eine Liste von
Aufrufen nacheinander ausführt und alle Ergebnisse zurückgibt. Mit allowFailure=True
bricht ein einzelner fehlschlagender Aufruf (z. B. ein leerer Pool) nicht alles ab.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence

from web3 import Web3
from web3.exceptions import ContractLogicError

log = logging.getLogger(__name__)

MULTICALL3 = Web3.to_checksum_address("0xcA11bde05977b3631167028862bE2a173976CA11")  # on-chain geprüft

_AGGREGATE3_ABI = [{
    "type": "function", "name": "aggregate3", "stateMutability": "payable",
    "inputs": [{"name": "calls", "type": "tuple[]", "components": [
        {"name": "target", "type": "address"},
        {"name": "allowFailure", "type": "bool"},
        {"name": "callData", "type": "bytes"},
    ]}],
    "outputs": [{"name": "returnData", "type": "tuple[]", "components": [
        {"name": "success", "type": "bool"},
        {"name": "returnData", "type": "bytes"},
    ]}],
}]


RETRIES = 4  # Versuche pro Request
BACKOFF = 1.0  # Sekunden; verdoppelt sich je Versuch (1, 2, 4 …)


class RpcError(Exception):
    """Der RPC war nicht erreichbar / hat abgelehnt (z. B. 429 Rate-Limit) – NICHT "kein Ergebnis"."""


class TooMuchGas(Exception):
    """Request überschreitet das Gas-Limit des RPC für eth_call → kleiner aufteilen."""


def _is_gas_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "out of gas" in msg or "gas required exceeds" in msg or "gas limit" in msg


def _with_retry(fn: Callable[[], Any], what: str) -> Any:
    """Führt fn aus; bei Netzwerk-/Rate-Limit-Fehlern mit wachsender Wartezeit erneut."""
    for attempt in range(RETRIES):
        try:
            return fn()
        except ContractLogicError:
            raise  # echter Revert → kein Grund, es nochmal zu versuchen
        except Exception as exc:
            if _is_gas_limit_error(exc):
                raise TooMuchGas(str(exc)) from exc  # Wiederholen hilft nicht, nur Aufteilen
            if attempt == RETRIES - 1:
                raise RpcError(f"{what}: {exc}") from exc
            wait = BACKOFF * 2**attempt
            log.debug("%s fehlgeschlagen (%s) – neuer Versuch in %.0fs", what, exc, wait)
            time.sleep(wait)


@dataclass
class Call:
    """Ein vorbereiteter Lese-Aufruf: Ziel, kodierte Daten und wie die Antwort zu lesen ist."""

    target: str
    data: bytes
    decode: Callable[[bytes], Any]


def make_call(w3: Web3, contract: Any, fn_name: str, args: Sequence[Any], out_types: Sequence[str],
              pick: Optional[int] = 0) -> Call:
    """Baut einen Call aus einem web3-Contract.

    Args:
        out_types: ABI-Typen der Rückgabe, z. B. ["uint256", "uint160"].
        pick: Index des Rückgabewerts, der zurückgegeben wird (None = alle als Tupel).
    """
    # web3 v7: encode_abi, web3 v6: encodeABI
    if hasattr(contract, "encode_abi"):
        data = contract.encode_abi(fn_name, args=list(args))
    else:  # pragma: no cover - web3 v6
        data = contract.encodeABI(fn_name=fn_name, args=list(args))

    def _decode(raw: bytes) -> Any:
        values = w3.codec.decode(list(out_types), raw)
        return values if pick is None else values[pick]

    return Call(contract.address, Web3.to_bytes(hexstr=data), _decode)


def execute(w3: Web3, calls: List[Call], chunk_size: int = 80) -> List[Optional[Any]]:
    """Führt alle Calls aus.

    Returns:
        Ergebnis pro Call; None, wenn genau dieser Call revertet (z. B. Pool ohne Liquidität).
    Raises:
        RpcError: wenn der RPC selbst nach mehreren Versuchen nicht antwortet. Wichtig:
        Aufrufer dürfen das NICHT als "gibt es nicht" interpretieren (und nicht cachen).

    chunk_size begrenzt die Calls pro Request (Quoter-Aufrufe kosten je ~100k Gas,
    RPCs begrenzen eth_call meist auf 25–50 Mio. Gas).
    """
    if not calls:
        return []
    mc = w3.eth.contract(address=MULTICALL3, abi=_AGGREGATE3_ABI)
    results: List[Optional[Any]] = []
    for start in range(0, len(calls), chunk_size):
        results.extend(_run_chunk(mc, calls[start:start + chunk_size]))
    return results


def _run_chunk(mc: Any, chunk: List[Call]) -> List[Optional[Any]]:
    """Ein Multicall-Request; ist er zu "schwer" für das Gas-Limit des RPC, wird er halbiert."""
    payload = [(c.target, True, c.data) for c in chunk]
    try:
        raw = _with_retry(lambda: mc.functions.aggregate3(payload).call(), f"Multicall ({len(chunk)} Calls)")
    except TooMuchGas:
        if len(chunk) == 1:
            return [None]  # selbst ein einzelner Call ist zu teuer → als fehlgeschlagen werten
        mid = len(chunk) // 2
        return _run_chunk(mc, chunk[:mid]) + _run_chunk(mc, chunk[mid:])
    out: List[Optional[Any]] = []
    for call, (ok, data) in zip(chunk, raw):
        if not ok or not data:
            out.append(None)
            continue
        try:
            out.append(call.decode(data))
        except Exception:  # unerwartetes Rückgabeformat → wie Fehler behandeln
            out.append(None)
    return out


def execute_one(w3: Web3, call: Call) -> Optional[Any]:
    """Einzelner Aufruf ohne Multicall. None bei Revert; RpcError bei Netzwerkproblemen."""
    try:
        raw = _with_retry(lambda: w3.eth.call({"to": call.target, "data": call.data}), "eth_call")
    except ContractLogicError:
        return None
    try:
        return call.decode(bytes(raw))
    except Exception:
        return None
