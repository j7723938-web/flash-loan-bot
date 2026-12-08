"""RPC-Verbindung mit automatischem Failover.

Öffentliche RPCs drosseln bei vielen Anfragen (HTTP 429 "Too Many Requests") – teils für
längere Zeit. Dieser Provider hält eine Liste von Endpunkten: Fällt der aktuelle aus oder
drosselt, wechselt er zum nächsten. Nach einer Abkühlphase wird der bevorzugte (erste)
Endpunkt wieder probiert.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, List

from web3 import HTTPProvider

log = logging.getLogger(__name__)


def host_of(url: str) -> str:
    """Nur der Hostname – URLs können API-Keys enthalten (z. B. Alchemy) und gehören nicht ins Log."""
    return url.split("/")[2] if "//" in url else "?"


class FailoverHTTPProvider(HTTPProvider):
    COOLDOWN = 300.0  # Sekunden, bevor der bevorzugte Endpunkt erneut versucht wird

    def __init__(self, urls: List[str], timeout: float = 20):
        if not urls:
            raise ValueError("Mindestens eine RPC-URL nötig")
        super().__init__(urls[0], request_kwargs={"timeout": timeout})
        self._providers = [HTTPProvider(u, request_kwargs={"timeout": timeout}) for u in urls]
        self._urls = urls
        self._current = 0
        self._switched_at = 0.0
        self._lock = threading.Lock()  # mehrere Threads teilen sich den Provider

    @property
    def current_host(self) -> str:
        return host_of(self._urls[self._current])

    def _failed(self, idx: int, exc: Exception) -> None:
        """Endpunkt idx ist gestört → auf den nächsten umschalten (nur, falls noch aktuell)."""
        with self._lock:
            if self._current != idx:
                return  # ein anderer Thread hat schon umgeschaltet
            nxt = (idx + 1) % len(self._providers)
            if len(self._providers) > 1:
                log.warning("RPC %s gestört (%s) → wechsle zu %s",
                            host_of(self._urls[idx]), str(exc)[:80], host_of(self._urls[nxt]))
            self._current, self._switched_at = nxt, time.time()

    def make_request(self, method: Any, params: Any) -> Any:
        with self._lock:
            # Nach der Abkühlphase zurück zum bevorzugten Endpunkt
            if self._current != 0 and time.time() - self._switched_at > self.COOLDOWN:
                self._current = 0

        last_exc: Exception = RuntimeError("kein RPC verfügbar")
        for _ in range(len(self._providers)):
            idx = self._current
            provider = self._providers[idx]
            try:
                response = provider.make_request(method, params)
                err = response.get("error") if isinstance(response, dict) else None
                # Rate-Limit kommt manchmal als JSON-RPC-Fehler statt als HTTP 429
                if err and ("rate" in str(err).lower() or "limit" in str(err).lower()):
                    raise RuntimeError(f"Rate-Limit: {err}")
                return response
            except Exception as exc:
                last_exc = exc
                if "gas" in str(exc).lower():
                    raise  # Gas-Limit-Fehler: kein RPC-Problem, Aufrufer teilt den Request auf
                self._failed(idx, exc)
        raise last_exc
