"""Simuliert Liquidationen per eth_call und sendet sie – nur wenn ausdrücklich freigeschaltet.

Simulation OHNE Deployment: Ist LIQUIDATION_CONTRACT_ADDRESS leer, lässt sich der Bot vom RPC den
fertigen Bytecode des Contracts berechnen (eth_call einer Deploy-Transaktion, kostet nichts) und blendet
ihn bei jedem eth_call per State-Override an einer freien Adresse ein. So läuft die komplette Transaktion
(Flash Loan → Liquidation → Swaps → Rückzahlung) gegen den echten Chain-Zustand, ohne etwas zu deployen.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from eth_abi import encode
from eth_account import Account
from web3 import Web3
from web3.exceptions import ContractCustomError, ContractLogicError, TimeExhausted
from web3.logs import DISCARD

import abis
import route_encoder as enc
from config import BALANCER_VAULT, PROJECT_ROOT, BotSettings, private_key
from database import Database
from liquidation.models import Plan
from liquidation.price_feed import FLASH_NAMES

log = logging.getLogger(__name__)

TYPES = {"aave_v3": 0, "morpho_blue": 1}  # enum LiquidationType
EMPTY_MARKET = ("0x" + "00" * 20,) * 4 + (0,)
ARTIFACT = PROJECT_ROOT / "out" / "LiquidationExecutor.sol" / "LiquidationExecutor.json"
DEADLINE_SECONDS = 60

# Platzhalter für Simulationen ohne Deployment (frei gewählt, dort liegt kein Contract)
SIM_CONTRACT = Web3.to_checksum_address("0x" + Web3.keccak(text="flash-loan-bot.simulation.contract").hex()[-40:])
SIM_OWNER = Web3.to_checksum_address("0x" + Web3.keccak(text="flash-loan-bot.simulation.owner").hex()[-40:])


@dataclass
class SimResult:
    ok: bool
    profit_usd: float = 0.0  # netto nach Gas
    repaid: float = 0.0
    received: float = 0.0
    gas_units: int = 0
    gas_usd: float = 0.0
    error: str = ""


def swap_targets() -> List[str]:
    """Alle Swap-Ziele, die der Contract freigeschaltet haben muss (Router + bekannte Curve-Pools)."""
    from dex_adapters.curve import KNOWN_POOLS
    return [a for _, a in enc.contract_targets()] + [p.address for p in KNOWN_POOLS]


def _selector(signature: str) -> str:
    return Web3.to_hex(Web3.keccak(text=signature))[2:10]


def _error_names() -> Dict[str, str]:
    """Selector → Name der Custom Errors unseres Contracts (für lesbare Logs)."""
    try:
        abi = json.loads(ARTIFACT.read_text())["abi"]
    except (OSError, ValueError, KeyError):
        return {}
    return {_selector(f"{e['name']}({','.join(i['type'] for i in e['inputs'])})"): e["name"]
            for e in abi if e["type"] == "error"}


class LiquidationExecutor:
    def __init__(self, w3: Web3, settings: BotSettings, db: Database, calc):
        self.w3, self.settings, self.db, self.calc = w3, settings, db, calc
        self._errors = _error_names()
        self._errors.setdefault(_selector("InsufficientProfit(uint256,uint256)"), "InsufficientProfit")
        for sig in ("MustNotLeaveDust()", "HealthFactorNotBelowThreshold()", "CollateralCannotBeLiquidated()",
                    "SpecifiedCurrencyNotBorrowedByUser()", "LiquidationGraceSentinelCheckFailed()"):
            self._errors[_selector(sig)] = f"Aave: {sig[:-2]}"
        self._override: Optional[dict] = None
        self._account = None  # nur gesetzt, wenn wirklich gesendet werden darf
        self._allowed: Dict[str, bool] = {}
        self.last_row_id: Optional[int] = None  # letzte gesendete Liquidation (für health_factor_after)
        self._pending = False  # unbestätigte Transaktion offen → nichts Weiteres senden

        if settings.liquidation_contract:
            self.address = settings.liquidation_contract
            self.contract = w3.eth.contract(address=self.address, abi=abis.LIQUIDATION_EXECUTOR)
            self.sender = self.contract.functions.owner().call()
            self.mode = "deployter Contract"
        else:
            self.address, self.sender = SIM_CONTRACT, SIM_OWNER
            self.contract = w3.eth.contract(address=self.address, abi=abis.LIQUIDATION_EXECUTOR)
            self._override = self._build_override()
            self.mode = "virtueller Contract (State-Override, kein Deployment)"
        if not settings.liquidation_dry_run:
            self._enable_live()

    # ───────────── Einrichtung ─────────────

    def _build_override(self) -> dict:
        try:
            creation = json.loads(ARTIFACT.read_text())["bytecode"]["object"]
        except (OSError, ValueError, KeyError) as exc:
            raise RuntimeError("LiquidationExecutor ist nicht kompiliert – bitte einmal `forge build` ausführen") \
                from exc
        targets = swap_targets()
        args = encode(["address", "address", "address", "address", "address[]"],
                      [self.settings.net.aave_addresses_provider, BALANCER_VAULT, self.settings.morpho_address,
                       self.sender, targets])
        # Eine Deploy-Transaktion gibt den Laufzeit-Bytecode zurück (inkl. eingesetzter immutables)
        runtime = self.w3.eth.call({"from": self.sender, "data": creation + args.hex()})
        # Storage: Slot 0 = Owner, Slot 1 = mapping allowedTarget (per Foundry-Test abgesichert)
        state = {"0x" + "00" * 32: "0x" + self.sender[2:].lower().rjust(64, "0")}
        for t in targets:
            slot = Web3.to_hex(Web3.keccak(encode(["address", "uint256"], [t, 1])))
            state[slot] = "0x" + "1".rjust(64, "0")
        return {self.address: {"code": Web3.to_hex(runtime), "stateDiff": state}}

    def _enable_live(self) -> None:
        """Live-Modus nur, wenn alles zusammenpasst – sonst bleibt es beim Simulieren."""
        key = private_key()
        if not self.settings.liquidation_contract:
            problem = "LIQUIDATION_CONTRACT_ADDRESS fehlt"
        elif not key:
            problem = "PRIVATE_KEY fehlt"
        elif Account.from_key(key).address != self.sender:
            problem = "PRIVATE_KEY gehört nicht dem Owner des Contracts"
        else:
            self._account = Account.from_key(key)
            log.warning("⚠️  LIVE-MODUS: Liquidationen werden mit echten Transaktionen ausgeführt (Owner %s)",
                        self.sender)
            return
        log.error("LIQUIDATION_DRY_RUN=false, aber %s → es wird weiter nur simuliert", problem)

    @property
    def live(self) -> bool:
        return self._account is not None

    # ───────────── Kodierung ─────────────

    def _function(self, plan: Plan, min_profit_raw: int, deadline: int):
        c = plan.cand
        hops = [enc.encode_hop(h) for h in plan.hops]
        data = encode([abis.LIQUIDATION_PARAMS_TYPE], [(
            c.collateral.address, c.borrower, c.market_params or EMPTY_MARKET, c.seized_assets, c.repaid_shares,
            hops, min_profit_raw, deadline)])
        return self.contract.functions.executeLiquidation(
            TYPES[c.protocol], c.debt.address, c.flash_raw, plan.flash_source, data)

    def _targets_allowed(self, hops: Sequence) -> bool:
        """Nur beim deployten Contract: Ist jeder Router freigeschaltet?"""
        if self._override is not None:
            return True
        for h in hops:
            t = enc.encode_hop(h)[1]
            if t not in self._allowed:
                self._allowed[t] = self.contract.functions.allowedTarget(t).call()
            if not self._allowed[t]:
                return False
        return True

    def explain(self, exc: Exception) -> str:
        raw = exc.data if isinstance(exc, ContractLogicError) and exc.data else str(exc)
        m = re.search(r"0x([0-9a-fA-F]{8})", str(raw))
        name = self._errors.get(m.group(1).lower()) if m else None
        return name or f"{type(exc).__name__}: {str(exc)[:160]}"

    # ───────────── Simulation ─────────────

    def simulate(self, plan: Plan) -> SimResult:
        """Führt die komplette Transaktion per eth_call aus (minProfit = 0, um den echten Wert zu sehen)."""
        if not self._targets_allowed(plan.hops):
            return SimResult(False, error="Swap-Ziel im Contract nicht freigeschaltet (setAllowedTarget)")
        fn = self._function(plan, 0, int(time.time()) + DEADLINE_SECONDS)
        tx = {"from": self.sender}
        try:
            profit, repaid, received = fn.call(tx, state_override=self._override)
        except (ContractLogicError, ContractCustomError) as exc:
            return SimResult(False, error=self.explain(exc))
        try:
            gas = fn.estimate_gas(tx, state_override=self._override)
        except Exception as exc:
            log.debug("estimate_gas fehlgeschlagen (%s) → Modellwert", exc)
            gas = plan.gas_units
        gas_usd = self.calc.gas_cost(gas)[3]
        c = plan.cand
        return SimResult(True, profit / 10**c.debt.decimals * c.debt_price_usd - gas_usd,
                         repaid / 10**c.debt.decimals, received / 10**c.collateral.decimals, gas, gas_usd)

    # ───────────── Ablauf ─────────────

    def handle(self, plan: Plan) -> str:
        """Simulieren, loggen und im Live-Modus senden. → Status für die Statistik."""
        c = plan.cand
        sim = self.simulate(plan)
        row = dict(protocol=c.protocol, borrower=c.borrower, market_id=c.market_id,
                   collateral_token=c.collateral.symbol, debt_token=c.debt.symbol,
                   flash_source=FLASH_NAMES[plan.flash_source], health_factor_before=c.hf)
        head = f"{c.protocol} {c.borrower} HF {c.hf:.4f} {c.collateral.symbol}→{c.debt.symbol}"
        if not sim.ok:
            self.db.log_liquidation(status="sim_reverted", note=sim.error, profit_usd=plan.profit_usd,
                                    gas_cost_usd=plan.gas_usd, **row)
            log.info("Simulation revertet: %s | erwartet %+.2f$ | %s", head, plan.profit_usd, sim.error)
            return "sim_reverted"

        row.update(debt_repaid=sim.repaid, collateral_received=sim.received, profit_usd=sim.profit_usd,
                   gas_cost_usd=sim.gas_usd)
        profitable = sim.profit_usd >= self.settings.min_liquidation_profit_usd
        reason = self._blocked(sim) if profitable else "unter Mindestprofit"
        if not profitable or reason or not self.live:
            self.db.log_liquidation(status="simulated", note=reason or "Dry-Run", **row)
            log.info("%s %s | Profit %+.2f$ (Modell %+.2f$) | tilgt %.4f %s | Gas %dk | Flash %s | %s%s",
                     "💰 LIQUIDATION (simuliert):" if profitable else "Liquidation lohnt nicht:", head,
                     sim.profit_usd, plan.profit_usd, sim.repaid, c.debt.symbol, sim.gas_units / 1000,
                     FLASH_NAMES[plan.flash_source], plan.route, f" | {reason}" if reason else "")
            return "simulated_profitable" if profitable else "simulated"
        return self._send(plan, sim, row)

    def _blocked(self, sim: SimResult) -> str:
        if sim.gas_units > self.settings.max_liquidation_gas:
            return f"Gas {sim.gas_units} > MAX_LIQUIDATION_GAS"
        if self.db.gas_spent_today() >= self.settings.daily_gas_limit_eth:
            return "Tages-Gasbudget erschöpft (DAILY_GAS_LIMIT)"
        if self._pending:
            return "vorherige Transaktion noch unbestätigt"
        return ""

    def _send(self, plan: Plan, sim: SimResult, row: dict) -> str:
        c = plan.cand
        # On-chain abgesichert: mindestens Gas + Mindestprofit, sonst revert
        min_profit = int((self.settings.min_liquidation_profit_usd + sim.gas_usd) / c.debt_price_usd
                         * 10**c.debt.decimals)
        fn = self._function(plan, min_profit, int(time.time()) + DEADLINE_SECONDS)
        base_fee = self.w3.eth.get_block("latest")["baseFeePerGas"]
        tip = max(self.w3.eth.max_priority_fee, 10**6)
        tx = fn.build_transaction({
            "from": self.sender, "nonce": self.w3.eth.get_transaction_count(self.sender, "pending"),
            "chainId": self.settings.net.chain_id, "maxFeePerGas": 2 * base_fee + tip, "maxPriorityFeePerGas": tip,
            "gas": min(int(sim.gas_units * 1.3), self.settings.max_liquidation_gas)})
        signed = self._account.sign_transaction(tx)
        tx_hash = Web3.to_hex(signed.hash)
        # Erst protokollieren, dann senden: so ist jede Transaktion nachvollziehbar, auch bei einem Absturz
        row_id = self.db.log_liquidation(status="pending", tx_hash=tx_hash, **row)
        self._pending, self.last_row_id = True, row_id
        try:
            self.w3.eth.send_raw_transaction(signed.raw_transaction)
        except Exception as exc:
            # Könnte trotzdem angekommen sein (Timeout) → _pending bleibt gesetzt, bis zum Neustart nichts senden
            self.db.update_liquidation(row_id, note=f"Senden fehlgeschlagen: {type(exc).__name__}")
            log.error("Senden fehlgeschlagen (%s) – Status von %s unklar, sende bis zum Neustart nichts mehr",
                      type(exc).__name__, tx_hash)
            return "pending"
        log.info("Liquidation gesendet: %s", tx_hash)
        try:
            receipt = self.w3.eth.wait_for_transaction_receipt(signed.hash, timeout=60, poll_latency=0.3)
        except TimeExhausted:
            # _pending bleibt gesetzt: lieber anhalten als doppelt senden
            log.error("Keine Bestätigung für %s nach 60 s – sende nichts mehr bis zum Neustart", tx_hash)
            return "pending"
        self._pending = False
        return self._finish(plan, receipt, row_id, tx_hash)

    def _finish(self, plan: Plan, receipt, row_id: int, tx_hash: str) -> str:
        c = plan.cand
        l1_fee = receipt.get("l1Fee") or 0  # OP-Stack-Feld, je nach web3-Version als Hex-String
        l1_fee = int(l1_fee, 16) if isinstance(l1_fee, str) else int(l1_fee)
        gas_eth = (receipt["gasUsed"] * receipt["effectiveGasPrice"] + l1_fee) / 1e18
        gas_usd = gas_eth * self.calc.registry.usd_price("WETH")
        ok = receipt["status"] == 1
        gross = 0.0
        values = dict(status="success" if ok else "reverted", gas_cost_usd=gas_usd)
        if ok:
            ev = self.contract.events.LiquidationExecuted().process_receipt(receipt, errors=DISCARD)[0]["args"]
            gross = ev["profit"] / 10**c.debt.decimals * c.debt_price_usd
            values.update(debt_repaid=ev["debtRepaid"] / 10**c.debt.decimals,
                          collateral_received=ev["collateralReceived"] / 10**c.collateral.decimals)
        values["profit_usd"] = gross - gas_usd
        self.db.update_liquidation(row_id, **values)
        self.db.log_trade(f"LIQ {c.collateral.symbol}/{c.debt.symbol}", tx_hash, receipt["gasUsed"], gas_eth,
                          gross, gross - gas_usd, ok)  # zählt auch ins Tages-Gasbudget
        log.info("Liquidation %s: %s | netto %+.2f$", "erfolgreich" if ok else "REVERTET", tx_hash, gross - gas_usd)
        return values["status"]
