"""Pre-sign check: decode → simulate and read at one pinned block → spender tools → rules.

The verdict comes from rules.py. The optional explanation (explain.py) can only select
claims this module wrote, and cannot change the verdict.
"""

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from app.agents.catalog import Catalog, amount, safe_label, short
from app.agents.tools import TOOLS, SpenderFacts, ToolContext, ToolResult
from app.blockchain.chains import Chain
from app.blockchain.rpc_client import RpcClient, RpcError
from app.models.base import FrozenModel
from app.models.blockchain import Evidence
from app.models.interpretation import CitedClaim, ReportDraft, ToolName
from app.presign.expectation import Expectation, baseline_reading, compare
from app.presign.intents import (
    MAX_INTENTS,
    Decoded,
    Intent,
    Listing,
    ListingItem,
    TxInput,
    unlimited,
)
from app.presign.outflows import NATIVE, Outflow
from app.presign.prices import Prices, exchanged, read_prices
from app.presign.reads import State, TokenInfo, read_state, read_tokens
from app.presign.rules import Facts, Reason, Severity, dollars, evaluate, trade_of
from app.presign.simulation import AssetChange, Simulation, simulate, undeclared
from app.presign.tokens import listed_name

CHECK_TIMEOUT = 20
# Dating an unknown spender walks past blocks, so tools get more time than a single read.
TOOL_TIMEOUT = 12
MAX_INPUT_EVIDENCE = 20_000


class BlockRef(FrozenModel):
    number: int
    hash: str
    timestamp: int


class CheckStep(FrozenModel):
    name: str
    permission_id: str
    status: Literal["ok", "error"]
    duration_ms: int


class Explanation(FrozenModel):
    author: Literal["model", "baseline"]
    model: str | None = None
    summary: tuple[CitedClaim, ...]
    findings: tuple[CitedClaim, ...] = ()
    uncertainties: tuple[CitedClaim, ...] = ()
    reason: str | None = None


class RequestReading(FrozenModel):
    """How the user's request was read, and by whom."""

    author: Literal["model", "baseline"]
    model: str | None = None
    expectation: Expectation
    reason: str | None = None


class PresignReport(FrozenModel):
    verdict: Severity
    headline: str
    chain: str
    source: Literal["transaction", "signature", "message"]
    function: str | None
    intents: tuple[Intent, ...]
    reasons: tuple[Reason, ...]
    # Reasons that fired but did not fit in the list above.
    reasons_omitted: int = 0
    claims: tuple[CitedClaim, ...]
    evidence: tuple[Evidence, ...]
    coverage_gaps: tuple[str, ...]
    block: BlockRef | None
    checks: tuple[CheckStep, ...]
    explanation: Explanation | None = None
    request: RequestReading | None = None
    # What executing the transaction did. None for signatures and messages.
    simulation: Simulation | None = None
    duration_ms: int
    note: str = "Read-only check. Nothing was signed or sent."

    def to_json(self) -> dict[str, Any]:
        """JSON for agents: evidence data as objects rather than encoded strings."""
        data = self.model_dump(mode="json")
        data["evidence"] = [
            {"id": e.id, "source": e.source, "description": e.description, "data": e.data()}
            for e in self.evidence
        ]
        return data


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _date(timestamp: int | None) -> str:
    if not timestamp:
        return "no expiry set"
    if timestamp >= 2**47:
        return "never"
    try:
        return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "never"


def intent_claims(facts: Facts, input_id: str, state_id: str | None) -> list[CitedClaim]:
    """Sentences about one intent, written by code. Token labels pass the same filter as
    the main app, so attacker-chosen names never reach a model."""
    pid, intent, state = facts.pid, facts.intent, facts.state or State()
    label = safe_label(state.symbol) or f"token {short(intent.token)}"
    owner, spender = short(intent.owner), short(intent.spender)
    cited = (input_id, state_id) if state_id else (input_id,)

    def amt(raw: int | None, wide: bool | None = False) -> str:
        if raw is None:
            return "an unknown amount"
        return f"{amount(str(raw), state.decimals, bool(wide))} {label}"

    granted = amt(
        int(intent.amount_raw) if intent.amount_raw is not None else None,
        intent.unlimited,
    )
    now = (
        f" (now: {amt(state.allowance, unlimited(state.allowance))})"
        if state.allowance is not None
        else ""
    )
    text = {
        "erc20_approve": f"This transaction would set {owner}'s allowance for spender {spender} "
        f"to {granted}{now}.",
        "erc20_increase": f"This transaction would raise {owner}'s allowance for spender "
        f"{spender} by {granted}{now}; the new total would be "
        f"{amt(facts.effective_amount, facts.effective_unlimited)}.",
        "erc20_decrease": f"This transaction would lower {owner}'s allowance for spender "
        f"{spender} by {granted}{now}.",
        "erc20_permit": f"Signing this would let spender {spender} use up to {granted} of "
        f"{owner}'s balance without a transaction from {owner}; the signature can be used until "
        f"{_date(intent.expiration)}.",
        "permit2_approve": f"This transaction would let spender {spender} move up to {granted} "
        f"from {owner} through Permit2, until {_date(intent.expiration)}.",
        "permit2_permit": f"Signing this would let spender {spender} move up to {granted} from "
        f"{owner} through Permit2, until {_date(intent.expiration)}.",
        "permit2_transfer": f"Signing this would let spender {spender} pull up to {granted} "
        f"from {owner} once, until {_date(intent.expiration)}.",
        "nft_operator": (
            f"This transaction would let operator {spender} transfer every NFT {owner} holds "
            f"in collection {short(intent.token)}, now and in future."
            if intent.grants
            else f"This transaction would remove operator {spender}'s access to {owner}'s NFTs "
            f"in collection {short(intent.token)}."
        ),
    }[intent.kind]
    if state.is_nft:
        text = (
            f"This transaction would let {spender} transfer NFT #0 of collection "
            f"{short(intent.token)}."
        )
    claims = [CitedClaim(id=pid, text=text, evidence_ids=cited)]
    if not state_id:
        return claims
    if state.target_has_code is False:
        claims.append(
            CitedClaim(
                id=f"{pid}:target",
                text=f"{short(intent.target)} has no contract code, so it is not a token, "
                "NFT collection or Permit2 contract.",
                evidence_ids=(state_id,),
            )
        )
    if intent.kind == "nft_operator":
        if intent.grants and state.operator_approved:
            claims.append(
                CitedClaim(
                    id=f"{pid}:reach",
                    text=f"Operator {spender} is already approved for this collection.",
                    evidence_ids=(state_id,),
                )
            )
        return claims
    if state.balance is not None and intent.grants and not state.is_nft:
        wide = facts.effective_unlimited
        reach = facts.effective_amount
        limit = state.token_to_permit2 if intent.target != intent.token else None
        caps = [x for x in (reach, limit) if x is not None]
        reachable = min([state.balance, *caps])
        text = f"{owner} holds {amt(state.balance)} at the checked block, so {spender} could " + (
            f"move all of it, and any {label} received later."
            if wide and (limit is None or limit >= state.balance)
            else f"move up to {amt(reachable)}."
        )
        if limit == 0:
            text += " Permit2 has no allowance from this owner for the token yet."
        claims.append(CitedClaim(id=f"{pid}:reach", text=text, evidence_ids=(state_id,)))
    return claims


def baseline_explanation(catalog: Catalog, reasons: int) -> ReportDraft:
    claims = catalog.by_id()
    verdicts = [f"v{i}" for i in range(reasons) if f"v{i}" in claims]
    support = [c for c in claims if c.startswith("p") and ":" not in c] + [
        c for c in claims if c.startswith("p") and c.endswith((":reach", ":spender", ":control"))
    ]
    gaps = [c for c in claims if c.startswith("gap:")]
    return ReportDraft(
        summary=verdicts[:2] or [c for c in support[:1]] or ["input"],
        findings=support[:4],
        uncertainties=gaps[:3],
    )


def expand(ids: list[str], catalog: Catalog) -> tuple[CitedClaim, ...]:
    claims = catalog.by_id()
    return tuple(claims[i] for i in dict.fromkeys(ids) if i in claims)


class BlockMoved(Exception):
    """The pinned block stopped being canonical while it was being read."""


def tool_context(
    rpc: RpcClient, chain: Chain, items: list[Facts], tag: Any, block: BlockRef
) -> ToolContext:
    """The shared spender tools, pointed at each proposed spender. No approval exists yet,
    so there is no history to compare; unknown spenders are dated from the pinned block."""
    return ToolContext(
        rpc=rpc,
        chain_id=chain.chain_id,
        chain_name=chain.name,
        prefix="presign",
        contracts={},
        evidence={},
        spenders={facts.pid: facts.intent.spender for facts in items},
        tag=tag,
        compare_history=False,
        head=(block.number, block.timestamp),
    )


async def run_tool(
    ctx: ToolContext, tool: ToolName, pid: str
) -> tuple[ToolName, str, ToolResult | None, int]:
    started = time.monotonic()
    try:
        async with asyncio.timeout(TOOL_TIMEOUT):
            return tool, pid, await TOOLS[tool](ctx, pid), _ms(started)
    except (RpcError, ValueError, TypeError, KeyError, TimeoutError):
        return tool, pid, None, _ms(started)


@dataclass
class ChainRead:
    """Everything read from the chain for one check, at one pinned block."""

    block: BlockRef
    evidence: list[Evidence] = field(default_factory=list)
    claims: list[CitedClaim] = field(default_factory=list)
    checks: list[CheckStep] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    state_ids: dict[str, str] = field(default_factory=dict)
    tokens: dict[str, TokenInfo] = field(default_factory=dict)
    simulation: Simulation | None = None
    prices: Prices | None = None
    # Permissions only the simulation found.
    hidden: list[Facts] = field(default_factory=list)


async def pin_block(rpc: RpcClient, at: int | None = None) -> BlockRef:
    latest = await rpc.call("eth_getBlockByNumber", ["latest" if at is None else hex(at), False])
    return BlockRef(
        number=int(latest["number"], 16),
        hash=latest["hash"],
        timestamp=int(latest["timestamp"], 16),
    )


async def investigate(ctx: ToolContext, granting: list[Facts], read: ChainRead) -> None:
    """Run spender_profile and known_spender on every spender, then upgrade_control on the
    proxies. Facts go onto each intent; a tool that fails leaves its spender unverified."""
    by_pid = {f.pid: f for f in granting}
    first: tuple[ToolName, ...] = ("spender_profile", "known_spender")
    pending: list[tuple[ToolName, str]] = [(tool, f.pid) for f in granting for tool in first]
    while pending:
        results = await asyncio.gather(*(run_tool(ctx, t, p) for t, p in pending))
        pending = []
        for tool, pid, result, duration in results:
            facts = by_pid[pid]
            read.checks.append(
                CheckStep(
                    name=tool,
                    permission_id=pid,
                    status="ok" if result else "error",
                    duration_ms=duration,
                )
            )
            if result is None:
                facts.failed_tools.append(tool)
                read.gaps.append(f"{tool} for {pid} could not complete.")
                continue
            facts.spender.update(result.facts)
            read.claims += result.claims
            read.evidence += result.evidence
            if tool == "spender_profile" and result.facts.get("proxy"):
                pending.append(("upgrade_control", pid))


def sent_tokens(decoded: Decoded) -> list[str]:
    """Tokens whose unit a comparison needs: those sent, and those a swap can sell."""
    sold = [s.token_in for s in decoded.swaps if s.token_in and s.token_in != NATIVE]
    return list(
        dict.fromkeys(
            sold[:MAX_INTENTS]
            + [
                f.asset
                for f in decoded.outflows
                if f.asset and f.recipient and f.kind in ("token", "token_or_nft")
            ]
        )
    )


async def read_chain(
    rpc: RpcClient,
    chain: Chain,
    decoded: Decoded,
    items: list[Facts],
    tx: TxInput | None = None,
    at: int | None = None,
) -> ChainRead:
    """Pin a block, simulate the transaction, read owner and token state for every intent,
    investigate every spender, then check the block is still canonical. Raises BlockMoved
    if it is not."""
    granting = [f for f in items if f.intent.grants]
    readable = [f for f in items if f.intent.grants or f.intent.may_be_nft]
    block = await pin_block(rpc, at)
    tag = {"blockHash": block.hash, "requireCanonical": True}
    read = ChainRead(block=block)
    read.evidence.append(
        Evidence(
            id="presign:block",
            source="eth_getBlockByNumber",
            description="Pinned block for every read, revalidated afterwards",
            data_json=block.model_dump_json(),
        )
    )

    async def states(group: list[Facts]) -> None:
        found = await asyncio.gather(
            *(read_state(rpc, f.intent, tag, f"presign:state:{f.pid}") for f in group)
        )
        for facts, (state, item) in zip(group, found, strict=True):
            facts.state = state
            read.state_ids[facts.pid] = item.id
            read.evidence.append(item)
            if state.is_nft:
                # approve(x, id) on an ERC-721 collection grants that token.
                facts.intent = facts.intent.model_copy(update={"grants": True})
                if facts not in granting:
                    granting.append(facts)

    async def run() -> None:
        if tx is None:
            return
        started = time.monotonic()
        read.simulation, evidence = await simulate(rpc, tx, decoded, tag)
        read.checks.append(
            CheckStep(
                name="simulation",
                permission_id="tx",
                status="error" if read.simulation.status == "unavailable" else "ok",
                duration_ms=_ms(started),
            )
        )
        if evidence:
            read.evidence.append(evidence)
        else:
            read.gaps.append(
                "The transaction could not be simulated, so only its decoded effects are checked."
            )

    async def names() -> None:
        if tokens := sent_tokens(decoded):
            read.tokens, evidence = await read_tokens(rpc, tokens, tag)
            read.evidence.append(evidence)

    await asyncio.gather(states(readable), run(), names())
    await value_trade(rpc, chain, decoded, read, tag)
    if read.simulation:
        extra = undeclared(read.simulation, decoded)
        room = MAX_INTENTS - len(items)
        if len(extra) > room:
            read.simulation = read.simulation.model_copy(update={"overflow": True})
        read.hidden = [
            Facts(pid=f"p{len(items) + i}", intent=intent) for i, intent in enumerate(extra[:room])
        ]
        granting += read.hidden
        await states(read.hidden)
    await investigate(tool_context(rpc, chain, granting, tag, block), granting, read)
    after = await rpc.call("eth_getBlockByNumber", [hex(block.number), False])
    if not after or after.get("hash") != block.hash:
        raise BlockMoved
    return read


async def value_trade(
    rpc: RpcClient, chain: Chain, decoded: Decoded, read: ChainRead, tag: Any
) -> None:
    """Price both sides of an exchange, when there is one, and say which tokens have no price."""
    given, got = exchanged(read.simulation)
    tokens = set(given) | set(got) if given and got else set()
    if decoded.swaps:
        found = trade_of(decoded, chain.chain_id)
        tokens |= set(found.sold) | found.bought
    if not tokens:
        return
    if chain.chain_id != 1:
        read.gaps.append(f"No prices are read on {chain.name}, so the rate isn't checked.")
        return
    prices, evidence = await read_prices(rpc, sorted(tokens), tag, read.block.timestamp)
    read.prices = prices
    read.evidence.append(evidence)
    if unpriced := sorted(tokens - set(prices.per_unit)):
        read.gaps.append(
            f"No price for {', '.join(short(t) for t in unpriced[:3])}, so the rate of this "
            "exchange isn't checked."
        )


def price_claim(prices: Prices, simulation: Simulation | None) -> CitedClaim:
    given, got = (prices.value(side) for side in exchanged(simulation))
    each = (f"{listed_name(t, 1)} at {dollars(v)}" for t, v in prices.whole.items())
    text = f"Chainlink's on-chain feeds price {', '.join(each)}."
    if given is not None and got is not None:
        text = (
            f"By Chainlink prices, you give about {dollars(given)} and get about {dollars(got)}, "
            "before gas."
        )
    return CitedClaim(id="prices", text=text, evidence_ids=("prices",))


def outflow_claim(
    index: int, flow: Outflow, chain: Chain, token: TokenInfo | None = None
) -> CitedClaim:
    what = {
        "native": f"{chain.native_symbol}",
        "token": f"token {short(flow.asset or '')}",
        "token_or_nft": f"token or NFT {short(flow.asset or '')}",
        "nft": f"NFTs of collection {short(flow.asset or '')}",
        "swap_output": "the swap's output",
        "position": "the new liquidity position NFT",
        "fee": "a share of the output",
        "listing": "",
    }[flow.kind]
    if flow.kind == "native" and flow.amount_raw is not None:
        what = amount(flow.amount_raw, 18, False) + f" {chain.native_symbol}"
    elif flow.amount_raw is not None and flow.kind in ("token", "token_or_nft"):
        label = safe_label(token.symbol) if token else None
        if token and token.decimals is not None and label:
            what = f"{amount(flow.amount_raw, token.decimals)} {label} ({short(flow.asset or '')})"
        else:
            what = f"{flow.amount_raw} base units of {what}"
    if flow.token_id is not None:
        what += f" (ID {flow.token_id})"
    return CitedClaim(
        id=f"o{index}",
        text=f"{flow.via} would send {what} to {short(flow.recipient or '')}, which is not "
        "the signer.",
        evidence_ids=("input", "presign:tokens") if token else ("input",),
    )


def change_text(change: AssetChange, chain: Chain) -> str:
    """One balance change in words. A token names itself, so its address always follows."""
    if change.kind == "native":
        return f"{amount(change.amount_raw, 18)} {chain.native_symbol}"
    where = short(change.asset or "")
    if change.kind == "nft":
        units = "" if change.amount_raw == "1" else f"{change.amount_raw} of "
        return f"{units}NFT #{(change.token_id or '')[:12]} of collection {where}"
    label = safe_label(change.symbol)
    text = f"{amount(change.amount_raw, change.decimals)} " + (
        f"{label} ({where})" if label else f"of token {where}"
    )
    return text + (" (all or nearly all of it)" if change.emptied else "")


def simulation_claim(result: Simulation, chain: Chain) -> CitedClaim:
    def listed(changes: list[AssetChange]) -> str:
        shown = ", ".join(change_text(c, chain) for c in changes[:6])
        return shown + (f" and {len(changes) - 6} more" if len(changes) > 6 else "")

    if result.status == "fails":
        text = "Simulated on the checked block, the transaction fails."
    elif result.status == "unstable":
        text = "Simulated on the checked block, the transaction could not be measured reliably."
    elif not result.changes:
        text = "Simulated on the checked block, the transaction changes none of your balances."
    else:
        parts = [f"you send {listed(result.losses)}"] if result.losses else []
        parts += [f"you receive {listed(result.gains)}"] if result.gains else []
        text = f"Simulated on the checked block: {' and '.join(parts)}, before gas."
    return CitedClaim(id="sim", text=text, evidence_ids=("simulation",))


def listing_claim(listing: Listing) -> CitedClaim:
    def items(group: tuple[ListingItem, ...]) -> str:
        names = {
            0: "native currency",
            1: "token",
            2: "NFT",
            3: "multi-token",
            4: "NFT",
            5: "multi-token",
        }
        return (
            ", ".join(
                f"{i.amount_raw} base units of {names[i.item_type]} {short(i.token)}"
                + (f" #{i.identifier}" if i.item_type >= 2 else "")
                for i in group
            )
            or "nothing"
        )

    others = len(listing.to_others)
    return CitedClaim(
        id="listing",
        text=f"Signing this Seaport order gives {items(listing.offer)} for "
        f"{items(listing.proceeds)} paid to the signer"
        + (f", plus {others} payment(s) to other addresses." if others else "."),
        evidence_ids=("input",),
    )


async def read_request(request: str, settings: Any, llm: Any) -> RequestReading:
    try:
        from app.presign.reader import read_request as model_read  # loads NOOA
    except ImportError:  # NOOA needs fcntl/SIGUSR2 (Linux or macOS)
        return RequestReading(
            author="baseline",
            expectation=baseline_reading(request),
            reason="Model reading needs Linux or macOS. Read with rules.",
        )
    return await model_read(request, settings, llm)


def request_claim(reading: RequestReading) -> CitedClaim:
    """The reading, in words built only from grounded values."""
    e = reading.expectation
    parts = [f"Your request was read as: {e.action.replace('_', ' ')}"]
    if e.amount:
        parts.append(f"{e.amount} {safe_label(e.asset) or ''}".rstrip())
    if e.recipients:
        parts.append("to " + ", ".join(short(a) for a in e.recipients))
    if e.avoid:
        parts.append("never to " + ", ".join(short(a) for a in e.avoid))
    if e.min_price:
        parts.append(f"for at least {e.min_price}")
    return CitedClaim(
        id="request",
        text=" ".join(parts) + f" (read by the {reading.author}).",
        evidence_ids=("request",),
    )


def executable(decoded: Decoded, payload: dict[str, Any]) -> TxInput | None:
    """The transaction to simulate, when the payload is one and its fields can be read."""
    if decoded.source != "transaction":
        return None
    try:
        tx = TxInput.model_validate(payload)
        bytes.fromhex(tx.data[2:])
        return tx if tx.wei >= 0 else None
    except ValueError:
        return None


async def check(
    chain: Chain,
    rpc: RpcClient,
    decoded: Decoded,
    payload: dict[str, Any],
    explain: bool = False,
    llm: Any = None,
    settings: Any = None,
    request: str | None = None,
    at: int | None = None,
    trust_request: bool = True,
) -> PresignReport:
    """Check a payload. With `request`, the user's own words are read (by a model when one
    is configured) and compared with the payload; see expectation.py for what that may do.
    `at` checks against that block instead of the latest one. Without `trust_request`, a
    request from someone who may not be the user can add reasons but never clears one."""
    started = time.monotonic()
    catalog = Catalog()
    submitted = json.dumps(payload, default=str)
    if len(submitted) > MAX_INPUT_EVIDENCE:
        submitted = json.dumps({"truncated": submitted[:MAX_INPUT_EVIDENCE]})
    evidence: list[Evidence] = [
        Evidence(
            id="input",
            source={
                "transaction": "transaction",
                "signature": "EIP-712 typed data",
                "message": "personal_sign message",
            }[decoded.source],
            description="The unsigned payload as submitted",
            data_json=submitted,
        )
    ]
    catalog.add(
        CitedClaim(
            id="input",
            text=(
                (
                    f"The message was read as: {decoded.function}."
                    if decoded.source == "message"
                    else f"The payload calls {decoded.function}."
                )
                if decoded.function
                else "The payload was not decoded as a known approval format."
            ),
            evidence_ids=("input",),
        )
    )
    items = [Facts(pid=f"p{i}", intent=intent) for i, intent in enumerate(decoded.intents)]
    checks: list[CheckStep] = []
    gaps: list[str] = []
    block: BlockRef | None = None
    state_ids: dict[str, str] = {}
    tokens: dict[str, TokenInfo] = {}
    simulation: Simulation | None = None
    hidden: list[Facts] = []
    prices: Prices | None = None
    tx = executable(decoded, payload)
    if tx is not None or any(f.intent.grants or f.intent.may_be_nft for f in items):
        try:
            async with asyncio.timeout(CHECK_TIMEOUT):
                read = await read_chain(rpc, chain, decoded, items, tx, at)
            block, checks, gaps, state_ids = read.block, read.checks, read.gaps, read.state_ids
            tokens, simulation, hidden = read.tokens, read.simulation, read.hidden
            prices = read.prices
            items += hidden
            evidence += read.evidence
            for claim in read.claims:
                catalog.add(claim)
        except (RpcError, ValueError, TypeError, KeyError, TimeoutError, BlockMoved) as exc:
            # Inconsistent or partial state is not evidence. Every granting intent becomes
            # unverifiable, which the rules turn into warn (or block on other grounds).
            gaps.append(
                "Chain state could not be read consistently"
                + (" (the block changed during reads)." if isinstance(exc, BlockMoved) else ".")
            )
            for facts in items:
                facts.state, facts.spender, facts.failed_tools = (
                    None,
                    SpenderFacts(),
                    ["spender_profile"],
                )
    for index, flow in enumerate(decoded.outflows):
        if flow.kind != "listing":
            catalog.add(outflow_claim(index, flow, chain, tokens.get(flow.asset or "")))
    if decoded.listing is not None:
        catalog.add(listing_claim(decoded.listing))
    if simulation is not None and simulation.status != "unavailable":
        catalog.add(simulation_claim(simulation, chain))
    if prices is not None and prices.per_unit:
        catalog.add(price_claim(prices, simulation))
    for facts in items:
        for claim in intent_claims(facts, "input", state_ids.get(facts.pid)):
            catalog.add(claim)
        if facts.state:
            gaps += [f"{facts.pid}: {e}" for e in facts.state.errors]
    for index, gap in enumerate(dict.fromkeys(gaps)):
        catalog.add(CitedClaim(id=f"gap:{index}", text=gap, evidence_ids=()))
    reading = request_check = None
    if request:
        reading = await read_request(request, settings, llm)
        evidence.append(
            Evidence(
                id="request",
                source="user request",
                description="The user's request as passed by the agent, and how it was read",
                data_json=json.dumps(
                    {"request": request[:1000], "reading": reading.model_dump(mode="json")}
                ),
            )
        )
        catalog.add(request_claim(reading))
        labels = tokens | {
            f.intent.token: TokenInfo(f.state.symbol, f.state.decimals) for f in items if f.state
        }
        request_check = compare(
            reading.expectation,
            decoded,
            [f.intent for f in items],
            request,
            labels,
            simulation,
            chain.chain_id,
        )
        if not trust_request:
            request_check = request_check.tighten_only()
    decision, reasons, omitted = evaluate(
        decoded,
        chain.chain_id,
        items,
        set(catalog.by_id()),
        block.timestamp if block else None,
        request_check,
        simulation,
        tuple(f.pid for f in hidden),
        prices,
    )
    for index, reason in enumerate(reasons):
        support = [catalog.by_id()[c] for c in reason.claim_ids if c in catalog.by_id()]
        catalog.add(
            CitedClaim(
                id=f"v{index}",
                text=reason.text,
                evidence_ids=tuple(dict.fromkeys(e for c in support for e in c.evidence_ids)),
            )
        )
    headline = (
        f"{decision.upper()}: {reasons[0].text}"
        if reasons
        else "ALLOW: no rule fired for this approval."
    )
    explanation = None
    if explain:
        try:
            from app.presign.explain import explain_verdict  # loads NOOA only when asked
        except ImportError:  # NOOA needs fcntl/SIGUSR2 (Linux or macOS)
            draft = baseline_explanation(catalog, len(reasons))
            explanation = Explanation(
                author="baseline",
                summary=expand(draft.summary, catalog),
                findings=expand(draft.findings, catalog),
                uncertainties=expand(draft.uncertainties, catalog),
                reason="Model explanations need Linux or macOS. Showing rule-based explanation.",
            )
        else:
            explanation = await explain_verdict(catalog, decision, len(reasons), settings, llm)
    return PresignReport(
        verdict=decision,
        headline=headline,
        chain=chain.slug,
        source=decoded.source,
        function=decoded.function,
        intents=tuple(f.intent for f in items),
        reasons=tuple(reasons),
        reasons_omitted=omitted,
        claims=tuple(catalog.claims),
        evidence=tuple(evidence),
        coverage_gaps=tuple(dict.fromkeys(gaps)),
        block=block,
        checks=tuple(checks),
        explanation=explanation,
        request=reading,
        simulation=simulation,
        duration_ms=_ms(started),
    )
