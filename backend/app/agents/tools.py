"""Read-only investigation tools.

Each tool takes a permission ID that already exists in the evidence catalog (never a
free-form address), performs bounded read-only RPC calls, and returns claims written by
code with fresh evidence. A model can choose which tools run; it cannot change what they
observe or how the observation is phrased.
"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypedDict

from app.agents.catalog import short
from app.blockchain.contract_inspector import bytecode, delegate_of
from app.blockchain.proxy_detector import (
    BEACON_SLOT,
    IMPLEMENTATION_SLOT,
    resolve_beacon,
    storage_address,
)
from app.blockchain.rpc_client import RpcClient, RpcError
from app.models.blockchain import Contract, Coverage, Evidence
from app.models.exposure import PersistentExposure
from app.models.interpretation import CitedClaim, ToolName

# keccak256("eip1967.proxy.admin") - 1
ADMIN_SLOT = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
OWNER_SELECTOR = "0x8da5cb5b"
ADMIN_SELECTOR = "0xf851a440"  # admin()
SAFE_THRESHOLD_SELECTOR = "0xe75235b8"  # getThreshold()
SAFE_OWNERS_SELECTOR = "0xa0e67e2b"  # getOwners()
FACET_ADDRESSES_SELECTOR = "0x52ef6b2c"  # facetAddresses(), ERC-2535 diamond loupe
MIN_DELAY_SELECTOR = "0xf27a0c92"  # getMinDelay(), OpenZeppelin TimelockController
DELAY_SELECTOR = "0x6a42b8f8"  # delay(), Compound-style Timelock
# An address that is never a proxy admin, used to check that admin() is caller-gated.
PROBE_CALLER = "0x0000000000000000000000000000000000000001"
MAX_CONTROL_HOPS = 3
MAX_SAFE_OWNERS = 50
MAX_TIMELOCK_DELAY = 10 * 365 * 86400
DELEGATECALL = 0xF4
# A spender deployed this recently, and unknown, is how most wallet drainers look.
NEW_SPENDER_DAYS = 30
AGE_SAMPLE_BLOCKS = 10_000
AGE_PROBES = 7

# Published addresses of widely used spender contracts, each with the official page it was
# copied from (spender_registry.json). A match identifies a contract; it is never treated
# as a safety verdict.
REGISTRY_PATH = Path(__file__).with_name("spender_registry.json")


def load_registry(path: Path = REGISTRY_PATH) -> dict[int, list[dict[str, Any]]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {int(chain): entries for chain, entries in raw.items() if not chain.startswith("_")}


REGISTRY = load_registry()
KNOWN_SPENDERS: dict[int, dict[str, str]] = {
    chain: {entry["address"]: entry["name"] for entry in entries}
    for chain, entries in REGISTRY.items()
}
SPENDER_SOURCES: dict[int, dict[str, str]] = {
    chain: {entry["address"]: entry["source"] for entry in entries}
    for chain, entries in REGISTRY.items()
}
# Recognised spenders that legitimately take blanket NFT approvals (setApprovalForAll).
NFT_MARKETPLACES = frozenset(
    entry["address"]
    for entries in REGISTRY.values()
    for entry in entries
    if entry.get("nft_marketplace")
)


class SpenderFacts(TypedDict, total=False):
    """What the tools observed about a spender. Rules and the planner read only these keys."""

    kind: Literal["eoa", "delegated", "contract"]
    proxy: bool
    proxy_type: Literal["eip1967", "beacon", "diamond"]
    control: Literal["single_key", "contract", "undetermined"]
    # The upgrade authority was taken from owner(), the usual one in UUPS and ERC-2535.
    control_assumed: bool
    drift: Literal["upgraded", "code_changed", "unchanged"]
    known: str | None
    # Who owns a contract that is not a proxy: owner-only code may still move tokens.
    owner_control: Literal["single_key", "contract"]
    # The code contains DELEGATECALL, so it may run logic from elsewhere.
    delegatecall: bool
    age: Literal["new", "old", "unknown"]
    age_days: float


@dataclass
class ToolContext:
    rpc: RpcClient
    chain_id: int
    chain_name: str
    prefix: str
    contracts: dict[str, Contract]
    evidence: dict[str, Evidence]
    # Permission ID -> the permission (main analysis) or just its spender (pre-sign check,
    # where no permission exists yet).
    targets: dict[str, PersistentExposure] = field(default_factory=dict)
    spenders: dict[str, str] = field(default_factory=dict)
    # Block tag for "now": pinned to the exposure snapshot when one exists.
    tag: Any = "latest"
    # Compare the spender with its state at the approval block. Off for pre-sign checks,
    # where no approval exists yet.
    compare_history: bool = True
    # (number, timestamp) of the checked block. When set, unknown spenders are dated.
    head: tuple[int, int] | None = None

    def spender(self, pid: str) -> str:
        if pid in self.spenders:
            return self.spenders[pid]
        return self.targets[pid].historical.spender


@dataclass
class ToolResult:
    claims: list[CitedClaim] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)
    facts: SpenderFacts = field(default_factory=lambda: SpenderFacts())


def fingerprint(code: str) -> str:
    return hashlib.sha256(bytes.fromhex(code[2:])).hexdigest()[:16]


def _historical_record(ctx: ToolContext, spender: str) -> tuple[str | None, str | None] | None:
    """Spender code and implementation recorded at the approval block, if that state was read."""
    contract = ctx.contracts.get(spender)
    if not contract or contract.state != "historical" or not contract.evidence_ids:
        return None
    if contract.kind == "contract" and not contract.implementation:
        if contract.proxy != "not_detected":
            return None  # The proxy slots or the beacon could not be read then.
    record = ctx.evidence.get(contract.evidence_ids[0])
    if record is None:
        return None
    code = json.loads(record.data_json).get("code")
    return (code if isinstance(code, str) else None), contract.implementation


def has_opcode(code: str, opcode: int) -> bool:
    """Whether the bytecode executes `opcode` anywhere, skipping PUSH data."""
    try:
        raw = bytes.fromhex(code[2:]) if code.startswith("0x") else b""
    except ValueError:
        return False
    i = 0
    while i < len(raw):
        op = raw[i]
        if op == opcode:
            return True
        i += 1 + (op - 0x5F if 0x60 <= op <= 0x7F else 0)
    return False


async def _code_at(ctx: ToolContext, address: str, number: int) -> bool:
    return await bytecode(ctx.rpc, address, hex(number)) != "0x"


async def deployment(ctx: ToolContext, address: str) -> dict[str, Any]:
    """When a contract was deployed, as far as it matters: within the last NEW_SPENDER_DAYS
    (with the block), or before. Needs state from that long ago (an archive RPC); any read
    that fails leaves the age unknown, which never clears anything."""
    assert ctx.head is not None
    number, timestamp = ctx.head
    sample = max(number - AGE_SAMPLE_BLOCKS, 0)
    block = await ctx.rpc.call("eth_getBlockByNumber", [hex(sample), False])
    spacing = (timestamp - int(block["timestamp"], 16)) / max(number - sample, 1)
    if spacing <= 0:
        raise ValueError("block timestamps do not advance")
    edge = max(number - int(NEW_SPENDER_DAYS * 86400 / spacing), 0)
    if await _code_at(ctx, address, edge):
        return {"age": "old", "checked_block": edge}
    low, high = edge, number  # no code at low, code at high
    while high - low > 1:
        probes = sorted(
            {low + (high - low) * i // (AGE_PROBES + 1) for i in range(1, AGE_PROBES + 1)}
        )
        probes = [p for p in probes if low < p < high]
        found = await asyncio.gather(*(_code_at(ctx, address, p) for p in probes))
        for probe, has_code in zip(probes, found, strict=True):
            if has_code:
                high = probe
                break
            low = probe
    deployed = await ctx.rpc.call("eth_getBlockByNumber", [hex(high), False])
    days = max(timestamp - int(deployed["timestamp"], 16), 0) / 86400
    return {"age": "new", "deployed_block": high, "age_days": round(days, 1)}


async def owner_profile(ctx: ToolContext, pid: str, spender: str, result: ToolResult) -> None:
    """A contract that is not a proxy can still answer to one key: an owner whose functions
    may move what was approved. Reports who owns it, without claiming what owner code does."""
    owner = _word_address(await _try_call(ctx, spender, OWNER_SELECTOR))
    if not owner or owner == spender:
        return
    chain: list[dict[str, Any]] = []
    control, described = await classify_controller(ctx, owner, chain)
    result.facts["owner_control"] = "single_key" if control == "single_key" else "contract"
    eid = f"{ctx.prefix}:agent:{pid}:owner"
    result.evidence.append(
        Evidence(
            id=eid,
            source="eth_call owner() / eth_getCode",
            description="The spender's owner() and what controls it",
            data_json=json.dumps({"spender": spender, "block": ctx.tag, "chain": chain}),
        )
    )
    text = f"Spender {short(spender)} has an owner: {described}."
    if control == "single_key":
        text += (
            " Owner-only functions in its code may be able to move approved tokens; "
            "TraceIntel does not read the source to rule that out."
        )
    result.claims.append(CitedClaim(id=f"{pid}:owner", text=text, evidence_ids=(eid,)))


async def age_profile(ctx: ToolContext, pid: str, spender: str, result: ToolResult) -> None:
    eid = f"{ctx.prefix}:agent:{pid}:age"
    try:
        found = await deployment(ctx, spender)
    except (RpcError, ValueError, TypeError, KeyError) as exc:
        found = {"age": "unknown", "error": type(exc).__name__}
    result.facts["age"] = found["age"]
    name = short(spender)
    if found["age"] == "new":
        result.facts["age_days"] = found["age_days"]
        text = (
            f"Spender {name} was deployed {found['age_days']:g} days ago, at block "
            f"{found['deployed_block']}."
        )
    elif found["age"] == "old":
        text = f"Spender {name} has existed for more than {NEW_SPENDER_DAYS} days."
    else:
        text = f"When spender {name} was deployed could not be read (it needs archive state)."
    result.evidence.append(
        Evidence(
            id=eid,
            source="eth_getCode at past blocks / eth_getBlockByNumber",
            description=f"Whether the spender existed {NEW_SPENDER_DAYS} days ago, and if "
            "not, the block it was deployed in",
            data_json=json.dumps({"spender": spender, **found}),
        )
    )
    result.claims.append(CitedClaim(id=f"{pid}:age", text=text, evidence_ids=(eid,)))


async def spender_profile(ctx: ToolContext, pid: str) -> ToolResult:
    spender = ctx.spender(pid)
    code = await bytecode(ctx.rpc, spender, ctx.tag)
    delegate = delegate_of(code)
    implementation = None
    beacon = beacon_implementation = None
    beacon_unread = False
    diamond = False
    if code != "0x" and not delegate:
        implementation = storage_address(
            await ctx.rpc.call("eth_getStorageAt", [spender, IMPLEMENTATION_SLOT, ctx.tag])
        )
        if not implementation:
            beacon = storage_address(
                await ctx.rpc.call("eth_getStorageAt", [spender, BEACON_SLOT, ctx.tag])
            )
        if beacon and ctx.compare_history:
            try:
                beacon_implementation = await resolve_beacon(ctx.rpc, beacon, ctx.tag)
            except (RpcError, ValueError):
                beacon_unread = True
        if not implementation and not beacon:
            facets = await _try_call(ctx, spender, FACET_ADDRESSES_SELECTOR)
            diamond = bool(_address_array_length(facets))
    eid = f"{ctx.prefix}:agent:{pid}:spender"
    result = ToolResult(
        evidence=[
            Evidence(
                id=eid,
                source="eth_getCode / eth_getStorageAt / eth_call facetAddresses()",
                description="Spender code, EIP-1967 implementation and ERC-2535 facets at the "
                "checked block",
                data_json=json.dumps(
                    {
                        "spender": spender,
                        "block": ctx.tag,
                        "code_bytes": (len(code) - 2) // 2,
                        "code_fingerprint": fingerprint(code) if code != "0x" else None,
                        "delegate": delegate,
                        "implementation": implementation,
                        "beacon": beacon,
                        "beacon_implementation": beacon_implementation,
                        "diamond": diamond,
                    }
                ),
            )
        ],
        facts=SpenderFacts(kind="eoa" if code == "0x" else "delegated" if delegate else "contract"),
    )
    name = short(spender)
    if code == "0x":
        text = (
            f"Spender {name} is a private-key account, not a contract: whoever holds the key "
            "can move the approved tokens at any time, and no code limits what they do."
        )
    elif delegate:
        text = (
            f"Spender {name} is an EIP-7702 delegated account running code from "
            f"{short(delegate)}; its key holder can change that code at any time."
        )
    elif implementation:
        result.facts["proxy"] = True
        result.facts["proxy_type"] = "eip1967"
        text = (
            f"Spender {name} is an upgradeable EIP-1967 proxy; its logic currently lives at "
            f"{short(implementation)} and can be replaced by its upgrade authority."
        )
    elif beacon:
        result.facts["proxy"] = True
        result.facts["proxy_type"] = "beacon"
        text = (
            f"Spender {name} is an upgradeable EIP-1967 beacon proxy; its logic comes from "
            f"beacon {short(beacon)} and can be replaced by the beacon's owner."
        )
    elif diamond:
        result.facts["proxy"] = True
        result.facts["proxy_type"] = "diamond"
        text = (
            f"Spender {name} is an ERC-2535 diamond: its functions live in replaceable "
            "facets, so its logic can be changed by whoever controls diamondCut."
        )
    else:
        result.facts["delegatecall"] = has_opcode(code, DELEGATECALL)
        text = f"Spender {name} is a contract with no EIP-1967 upgrade slot and no diamond facets"
        text += (
            "; its code can DELEGATECALL, so it may run logic from elsewhere in a way "
            "TraceIntel does not trace."
            if result.facts["delegatecall"]
            else "."
        )
    result.claims.append(CitedClaim(id=f"{pid}:spender", text=text, evidence_ids=(eid,)))
    if result.facts["kind"] == "contract" and not result.facts.get("proxy"):
        await owner_profile(ctx, pid, spender, result)
    unknown = spender not in KNOWN_SPENDERS.get(ctx.chain_id, {})
    if ctx.head is not None and result.facts["kind"] == "contract" and unknown:
        await age_profile(ctx, pid, spender, result)
    if not ctx.compare_history:
        return result

    record = None if beacon_unread else _historical_record(ctx, spender)
    if record is None or record[0] is None:
        result.claims.append(
            CitedClaim(
                id=f"{pid}:drift",
                text=f"Whether spender {name} changed since the approval cannot be verified: "
                "the contract state to compare could not be read.",
                evidence_ids=(),
            )
        )
        result.coverage.append(
            Coverage(
                area=f"drift:{spender}",
                status="unavailable",
                reason="Approval-block state unavailable; use an archive-capable RPC.",
            )
        )
        return result
    code_then, implementation_then = record
    # The record names a beacon's implementation or an EIP-7702 delegate the same way.
    implementation = implementation or beacon_implementation or delegate
    then_id = ctx.contracts[spender].evidence_ids
    if implementation_then != implementation and (implementation_then or implementation):
        result.facts["drift"] = "upgraded"
        text = (
            f"Spender {name} was upgraded after the approval: its implementation changed from "
            f"{short(implementation_then or 'none')} to {short(implementation or 'none')}."
        )
    elif code_then != code:
        result.facts["drift"] = "code_changed"
        text = f"Spender {name}'s bytecode changed after the approval block."
    else:
        result.facts["drift"] = "unchanged"
        text = f"Spender {name} is unchanged since the approval block" + (
            ": same bytecode and same implementation." if implementation else ": same bytecode."
        )
    result.claims.append(CitedClaim(id=f"{pid}:drift", text=text, evidence_ids=(*then_id[:2], eid)))
    return result


async def _try_call(ctx: ToolContext, to: str, data: str, sender: str | None = None) -> str | None:
    """eth_call that treats a revert or malformed reply as "no answer"."""
    tx = {"to": to, "data": data} | ({"from": sender} if sender else {})
    try:
        result = await ctx.rpc.call("eth_call", [tx, ctx.tag])
    except (RpcError, ValueError):
        return None
    return result if isinstance(result, str) and result.startswith("0x") else None


def _word_address(word: str | None) -> str | None:
    if word is None or len(word) != 66:
        return None
    try:
        return storage_address(word)
    except ValueError:
        return None


def _word_uint(word: str | None) -> int | None:
    if word is None or len(word) != 66:
        return None
    try:
        return int(word, 16)
    except ValueError:
        return None


def _address_array_length(word: str | None) -> int | None:
    """Length of an ABI-encoded address[] return value, if it is well formed."""
    if word is None or len(word) < 130 or (len(word) - 2) % 64:
        return None
    try:
        offset, length = int(word[2:66], 16), int(word[66:130], 16)
    except ValueError:
        return None
    if offset != 32 or len(word) != 130 + 64 * length:
        return None
    return length


def embedded_addresses(code: str, limit: int = 8) -> list[str]:
    """20-byte constants pushed by the bytecode (PUSH20, or PUSH32 with 12 zero bytes)."""
    try:
        raw = bytes.fromhex(code[2:]) if code.startswith("0x") else b""
    except ValueError:
        return []
    found: list[str] = []
    i = 0
    while i < len(raw) and len(found) < limit:
        op = raw[i]
        size = op - 0x5F if 0x60 <= op <= 0x7F else 0
        value = raw[i + 1 : i + 1 + size]
        if len(value) == size and (size == 20 or (size == 32 and value[:12] == bytes(12))):
            candidate = "0x" + value[-20:].hex()
            if int(candidate, 16) > 0xFFFF and candidate not in found:
                found.append(candidate)
        i += 1 + size
    return found


async def immutable_admin(ctx: ToolContext, proxy: str, code: str) -> str | None:
    """Find an admin fixed in the proxy's code (Aave-style immutable admin proxies).

    A candidate counts only if admin() answers with that address when called from it, and
    not when called from anyone else: that is the caller-gated admin() of a transparent
    proxy, so the answer can't come from the implementation.
    """
    for candidate in embedded_addresses(code):
        if _word_address(await _try_call(ctx, proxy, ADMIN_SELECTOR, candidate)) != candidate:
            continue
        if _word_address(await _try_call(ctx, proxy, ADMIN_SELECTOR, PROBE_CALLER)) == candidate:
            return None
        return candidate
    return None


def _duration(seconds: int) -> str:
    if seconds >= 86400:
        days = round(seconds / 86400, 1)
        return f"{days:g} day" + ("" if days == 1 else "s")
    hours = round(seconds / 3600, 1)
    return f"{hours:g} hour" + ("" if hours == 1 else "s")


Control = Literal["single_key", "contract"]


async def classify_controller(
    ctx: ToolContext, address: str, chain: list[dict[str, Any]]
) -> tuple[Control, str]:
    """Walk an upgrade authority up to MAX_CONTROL_HOPS: key, Safe multisig, timelock, owner()."""
    code = await bytecode(ctx.rpc, address, ctx.tag)
    hop: dict[str, Any] = {"address": address, "code_bytes": (len(code) - 2) // 2}
    chain.append(hop)
    if code == "0x" or delegate_of(code):
        hop["type"] = "key"
        return "single_key", f"{short(address)}, a single externally owned key"
    threshold = _word_uint(await _try_call(ctx, address, SAFE_THRESHOLD_SELECTOR))
    if threshold and threshold <= MAX_SAFE_OWNERS:
        owners = _address_array_length(await _try_call(ctx, address, SAFE_OWNERS_SELECTOR))
        if owners and threshold <= owners <= MAX_SAFE_OWNERS:
            hop.update(type="multisig", threshold=threshold, owners=owners)
            if threshold == 1:
                return "single_key", (
                    f"{short(address)}, a 1-of-{owners} multisig: any one of its keys can act alone"
                )
            return "contract", f"{short(address)}, a {threshold}-of-{owners} multisig"
    for selector in (MIN_DELAY_SELECTOR, DELAY_SELECTOR):
        delay = _word_uint(await _try_call(ctx, address, selector))
        if delay and delay <= MAX_TIMELOCK_DELAY:
            hop.update(type="timelock", delay_seconds=delay)
            return "contract", (
                f"{short(address)}, a timelock that holds every change for {_duration(delay)}"
            )
    owner = _word_address(await _try_call(ctx, address, OWNER_SELECTOR))
    hop["owner"] = owner
    if owner and owner != address and len(chain) < MAX_CONTROL_HOPS:
        control, described = await classify_controller(ctx, owner, chain)
        return control, f"contract {short(address)}, owned by {described}"
    hop["type"] = "contract"
    return "contract", f"contract {short(address)}"


VIA = {"eip1967_beacon": "its beacon, ", "immutable_admin": "an admin fixed in its code, "}


async def upgrade_control(ctx: ToolContext, pid: str) -> ToolResult:
    spender = ctx.spender(pid)
    name = short(spender)
    admin = storage_address(await ctx.rpc.call("eth_getStorageAt", [spender, ADMIN_SLOT, ctx.tag]))
    found_by = "eip1967_admin_slot" if admin else None
    if not admin:
        beacon = storage_address(
            await ctx.rpc.call("eth_getStorageAt", [spender, BEACON_SLOT, ctx.tag])
        )
        if beacon:
            admin, found_by = beacon, "eip1967_beacon"
    if not admin:
        admin = await immutable_admin(ctx, spender, await bytecode(ctx.rpc, spender, ctx.tag))
        found_by = "immutable_admin" if admin else None
    if not admin:
        # UUPS proxies and ERC-2535 diamonds usually gate upgrades on owner().
        owner = _word_address(await _try_call(ctx, spender, OWNER_SELECTOR))
        if owner and owner != spender:
            admin, found_by = owner, "owner_function"
    eid = f"{ctx.prefix}:agent:{pid}:control"
    chain: list[dict[str, Any]] = []
    data: dict[str, Any] = {
        "spender": spender,
        "block": ctx.tag,
        "admin": admin,
        "found_by": found_by,
        "chain": chain,
    }
    control: Literal["single_key", "contract", "undetermined"]
    if not admin:
        control = "undetermined"
        text = (
            f"Spender {name} records no EIP-1967 admin or beacon and no admin in its code; if "
            "it is upgradeable, the authority sits inside its implementation (UUPS-style) and "
            "was not determined."
        )
    else:
        control, described = await classify_controller(ctx, admin, chain)
        via = VIA.get(found_by or "", "")
        if found_by == "owner_function":
            text = (
                f"Upgrades to spender {name} are most likely controlled by its owner(), "
                f"{described}: owner() is the usual upgrade authority in UUPS proxies and "
                "ERC-2535 diamonds, but it was not read from the upgrade function itself."
            )
        else:
            text = f"Upgrades to spender {name} are controlled by {via}{described}."
        if control == "single_key":
            text += " One private key can replace the spender's logic."
    facts = SpenderFacts(control=control)
    if found_by == "owner_function":
        facts["control_assumed"] = True
    return ToolResult(
        claims=[CitedClaim(id=f"{pid}:control", text=text, evidence_ids=(eid,))],
        evidence=[
            Evidence(
                id=eid,
                source="eth_getStorageAt / eth_getCode / eth_call",
                description="Upgrade authority at the checked block: EIP-1967 admin, beacon "
                "or code-fixed admin, then multisig threshold, timelock delay and owner()",
                data_json=json.dumps(data),
            )
        ],
        facts=facts,
    )


async def known_spender(ctx: ToolContext, pid: str) -> ToolResult:
    spender = ctx.spender(pid)
    match = KNOWN_SPENDERS.get(ctx.chain_id, {}).get(spender)
    eid = f"{ctx.prefix}:agent:{pid}:known"
    text = (
        f"Spender {short(spender)} is the published {match} contract on {ctx.chain_name}. "
        "That identifies who was approved; it is not a safety guarantee."
        if match
        else f"Spender {short(spender)} is not one of the widely used protocol contracts "
        "TraceIntel recognises; that alone says nothing about its safety."
    )
    return ToolResult(
        claims=[CitedClaim(id=f"{pid}:known", text=text, evidence_ids=(eid,))],
        evidence=[
            Evidence(
                id=eid,
                source="TraceIntel spender registry",
                description="Static list of published protocol contract addresses",
                data_json=json.dumps(
                    {
                        "spender": spender,
                        "chain_id": ctx.chain_id,
                        "match": match,
                        "source": SPENDER_SOURCES.get(ctx.chain_id, {}).get(spender),
                    }
                ),
            )
        ],
        facts=SpenderFacts(known=match),
    )


TOOLS: dict[ToolName, Callable[[ToolContext, str], Awaitable[ToolResult]]] = {
    "spender_profile": spender_profile,
    "upgrade_control": upgrade_control,
    "known_spender": known_spender,
}
