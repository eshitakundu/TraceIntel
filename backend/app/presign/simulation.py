"""What a transaction does when it is executed, measured rather than decoded.

Decoding proves what known formats grant and send. This module covers the rest: it runs the
unsigned transaction with `eth_simulateV1` on top of the pinned block and measures the
signer's balances and allowances before and after it. Nothing is signed or sent.

Two passes. The first runs the transaction alone, to learn which contracts mention the
signer in their logs. The second runs the same transaction between balance and allowance
reads, all in one simulated block. Logs only say where to look: any contract can emit a
"you received 1,000 USDC" event, so fungible amounts come from balanceOf() and allowance().
Native transfers come from the node itself, which reports them as logs of a pseudo-address
no contract can occupy.

A contract can tell it is being simulated and behave. So a simulation can add reasons to
warn or block, and never removes one.
"""

import asyncio
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from eth_abi.abi import decode as abi_decode
from eth_abi.exceptions import DecodingError
from eth_utils.crypto import keccak
from pydantic import Field

from app.blockchain.exposure_analyzer import decode_label, decode_uint
from app.blockchain.rpc_client import RpcClient, RpcError
from app.models.base import FrozenModel
from app.models.blockchain import Address, Evidence
from app.models.exposure import Quantity
from app.presign.intents import PERMIT2, UNISWAP, Decoded, Intent, TxInput, unlimited
from app.presign.reads import (
    ALLOWANCE,
    BALANCE_OF,
    DECIMALS,
    IS_APPROVED_FOR_ALL,
    PERMIT2_ALLOWANCE,
    SYMBOL,
    arg,
)

SIMULATION_TIMEOUT = 8
# Far more than an honest transaction moves or grants, so going over is itself a finding.
MAX_TOKENS = 48
MAX_GRANTS = 32
# Above what TX_GAS can emit (375 gas for the smallest log).
MAX_LOGS = 50_000
# Lists of places to look stop growing here; every limit above is lower.
MAX_LISTED = 200
# Less than this in native currency is dust, not something given in return.
DUST = 10**14
# Rebasing tokens can move a few base units more or less than asked.
ROUNDING = 10
MAX_EVIDENCE = 50_000
# The most gas one Ethereum transaction may use (EIP-7825). A cap also stops a payload from
# burning the whole simulated block, which would leave none for the reads after it.
TX_GAS = 2**24
READ_GAS = 300_000
INSUFFICIENT_FUNDS = -38014
# Where the node reports native transfers when traceTransfers is on.
NATIVE_LOG = "0x" + "ee" * 20
READER = "0x" + "00" * 20


def topic(signature: str) -> str:
    return "0x" + keccak(text=signature).hex()


TRANSFER = topic("Transfer(address,address,uint256)")
TRANSFER_SINGLE = topic("TransferSingle(address,address,address,uint256,uint256)")
TRANSFER_BATCH = topic("TransferBatch(address,address,address,uint256[],uint256[])")
APPROVAL = topic("Approval(address,address,uint256)")
APPROVAL_FOR_ALL = topic("ApprovalForAll(address,address,bool)")
PERMIT2_EVENTS = {
    topic("Approval(address,address,address,uint160,uint48)"),
    topic("Permit(address,address,address,uint160,uint48,uint48)"),
}


class AssetChange(FrozenModel):
    """The signer's net change in one asset."""

    kind: Literal["native", "token", "nft"]
    asset: Address | None = None
    # Chosen by the token's author: display it next to the address, never on its own.
    symbol: str | None = None
    decimals: int | None = None
    direction: Literal["out", "in"]
    amount_raw: Quantity
    token_id: Quantity | None = None
    # At least 95% of the balance held before the transaction left.
    emptied: bool = False
    # Who received it straight from the signer.
    recipients: tuple[Address, ...] = ()


class NftApproval(FrozenModel):
    token: Address
    token_id: Quantity
    spender: Address


class Simulation(FrozenModel):
    # ok: it ran. fails: it ran and reverted, or the signer cannot pay its value.
    # unstable: it ran, but not the same way twice, or its effects could not be measured.
    # unavailable: the provider could not simulate it, which proves nothing either way.
    status: Literal["ok", "fails", "unstable", "unavailable"]
    # The contract's own words when it reverts. Untrusted text; rules never read it.
    revert_reason: str | None = None
    insufficient_funds: bool = False
    changes: tuple[AssetChange, ...] = ()
    nft_approvals: tuple[NftApproval, ...] = ()
    gas_used: int | None = None
    # More assets or permissions were touched than are measured.
    truncated: bool = False
    # So many assets left or permissions appeared that some could not be measured.
    overflow: bool = Field(default=False, exclude=True)
    # Token -> who its logs say received it from the signer, and how much.
    paid: dict[str, dict[str, int]] = Field(default_factory=dict, exclude=True)
    # Permissions the signer has after the transaction that are larger than before it.
    grants: tuple[Intent, ...] = Field(default=(), exclude=True)
    # A router ends with more of an asset than it started with. Anyone can take it from there.
    left_in_router: bool = Field(default=False, exclude=True)
    # Every address that received an asset at any point in the transaction.
    receivers: frozenset[str] = Field(default=frozenset(), exclude=True)

    @property
    def losses(self) -> list[AssetChange]:
        return [c for c in self.changes if c.direction == "out"]

    @property
    def gains(self) -> list[AssetChange]:
        """What came back, worth counting. NFTs reported only by a log are left out in
        _changes, and dust here; a worthless token cannot be told from a real one."""
        return [
            c
            for c in self.changes
            if c.direction == "in" and (c.kind != "native" or int(c.amount_raw) >= DUST)
        ]


UNAVAILABLE = Simulation(status="unavailable")
MISBEHAVED = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OverflowError,
    TimeoutError,
    DecodingError,
)


@dataclass
class Touched:
    """What the first pass's logs say about the signer: places to measure, not facts."""

    native: int = 0
    tokens: list[str] = field(default_factory=list)
    # (collection, ID) -> net units; ERC-721 moves one unit.
    nfts: dict[tuple[str, int], int] = field(default_factory=lambda: defaultdict(int))
    collections: set[str] = field(default_factory=set)
    allowances: list[tuple[str, str]] = field(default_factory=list)
    permit2: list[tuple[str, str]] = field(default_factory=list)
    operators: list[tuple[str, str]] = field(default_factory=list)
    nft_approvals: list[tuple[str, int, str]] = field(default_factory=list)
    recipients: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    paid: dict[str, dict[str, int]] = field(default_factory=lambda: defaultdict(dict))
    sent: list[str] = field(default_factory=list)
    receivers: set[str] = field(default_factory=set)
    # What Uniswap routers received: (token, router) to measure, and net native currency.
    routed: list[tuple[str, str]] = field(default_factory=list)
    routed_native: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    truncated: bool = False


def _as_address(word: str) -> str:
    return "0x" + word[-40:].lower()


def _add(items: list[Any], item: Any) -> None:
    if len(items) < MAX_LISTED and item not in items:
        items.append(item)


def read_logs(logs: list[dict[str, Any]], owner: str) -> Touched:
    seen = Touched(truncated=len(logs) > MAX_LOGS)
    sent = seen.sent
    mentioned: list[str] = []
    for log in logs[:MAX_LOGS]:
        # A contract can emit a log no standard allows. It must not hide the others.
        try:
            _read_log(log, owner, seen, sent, mentioned)
        except MISBEHAVED:
            seen.truncated = True
    # Tokens the signer sent first, so noise from other contracts cannot push them out.
    seen.tokens = [t for t in dict.fromkeys([*sent, *mentioned]) if t not in seen.collections]
    return seen


def _read_log(
    log: dict[str, Any], owner: str, seen: Touched, sent: list[str], mentioned: list[str]
) -> None:
    address = str(log["address"]).lower()
    topics = [str(t).lower() for t in log["topics"]]
    data = bytes.fromhex(str(log["data"])[2:])
    if not topics:
        return
    head, words = topics[0], [_as_address(t) for t in topics[1:]]
    moved: list[tuple[int, int]] = []
    sender = receiver = None
    if head == TRANSFER and len(words) == 2:
        sender, receiver = words
    elif head == TRANSFER and len(words) == 3:
        sender, receiver = words[:2]
        moved = [(int(topics[3], 16), 1)]
    elif head == TRANSFER_SINGLE and len(words) == 3:
        sender, receiver = words[1:]
        moved = [abi_decode(["uint256", "uint256"], data)]
    elif head == TRANSFER_BATCH and len(words) == 3:
        sender, receiver = words[1:]
        moved = list(zip(*abi_decode(["uint256[]", "uint256[]"], data), strict=True))
    # The receiver comes last in a Transfer, and in the Deposit of a wrapped token.
    if words and words[-1] in UNISWAP and address != NATIVE_LOG:
        _add(seen.routed, (address, words[-1]))
    if receiver is not None and sender is not None:
        seen.receivers.add(receiver)
        if sender == owner and receiver != owner:
            _add(seen.recipients[address], receiver)
        if address == NATIVE_LOG:
            value = int.from_bytes(data)
            seen.native += value * ((receiver == owner) - (sender == owner))
            seen.routed_native[receiver] += value
            seen.routed_native[sender] -= value
            return
        if moved:
            seen.collections.add(address)
            for token_id, units in moved:
                if owner in (sender, receiver):
                    seen.nfts[(address, token_id)] += units * (
                        (receiver == owner) - (sender == owner)
                    )
            return
        if sender == owner:
            _add(sent, address)
            if receiver != owner and len(data) == 32:
                paid = seen.paid[address]
                paid[receiver] = paid.get(receiver, 0) + int.from_bytes(data)
    if owner not in words:
        return
    if address == PERMIT2:
        if head in PERMIT2_EVENTS and len(words) == 3 and words[0] == owner:
            _add(seen.permit2, (words[1], words[2]))
        return
    if head == APPROVAL and words[0] == owner and len(words) == 2:
        _add(seen.allowances, (address, words[1]))
    elif head == APPROVAL and words[0] == owner and len(words) == 3:
        seen.collections.add(address)
        if int(words[1], 16):
            _add(seen.nft_approvals, (address, int(topics[3], 16), words[1]))
    elif head == APPROVAL_FOR_ALL and words[0] == owner and len(words) == 2:
        seen.collections.add(address)
        _add(seen.operators, (address, words[1]))
    # Any other event naming the signer (WETH's Deposit, a vault share) is worth a look.
    _add(mentioned, address)


# A read placed before and after the transaction: (kind, contract, spender, router or None).
Probe = tuple[str, str, str | None]


def probes_for(seen: Touched, extra: Iterable[str]) -> tuple[list[Probe], bool, bool]:
    """The reads to make, whether anything is left out, and whether what is left out may
    have been sent or granted by the signer."""
    tokens = [
        t
        for t in dict.fromkeys([*seen.sent, *extra, *seen.tokens])
        if t not in seen.collections | {PERMIT2}
    ]
    # balanceOf() on an ERC-721 collection counts the NFTs held.
    collections = list(dict.fromkeys(token for token, _ in seen.nfts))
    probes: list[Probe] = [
        *(("balance", t, None) for t in tokens[:MAX_TOKENS]),
        *(("count", c, None) for c in collections[:MAX_TOKENS]),
        *(("router", t, r) for t, r in seen.routed[:MAX_TOKENS]),
    ]
    grants: list[Probe] = [
        *(("allowance", t, s) for t, s in seen.allowances),
        *(("permit2", t, s) for t, s in seen.permit2),
        *(("operator", t, s) for t, s in seen.operators),
    ]
    return (
        probes + grants[:MAX_GRANTS],
        max(len(tokens), len(seen.routed)) > MAX_TOKENS,
        max(len(seen.sent), len(collections)) > MAX_TOKENS
        or max(len(grants), len(seen.nft_approvals)) > MAX_GRANTS,
    )


def _read_call(probe: Probe, owner: str) -> tuple[str, str]:
    kind, token, spender = probe
    if kind in ("balance", "count"):
        return token, BALANCE_OF + arg(owner)
    assert spender is not None
    if kind == "router":
        return token, BALANCE_OF + arg(spender)
    if kind == "allowance":
        return token, ALLOWANCE + arg(owner) + arg(spender)
    if kind == "operator":
        return token, IS_APPROVED_FOR_ALL + arg(owner) + arg(spender)
    return PERMIT2, PERMIT2_ALLOWANCE + arg(owner) + arg(token) + arg(spender)


def _values(call: dict[str, Any], kind: str) -> tuple[int, ...] | None:
    """A probe's answer, or None when the contract did not give a standard one."""
    if call.get("status") != "0x1":
        return None
    raw = call.get("returnData")
    if not isinstance(raw, str):
        return None
    if kind == "permit2":
        if len(raw) != 2 + 64 * 3:
            return None
        return int(raw[2:66], 16), int(raw[66:130], 16)
    try:
        return (int(decode_uint(raw)),)
    except (ValueError, TypeError, DecodingError):
        return None


def _label(call: dict[str, Any]) -> str | None:
    if call.get("status") != "0x1":
        return None
    try:
        return decode_label(call["returnData"])
    except (ValueError, TypeError, KeyError, OverflowError, DecodingError):
        return None


def revert_text(call: dict[str, Any]) -> str | None:
    """The Error(string) a contract reverted with, reduced to plain characters."""
    error = call.get("error")
    data = error.get("data") if isinstance(error, dict) else None
    if not isinstance(data, str) or not data.startswith("0x08c379a0"):
        return None
    try:
        (text,) = abi_decode(["string"], bytes.fromhex(data[10:]))
    except (DecodingError, ValueError, OverflowError, UnicodeError):
        return None
    return re.sub(r"[^A-Za-z0-9 .,:;_/()'-]", "", text)[:120].strip() or None


async def _simulate(rpc: RpcClient, calls: list[dict[str, str]], tag: Any) -> list[dict[str, Any]]:
    blocks = await rpc.call(
        "eth_simulateV1",
        [
            {"blockStateCalls": [{"calls": calls}], "traceTransfers": True, "validation": False},
            tag,
        ],
    )
    results: list[dict[str, Any]] = blocks[0]["calls"]
    if len(results) != len(calls):
        raise ValueError("simulation returned a different number of calls")
    return results


async def simulate(
    rpc: RpcClient, tx: TxInput, decoded: Decoded, tag: Any
) -> tuple[Simulation, Evidence | None]:
    """Run the transaction on the pinned block. Never raises for a provider or token that
    misbehaves. If it cannot run at all it is `unavailable`, a coverage gap."""
    action = {
        "from": tx.sender.lower(),
        "to": tx.to.lower(),
        "input": tx.data,
        "value": hex(tx.wei),
        "gas": hex(TX_GAS),
    }
    try:
        async with asyncio.timeout(SIMULATION_TIMEOUT):
            (first,) = await _simulate(rpc, [action], tag)
            first["status"], first["logs"]
    except RpcError as exc:
        if exc.code == INSUFFICIENT_FUNDS:
            result = Simulation(status="fails", insufficient_funds=True)
            return result, _evidence(tx, tag, {"error_code": exc.code})
        return UNAVAILABLE, None
    except MISBEHAVED:
        return UNAVAILABLE, None
    if first["status"] != "0x1":
        result = Simulation(status="fails", revert_reason=revert_text(first))
        return result, _evidence(tx, tag, {"result": first})
    # It ran. From here a failure to measure is the transaction's doing until shown
    # otherwise, so it is a warning and not a gap that an attacker can cause.
    try:
        async with asyncio.timeout(SIMULATION_TIMEOUT):
            return await _measure(rpc, tx, action, first, decoded, tag)
    except (RpcError, *MISBEHAVED):
        return Simulation(status="unstable"), _evidence(tx, tag, {"logs": first.get("logs")})


def _evidence(tx: TxInput, tag: Any, data: dict[str, Any]) -> Evidence:
    if len(json.dumps(data)) > MAX_EVIDENCE:
        # Keep the measurements, which the claims rest on; drop the bulky raw logs.
        data = {k: v for k, v in data.items() if k in ("measured", "gas_used")}
        data["note"] = "Logs were too large to include."
    return Evidence(
        id="simulation",
        source="eth_simulateV1",
        description="The unsigned transaction executed on the pinned block, with the signer's "
        "balances and allowances read before and after it",
        data_json=json.dumps(
            {"block": tag, "from": tx.sender, "to": tx.to, "value": tx.value} | data
        ),
    )


def _events(call: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(log["address"], tuple(log["topics"]), log["data"]) for log in call["logs"]]


async def _measure(
    rpc: RpcClient,
    tx: TxInput,
    action: dict[str, str],
    first: dict[str, Any],
    decoded: Decoded,
    tag: Any,
) -> tuple[Simulation, Evidence]:
    owner = tx.sender.lower()
    seen = read_logs(first["logs"], owner)
    named = [f.asset for f in decoded.outflows if f.asset] + [i.token for i in decoded.intents]
    extra = [*named, *([tx.to.lower()] if tx.data != "0x" else [])]
    probes, truncated, overflow = probes_for(seen, extra)
    before: list[tuple[int, ...] | None] = []
    after: list[tuple[int, ...] | None] = []
    labels: dict[str, tuple[str | None, int | None]] = {}
    outcome = first
    if probes:

        def read(to: str, data: str) -> dict[str, str]:
            return {"from": READER, "to": to, "input": data, "gas": hex(READ_GAS)}

        reads = [read(*_read_call(p, owner)) for p in probes]
        tokens = [token for kind, token, _ in probes if kind == "balance"]
        meta = [read(t, data) for t in tokens for data in (SYMBOL, DECIMALS)]
        results = await _simulate(rpc, [*reads, action, *reads, *meta], tag)
        size = len(probes)
        outcome = results[size]
        if outcome["status"] != "0x1" or _events(outcome) != _events(first):
            raise ValueError("the transaction did not repeat its first result")
        before = [_values(r, p[0]) for r, p in zip(results[:size], probes, strict=True)]
        after = [
            _values(r, p[0]) for r, p in zip(results[size + 1 : 2 * size + 1], probes, strict=True)
        ]
        answers = results[2 * size + 1 :]
        for index, token in enumerate(tokens):
            decimals = _values(answers[2 * index + 1], "decimals")
            labels[token] = (
                _label(answers[2 * index]),
                decimals[0] if decimals and decimals[0] <= 255 else None,
            )
    changes = _changes(seen, probes, before, after, labels)
    # A token that left the signer but whose balance does not read is an unmeasured loss.
    unread = any(
        kind == "balance" and seen.recipients.get(token) and (was is None or now is None)
        for (kind, token, _), was, now in zip(probes, before, after, strict=True)
    )
    result = Simulation(
        status="ok",
        changes=tuple(changes),
        nft_approvals=tuple(
            NftApproval(token=t, token_id=str(i), spender=s)
            for t, i, s in seen.nft_approvals[:MAX_GRANTS]
            if seen.nfts.get((t, i), 0) >= 0
        ),
        gas_used=int(outcome["gasUsed"], 16),
        truncated=truncated or seen.truncated or unread,
        overflow=overflow,
        paid={token: dict(to) for token, to in seen.paid.items()},
        grants=tuple(_grants(probes, before, after, owner)),
        receivers=frozenset(seen.receivers),
        left_in_router=any(seen.routed_native[r] > DUST for r in UNISWAP)
        or any(
            kind == "router" and was and now and now[0] - was[0] > ROUNDING
            for (kind, _, _), was, now in zip(probes, before, after, strict=True)
        ),
    )
    evidence = _evidence(
        tx,
        tag,
        {
            "logs": first["logs"][:40],
            "measured": [
                {"read": kind, "contract": token, "spender": spender, "before": b, "after": a}
                for (kind, token, spender), b, a in zip(probes, before, after, strict=True)
            ],
            "gas_used": outcome["gasUsed"],
        },
    )
    return result, evidence


def _changes(
    seen: Touched,
    probes: list[Probe],
    before: list[tuple[int, ...] | None],
    after: list[tuple[int, ...] | None],
    labels: dict[str, tuple[str | None, int | None]],
) -> list[AssetChange]:
    changes: list[AssetChange] = []

    def add(delta: int, **fields: Any) -> None:
        if delta:
            out = delta < 0
            asset = fields.get("asset") or NATIVE_LOG
            changes.append(
                AssetChange(
                    direction="out" if out else "in",
                    amount_raw=str(abs(delta)),
                    recipients=tuple(seen.recipients.get(asset, [])[:3]) if out else (),
                    **fields,
                )
            )

    add(seen.native, kind="native", decimals=18)
    for (kind, token, _), was, now in zip(probes, before, after, strict=True):
        if kind != "balance" or was is None or now is None:
            continue
        symbol, decimals = labels[token]
        add(
            now[0] - was[0],
            kind="token",
            asset=token,
            symbol=symbol,
            decimals=decimals,
            emptied=was[0] > 0 and now[0] * 20 <= was[0],
        )
    counts = {
        token: (was[0], now[0])
        for (kind, token, _), was, now in zip(probes, before, after, strict=True)
        if kind == "count" and was is not None and now is not None
    }
    # Those that left come first, so incoming noise cannot push them out.
    for (token, token_id), units in sorted(seen.nfts.items(), key=lambda n: n[1] >= 0)[:32]:
        held, left = counts.get(token, (0, 0))
        if units > 0 and left <= held:
            continue  # only a log says it arrived
        add(
            units,
            kind="nft",
            asset=token,
            token_id=str(token_id),
            emptied=units < 0 and held > 0 and left == 0,
        )
    return sorted(changes, key=lambda c: c.direction != "out")


def _grants(
    probes: list[Probe],
    before: list[tuple[int, ...] | None],
    after: list[tuple[int, ...] | None],
    owner: str,
) -> list[Intent]:
    """Permissions larger after the transaction than before it. A permission that could not
    be read before counts as none, so it is reported rather than missed."""
    grants: list[Intent] = []
    for (kind, token, spender), was, now in zip(probes, before, after, strict=True):
        if (
            kind in ("balance", "count", "router")
            or spender is None
            or now is None
            or now[0] <= (was or (0,))[0]
        ):
            continue
        if kind == "operator":
            grants.append(
                Intent(
                    kind="nft_operator",
                    mode="operator",
                    target=token,
                    token=token,
                    owner=owner,
                    spender=spender,
                )
            )
            continue
        permit2 = kind == "permit2"
        grants.append(
            Intent(
                kind="permit2_approve" if permit2 else "erc20_approve",
                mode="set",
                target=PERMIT2 if permit2 else token,
                token=token,
                owner=owner,
                spender=spender,
                amount_raw=str(now[0]),
                unlimited=unlimited(now[0]),
                expiration=now[1] if permit2 else None,
            )
        )
    return grants


def undeclared(simulation: Simulation, decoded: Decoded) -> list[Intent]:
    """Permissions the simulation measured that decoding did not find, or that are larger
    than decoding said: a "revoke" that leaves an allowance is a grant."""
    allowed: dict[tuple[str, str, str], int | None] = {}
    for intent in decoded.intents:
        key = (intent.target, intent.token, intent.spender)
        if intent.mode == "increase" or (intent.kind == "nft_operator" and intent.grants):
            allowed[key] = None  # the total depends on state, which intent rules read
        elif allowed.get(key, 0) is not None:
            amount = int(intent.amount_raw or 0) if intent.grants else 0
            allowed[key] = max(allowed.get(key) or 0, amount)

    def declared(grant: Intent) -> bool:
        key = (grant.target, grant.token, grant.spender)
        if key not in allowed:
            return False
        most = allowed[key]
        return most is None or (grant.amount_raw is not None and int(grant.amount_raw) <= most)

    return [grant for grant in simulation.grants if not declared(grant)]
