"""A signing proxy: the check an agent cannot skip.

The MCP tools are advice, and an agent that was talked into signing something can also be
talked out of asking. The guard sits between the agent and the wallet's JSON-RPC endpoint
(a local signer such as Anvil, Clef or Frame). Every request to sign goes through the same
pre-sign check, and only what passes is forwarded, exactly as it was checked.

    agent ──eth_sendTransaction──▶ guard ──check──▶ wallet
                                     └─ block / warn ─▶ JSON-RPC error with the reasons

It fails closed: methods are forwarded from an allowlist, a payload it cannot fully read is
refused, and so is a check that crashes. It listens on localhost, refuses requests from web
pages (an Origin header) and never holds a key.

`warn` is refused by default, because an unattended agent has nobody to ask. The operator,
not the agent, may name addresses the wallet is allowed to pay (--allow-recipient).
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from app.presign.intents import (
    ADDRESS,
    HEX,
    Decoded,
    TxInput,
    decode_message,
    decode_transaction_intent,
    decode_typed_data,
)
from app.presign.service import PresignReport
from app.presign.simulation import TX_GAS

log = logging.getLogger("traceintel.guard")
MAX_BODY = 256_000
MAX_BATCH = 20
# EIP-1474: transaction rejected. EIP-1193's 4001 means a person said no, which is not so.
REJECTED = -32003
INVALID_REQUEST = -32600
NOT_ALLOWED = -32601
INVALID_PARAMS = -32602
WALLET_UNAVAILABLE = -32000

# Methods that read. Anything not here and not checked below is refused, so a wallet method
# this file has never heard of cannot be used to go around it.
READ_METHODS = frozenset(
    """eth_accounts eth_blockNumber eth_call eth_chainId eth_createAccessList eth_estimateGas
    eth_feeHistory eth_gasPrice eth_getBalance eth_getBlockByHash eth_getBlockByNumber
    eth_getBlockReceipts eth_getCode eth_getLogs eth_getProof eth_getStorageAt
    eth_getTransactionByHash eth_getTransactionCount eth_getTransactionReceipt
    eth_maxPriorityFeePerGas eth_requestAccounts eth_simulateV1 eth_syncing net_version
    web3_clientVersion""".split()
)
# The only transaction fields that may be signed. A field outside this list could change
# what the transaction does without the check seeing it: authorizationList, for one, hands
# the whole account to other code (EIP-7702).
TX_FIELDS = frozenset(
    """from to data input value gas gasPrice maxFeePerGas maxPriorityFeePerGas nonce type
    chainId accessList""".split()
)

Checker = Callable[[Decoded, dict[str, Any]], Awaitable[PresignReport]]


class Refused(Exception):
    def __init__(self, message: str, code: int = REJECTED):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Policy:
    """What the operator, never the agent, decides."""

    chain_id: int
    on_warn: Literal["deny", "allow"] = "deny"
    recipients: frozenset[str] = field(default_factory=frozenset)
    # The most one transaction may pay in gas, in wei. A payload that looks harmless can still
    # burn the balance through its gas price.
    max_fee: int = 10**17

    def permits(self, report: PresignReport, decoded: Decoded) -> bool:
        if report.verdict == "allow":
            return True
        if report.verdict == "block":
            return False
        if self.on_warn == "allow":
            return True
        # Payments to addresses the operator named, when paying them is all this does. Judged
        # on every outflow and permission, not only on the reasons that fit in the report.
        paid = {
            f"o{i}"
            for i, flow in enumerate(decoded.outflows)
            if flow.recipient and flow.recipient.lower() in self.recipients
        }
        return (
            bool(paid)
            and report.reasons_omitted == 0
            and not any(i.grants for i in report.intents)
            and all(
                r.rule == "SENDS_ASSETS" and set(r.claim_ids) <= paid
                for r in report.reasons
                if r.severity != "allow"
            )
        )


def _param(params: Any, index: int) -> Any:
    if not isinstance(params, list) or len(params) <= index:
        raise Refused("Missing parameters.", INVALID_PARAMS)
    return params[index]


def _signer(value: Any) -> str:
    if not isinstance(value, str) or not ADDRESS.fullmatch(value):
        raise Refused("The signer must be an address.", INVALID_PARAMS)
    return value


QUANTITY = re.compile(r"0x[0-9a-fA-F]{1,64}")
# Some signers decode hex text without its 0x prefix, which would sign a hash unseen.
BARE_HEX = re.compile(r"[0-9a-fA-F]{64,}")


def _number(value: Any, name: str) -> int:
    # JSON-RPC quantities are 0x-hex. "10" is refused: one wallet reads ten, another sixteen.
    if isinstance(value, str) and QUANTITY.fullmatch(value):
        return int(value, 16)
    raise Refused(f"{name} must be a 0x-prefixed hex quantity.", INVALID_PARAMS)


def clean(raw: Any) -> dict[str, Any]:
    """The transaction as it is both checked and forwarded: no null fields, which mean the
    same as absent ones, and chainId as hex (a JSON number has only one reading)."""
    if not isinstance(raw, dict):
        raise Refused("Expected exactly one transaction object.", INVALID_PARAMS)
    tx = {name: value for name, value in raw.items() if value is not None}
    if type(tx.get("chainId")) is int and tx["chainId"] >= 0:
        tx["chainId"] = hex(tx["chainId"])
    return tx


def read_transaction(params: Any, policy: Policy) -> tuple[Decoded, dict[str, Any]]:
    raw = clean(_param(params, 0))
    if len(params) != 1:
        raise Refused("Expected exactly one transaction object.", INVALID_PARAMS)
    if extra := sorted(set(raw) - TX_FIELDS):
        raise Refused(f"Transaction field {extra[0][:40]!r} is not checked, so it is refused.")
    if "data" in raw and "input" in raw and raw["data"] != raw["input"]:
        raise Refused("data and input differ, so it is unclear which would be signed.")
    if raw.get("to") is None:
        raise Refused("Contract creation is not checked, so it is refused.")
    if "chainId" in raw and _number(raw["chainId"], "chainId") != policy.chain_id:
        raise Refused(f"The transaction is for another chain, not {policy.chain_id}.")
    if "maxPriorityFeePerGas" in raw and "maxFeePerGas" not in raw:
        raise Refused("maxPriorityFeePerGas without maxFeePerGas leaves the fee open.")
    for name in ("nonce", "gas", "gasPrice", "maxFeePerGas", "maxPriorityFeePerGas"):
        if name in raw:
            _number(raw[name], name)
    if _number(raw.get("type", "0x2"), "type") > 2:
        raise Refused("Only transaction types 0, 1 and 2 are checked.")
    if not _access_list(raw.get("accessList", [])):
        raise Refused("The accessList cannot be read.", INVALID_PARAMS)
    try:
        tx = TxInput.model_validate(
            {
                "from": raw.get("from"),
                "to": raw["to"],
                "data": raw.get("data", raw.get("input")) or "0x",
                "value": hex(_number(raw.get("value", "0x0"), "value")),
            }
        )
    except ValidationError:
        raise Refused("from, to, data or value cannot be read.", INVALID_PARAMS) from None
    return decode_transaction_intent(tx), tx.model_dump(by_alias=True)


def _access_list(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(entry, dict)
        and set(entry) == {"address", "storageKeys"}
        and isinstance(entry["address"], str)
        and ADDRESS.fullmatch(entry["address"])
        and isinstance(entry["storageKeys"], list)
        and all(isinstance(k, str) and QUANTITY.fullmatch(k) for k in entry["storageKeys"])
        for entry in value
    )


def with_fee_limit(raw: dict[str, Any], report: PresignReport, policy: Policy) -> dict[str, Any]:
    """The transaction to forward. When it sets a gas price but no gas limit, a limit is
    written in, from the simulated use, so the wallet cannot pick one above the maximum."""
    price = max(
        (_number(raw[f], f) for f in ("gasPrice", "maxFeePerGas") if f in raw), default=None
    )
    if price is None:
        return raw  # the wallet pays the market price
    if "gas" not in raw:
        used = report.simulation.gas_used if report.simulation else None
        raw = raw | {"gas": hex(min(used * 3 // 2 + 10_000, TX_GAS) if used else TX_GAS)}
    if price * _number(raw["gas"], "gas") > policy.max_fee:
        raise Refused("The gas price and limit allow a fee above the operator's maximum.")
    return raw


def read_typed_data(params: Any) -> tuple[Decoded, dict[str, Any]]:
    owner, typed = _signer(_param(params, 0)), _param(params, 1)
    if isinstance(typed, str):
        try:
            typed = json.loads(typed, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise Refused("The typed data is not valid JSON.", INVALID_PARAMS) from None
    if not isinstance(typed, dict):
        raise Refused("The typed data is not an object.", INVALID_PARAMS)
    return decode_typed_data(typed, owner), typed


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON parsers disagree on repeated keys, so the wallet could sign a different value
    from the one that was checked."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("repeated key")
    return result


def read_message(params: Any, index: int) -> tuple[Decoded, dict[str, Any]]:
    message = _param(params, index)
    _signer(_param(params, 1 - index))
    if not isinstance(message, str):
        raise Refused("The message is not a string.", INVALID_PARAMS)
    if any("\ud800" <= c <= "\udfff" for c in message):
        raise Refused("The message is not valid Unicode.", INVALID_PARAMS)
    # eth_sign may sign the bytes as they are, so 32 bytes of text can be a hash in disguise.
    if index == 1 and len(message.encode()) == 32:
        raise Refused("A 32-byte eth_sign message can be a hash, so it is refused.")
    if BARE_HEX.fullmatch(message) or (
        message.strip()[:2].lower() == "0x" and not HEX.fullmatch(message)
    ):
        raise Refused("The message is not standard 0x-hex, so what is signed is unclear.")
    return decode_message(message), {"message": message}


def read_payload(method: str, params: Any, policy: Policy) -> tuple[Decoded, dict[str, Any]] | None:
    """The payload a signing method carries, or None when the method only reads."""
    if method in ("eth_sendTransaction", "eth_signTransaction"):
        return read_transaction(params, policy)
    if method == "eth_signTypedData_v4":
        return read_typed_data(params)
    if method == "personal_sign":
        return read_message(params, 0)
    if method == "eth_sign":
        return read_message(params, 1)
    if method in READ_METHODS:
        return None
    if method == "eth_sendRawTransaction":
        raise Refused(
            "Send the unsigned transaction with eth_sendTransaction, so it can be checked "
            "before it is signed.",
            NOT_ALLOWED,
        )
    raise Refused(f"{method[:60]} is not forwarded by this guard.", NOT_ALLOWED)


@dataclass
class Guard:
    client: httpx.AsyncClient
    wallet_url: str
    policy: Policy
    check: Checker
    audit: Callable[[dict[str, Any]], None] = lambda entry: log.info(json.dumps(entry))

    async def handle(self, body: Any) -> dict[str, Any]:
        """One JSON-RPC request in, one response out, whatever goes wrong. An exception here
        would lose the answers to the rest of a batch, and with them a sent transaction."""
        try:
            return await self._handle(body)
        except Exception as exc:
            rid = body.get("id") if isinstance(body, dict) else None
            method = str(body.get("method")) if isinstance(body, dict) else ""
            self._record(method, "failed", type(exc).__name__)
            return _error(rid, REJECTED, "TraceIntel guard: the request could not be handled.")

    async def _handle(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or not isinstance(body.get("method"), str):
            return _error(None, INVALID_REQUEST, "Not a JSON-RPC request.")
        rid, method, params = body.get("id"), body["method"], body.get("params", [])
        try:
            payload = read_payload(method, params, self.policy)
        except Refused as exc:
            self._record(method, "refused", str(exc))
            return _error(rid, exc.code, f"TraceIntel guard: {exc}")
        if payload is not None:
            decoded, data = payload
            try:
                report = await self.check(decoded, data)
            except Exception as exc:  # whatever failed, an unchecked payload is not signed
                self._record(method, "refused", f"check failed: {type(exc).__name__}")
                return _error(rid, REJECTED, "TraceIntel guard: the check could not be completed.")
            if not self.policy.permits(report, decoded):
                self._record(method, "refused", report.headline, report)
                return _error(
                    rid,
                    REJECTED,
                    f"TraceIntel guard refused to sign. {report.headline}",
                    {
                        "verdict": report.verdict,
                        "reasons": [
                            {"rule": r.rule, "severity": r.severity, "text": r.text}
                            for r in report.reasons
                        ],
                    },
                )
            try:
                params = self._exact(method, params, report)
            except Refused as exc:
                self._record(method, "refused", str(exc), report)
                return _error(rid, exc.code, f"TraceIntel guard: {exc}")
            self._record(method, "forwarded", report.headline, report)
        return await self._forward(rid, method, params)

    def _exact(self, method: str, params: Any, report: PresignReport) -> Any:
        """The parameters as the wallet should read them, leaving it nothing to interpret."""
        if method in ("eth_sendTransaction", "eth_signTransaction"):
            return [with_fee_limit(clean(params[0]), report, self.policy)]
        if method in ("personal_sign", "eth_sign"):
            index = 0 if method == "personal_sign" else 1
            message = params[index]
            if not HEX.fullmatch(message):
                message = "0x" + message.encode().hex()
            return [message, params[1]] if index == 0 else [params[0], message]
        return params[:2]

    async def _forward(self, rid: Any, method: str, params: Any) -> dict[str, Any]:
        # Rebuilt from the parsed request, so the wallet reads the values that were checked.
        # Sent once: repeating a send after a timeout could sign twice.
        try:
            response = await self.client.post(
                self.wallet_url,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )
            answer = response.json()
            if not isinstance(answer, dict) or not ({"result", "error"} & set(answer)):
                raise ValueError("not a JSON-RPC response")
        except (httpx.HTTPError, ValueError):
            return _error(rid, WALLET_UNAVAILABLE, "TraceIntel guard: the wallet did not answer.")
        kept = "error" if "error" in answer else "result"
        return {"jsonrpc": "2.0", "id": rid, kept: answer[kept]}

    def _record(
        self, method: str, outcome: str, detail: str, report: PresignReport | None = None
    ) -> None:
        self.audit(
            {
                "time": datetime.now(UTC).isoformat(timespec="seconds"),
                "method": method[:60],
                "outcome": outcome,
                "verdict": report.verdict if report else None,
                "rules": [r.rule for r in report.reasons] if report else [],
                "detail": detail,
            }
        )


def _error(rid: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def _reply(content: Any, status: int = 200) -> Response:
    """JSON in plain ASCII. An id or a method name can hold half a surrogate pair, which has no
    UTF-8 form, and failing here would lose the answers to the rest of a batch."""
    return Response(json.dumps(content), status, media_type="application/json")


def create_guard_app(guard: Guard) -> Starlette:
    async def rpc(request: Request) -> Response:
        # A web page can post to localhost. Browsers attach Origin; agents do not.
        if "origin" in request.headers:
            return _reply(_error(None, INVALID_REQUEST, "Web pages may not call this."), 403)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return _reply(_error(None, INVALID_REQUEST, "Send application/json."), 415)
        chunks = bytearray()
        async for chunk in request.stream():
            chunks += chunk
            if len(chunks) > MAX_BODY:
                return _reply(_error(None, INVALID_REQUEST, "Request too large."), 413)
        try:
            body = json.loads(bytes(chunks), object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            return _reply(_error(None, -32700, "Not valid JSON."), 400)
        if not isinstance(body, list):
            return _reply(await guard.handle(body))
        if not 0 < len(body) <= MAX_BATCH:
            return _reply(_error(None, INVALID_REQUEST, "Batch size not supported."), 400)
        # In order: a later request in the batch may depend on an earlier one.
        return _reply([await guard.handle(item) for item in body])

    return Starlette(
        routes=[Route("/", rpc, methods=["POST"])],
        middleware=[
            # A page that rebinds its DNS name to 127.0.0.1 still sends its own Host.
            Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        ],
    )
