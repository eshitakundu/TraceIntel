"""Deterministic pre-sign verdict rules.

Each rule reads facts gathered by code (decoded payload, chain reads, spender tools)
and, when it fires, adds a reason with a severity and the claim IDs behind it. The
verdict is the most severe reason. A model never takes part: missing facts make a rule
fire as "could not verify", they never let a payload through.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from app.agents.catalog import short
from app.agents.tools import NFT_MARKETPLACES, SpenderFacts
from app.models.base import FrozenModel
from app.presign.intents import (
    APPROVAL_SIGNATURES,
    KEY_MESSAGE,
    Decoded,
    Intent,
    Listing,
    unlimited,
)
from app.presign.outflows import TRANSFERS
from app.presign.prices import Prices, exchanged
from app.presign.reads import State
from app.presign.simulation import ROUNDING, AssetChange, Simulation
from app.presign.swaps import Trade, trade
from app.presign.tokens import REGISTRY, WRAPPED, is_wrapped, recognised

Severity = Literal["allow", "warn", "block"]
RANK: dict[Severity, int] = {"allow": 0, "warn": 1, "block": 2}
LONG_LIVED_SECONDS = 30 * 24 * 3600
MAX_REASONS = 10


class Reason(FrozenModel):
    rule: str
    severity: Severity
    text: str
    permission_id: str | None = None
    claim_ids: tuple[str, ...] = ()


@dataclass
class Facts:
    """Everything the rules may look at for one intent."""

    pid: str
    intent: Intent
    state: State | None = None
    spender: SpenderFacts = field(default_factory=lambda: SpenderFacts())
    failed_tools: list[str] = field(default_factory=list)

    @property
    def effective_amount(self) -> int | None:
        """The allowance the spender would hold after signing."""
        amount = int(self.intent.amount_raw) if self.intent.amount_raw is not None else None
        if self.intent.mode != "increase" or amount is None:
            return amount
        if self.state is None or self.state.allowance is None:
            return None
        return self.state.allowance + amount

    @property
    def effective_unlimited(self) -> bool | None:
        if self.intent.kind == "nft_operator":
            return True
        amount = self.effective_amount
        return None if amount is None else unlimited(amount)

    @property
    def covers_balance(self) -> bool:
        """Whether the grant reaches everything the owner holds of the token now."""
        if self.effective_unlimited:
            return True
        amount, state = self.effective_amount, self.state
        return bool(state and state.balance and amount is not None and amount >= state.balance)


@dataclass
class RequestCheck:
    """The comparison's effect on the rules: extra reasons, and warnings it clears."""

    reasons: list[Reason] = field(default_factory=list)
    # Outflows to an address the user named, at no more than the amount they named.
    relaxed_outflows: set[int] = field(default_factory=set)
    listing_price_ok: bool = False
    # Swap outputs the user named by address, so an unlisted one needs no warning.
    output_ok: set[str] = field(default_factory=set)

    def tighten_only(self) -> "RequestCheck":
        """The same comparison when nobody vouches for the request: it clears nothing."""
        reasons = [
            r.model_copy(
                update={
                    "text": "This matches the request the agent passed on. TraceIntel cannot tell "
                    "whether those are your words: confirm the payment."
                }
            )
            if r.rule == "MATCHES_REQUEST"
            else r
            for r in self.reasons
        ]
        return RequestCheck(reasons=reasons)


def verdict(reasons: list[Reason]) -> Severity:
    return max((r.severity for r in reasons), key=RANK.__getitem__, default="allow")


def _date(timestamp: int) -> str:
    try:
        return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "never"


def listing_reasons(listing: Listing, price_ok: bool = False) -> list[Reason]:
    """A Seaport order is a sale: rules check the signer is paid, and paid more than others."""
    paid = {(i.token, i.item_type) for i in listing.proceeds if int(i.amount_raw) > 0}
    if not paid:
        return [
            Reason(
                rule="LISTING_FOR_NOTHING",
                severity="block",
                text="This order gives your items away: nothing in it pays you. Anyone could "
                "fill it and take them for free. This is a common NFT phishing signature.",
                claim_ids=("listing",),
            )
        ]
    for token, item_type in paid:
        mine = sum(
            int(i.amount_raw)
            for i in listing.proceeds
            if (i.token, i.item_type) == (token, item_type)
        )
        theirs = sum(
            int(i.amount_raw)
            for _, i in listing.to_others
            if (i.token, i.item_type) == (token, item_type)
        )
        if theirs > mine:
            return [
                Reason(
                    rule="LISTING_PAYS_OTHERS",
                    severity="block",
                    text="Most of what a buyer pays under this order goes to other addresses, "
                    "not to you. Fees and royalties are normally a small share.",
                    claim_ids=("listing",),
                )
            ]
    if price_ok:
        return [
            Reason(
                rule="LISTING",
                severity="allow",
                text="Signing this lists your items at no less than the price in your request.",
                claim_ids=("listing", "request"),
            )
        ]
    return [
        Reason(
            rule="LISTING",
            severity="warn",
            text="Signing this lists your items for sale at a fixed price; anyone can buy "
            f"them at that price until {_date(listing.end_time)}. Confirm the price.",
            claim_ids=("listing",),
        )
    ]


def outflow_reasons(decoded: Decoded, matched: set[int] | None = None) -> list[Reason]:
    """SENDS_ASSETS for every outflow, except those the user's request names (matched)."""
    reasons: list[Reason] = []
    # One small fee is an interface's; many small ones are a way to take a large one.
    small = sum(f.kind == "fee" for f in decoded.outflows) <= MAX_FEES
    for index, flow in enumerate(decoded.outflows):
        if flow.kind == "listing" or flow.recipient is None or index in (matched or set()):
            continue
        if flow.asset is not None and flow.recipient == flow.asset:
            reasons.append(
                Reason(
                    rule="SENT_TO_TOKEN_CONTRACT",
                    severity="warn",
                    text=f"Sends tokens to their own contract, {short(flow.recipient)}. Tokens "
                    "sent there are usually lost for good.",
                    claim_ids=(f"o{index}",),
                )
            )
        if flow.kind == "fee" and small:
            reasons.append(
                Reason(
                    rule="FEE",
                    severity="allow",
                    text=f"Pays a fee of at most 1% to {short(flow.recipient)}.",
                    claim_ids=(f"o{index}",),
                )
            )
            continue
        reasons.append(
            Reason(
                rule="SENDS_ASSETS",
                severity="warn",
                text=f"Sends assets to {short(flow.recipient)}, which is not the signer. "
                "TraceIntel cannot know who you meant to pay: confirm this address.",
                claim_ids=(f"o{index}",),
            )
        )
    return reasons


def payload_reasons(
    decoded: Decoded, chain_id: int, request: RequestCheck | None = None
) -> list[Reason]:
    reasons: list[Reason] = []
    if decoded.blind:
        reasons.append(
            Reason(
                rule="KEY_SIGNATURE" if decoded.function == KEY_MESSAGE else "BLIND_SIGNATURE",
                severity="block",
                text=f"Do not sign: {decoded.note}",
                claim_ids=("input",),
            )
        )
    elif decoded.status == "unrecognised":
        reasons.append(
            Reason(
                rule="UNRECOGNISED_PAYLOAD",
                severity="warn",
                text=f"Could not verify: {decoded.note}",
                claim_ids=("input",),
            )
        )
    elif decoded.status == "no_approval" and not any(f.kind != "fee" for f in decoded.outflows):
        reasons.append(
            Reason(
                rule="NOT_AN_APPROVAL",
                severity="allow",
                text=decoded.note,
                claim_ids=("input",),
            )
        )
    if decoded.wraps is not None and not is_wrapped(decoded.wraps, chain_id):
        reasons.append(
            Reason(
                rule="UNRECOGNISED_PAYLOAD",
                severity="warn",
                text=f"Could not verify: {short(decoded.wraps)} is a wrapped token on another "
                "chain. On this one it may be any contract, or none.",
                claim_ids=("input",),
            )
        )
    if decoded.domain_chain_id is not None and decoded.domain_chain_id != chain_id:
        reasons.append(
            Reason(
                rule="WRONG_CHAIN",
                severity="block",
                text=f"The signature is for chain {decoded.domain_chain_id}, but the check "
                f"was asked about chain {chain_id}. Signing for a chain you did not intend "
                "is a common phishing pattern.",
                claim_ids=("input",),
            )
        )
    if decoded.listing is not None:
        reasons += listing_reasons(decoded.listing, bool(request and request.listing_price_ok))
    reasons += outflow_reasons(decoded, request.relaxed_outflows if request else None)
    if request is not None:
        reasons += request.reasons
    if decoded.partial:
        reasons.append(
            Reason(
                rule="UNRECOGNISED_PAYLOAD",
                severity="warn",
                text=f"Could not verify part of the payload: {decoded.note}",
                claim_ids=("input",),
            )
        )
    if decoded.truncated:
        reasons.append(
            Reason(
                rule="COULD_NOT_VERIFY",
                severity="warn",
                text="Could not verify: the payload grants or sends more than is checked.",
                claim_ids=("input",),
            )
        )
    return reasons


# Payloads whose whole effect is what decoding says, so running one must match it exactly.
PLAIN_CALLS = frozenset(TRANSFERS) | APPROVAL_SIGNATURES
MAX_FEES = 2


# Per cent of what is given. Real trades lose a few per cent to fees, slippage and lagging feeds.
BAD_RATE = 90
RUINOUS_RATE = 50
LOW_MINIMUM = 80
# The largest share of a transfer that a token may divert and still be called a fee.
MAX_TRANSFER_FEE = 10


def trade_of(decoded: Decoded, chain_id: int) -> Trade:
    wrapped = REGISTRY.get(chain_id, {}).get(WRAPPED.get(chain_id, ""))
    return trade(decoded.swaps, decoded.exits, wrapped)


def trade_reasons(
    decoded: Decoded, chain_id: int, simulation: Simulation | None, named: set[str]
) -> list[Reason]:
    """What a swap gives the signer. Paying yourself is not enough: the token received can be
    worthless, the least accepted can be nothing, or the output can be left for others."""
    if not decoded.swaps:
        return []
    result = trade_of(decoded, chain_id)
    reasons: list[Reason] = []

    def warn(rule: str, text: str) -> None:
        reasons.append(Reason(rule=rule, severity="warn", text=text, claim_ids=("input",)))

    if any(s.position for s in decoded.swaps):
        warn(
            "ADDS_LIQUIDITY",
            "This puts tokens into a liquidity pool. If someone else chose the pool's price or "
            "its hook contract, they can take most of what you put in, and TraceIntel checks "
            "neither. Confirm the pool, its price and its hook.",
        )
    unlisted = sorted(t for t in result.bought if not recognised(t, chain_id) and t not in named)
    if result.unreadable:
        warn("UNKNOWN_OUTPUT_TOKEN", "Could not read which token this swap gives you.")
    if unlisted:
        warn(
            "UNKNOWN_OUTPUT_TOKEN",
            f"This buys {', '.join(short(t) for t in unlisted[:3])}, which is not on "
            "TraceIntel's short list of well-known tokens. Anyone can create a worthless token "
            "with a familiar name: check this address.",
        )
    if result.left_behind:
        warn(
            "OUTPUT_LEFT_BEHIND",
            "This swap leaves its output in the router, where anyone can take it.",
        )
    if result.unprotected:
        warn(
            "NO_MINIMUM_OUTPUT",
            "This swap accepts any amount in return, even nothing. A minimum protects you from "
            "a bad price or a manipulated pool.",
        )
    elif simulation is not None and simulation.status == "ok":
        received = {
            "0x" + "00" * 20 if c.kind == "native" else c.asset: int(c.amount_raw)
            for c in simulation.gains
            if c.kind != "nft"
        }
        for token, least in result.minimum.items():
            if least is not None and least * 2 < received.get(token, 0):
                warn(
                    "NO_MINIMUM_OUTPUT",
                    "The least this swap accepts is under half of what it gives when simulated, "
                    "so it barely protects you from a bad price.",
                )
                break
    return reasons


def price_reasons(
    decoded: Decoded,
    chain_id: int,
    simulation: Simulation | None,
    prices: Prices | None,
    named: frozenset[str] | set[str] = frozenset(),
) -> list[Reason]:
    """A trade at a bad rate, by Chainlink prices, or a swap whose rate could not be checked."""
    prices = prices or Prices()
    reasons: list[Reason] = []
    given, got = (prices.value(side) for side in exchanged(simulation))
    # What goes to someone else on purpose is not part of the rate, and has its own reason.
    # Native currency sent along with a call that can't be read is part of it.
    aside = {"fee"} if decoded.status != "unrecognised" else {"fee", "native"}
    whole = all(f.kind in aside for f in decoded.outflows)
    measured = bool(given) and got is not None and whole
    if given and got is not None and whole and got * 100 < given * BAD_RATE:
        reasons.append(
            Reason(
                rule="BAD_RATE",
                severity="block" if decoded.swaps and got * 100 < given * RUINOUS_RATE else "warn",
                text=f"Simulated now, you give about {dollars(given)} and get about "
                f"{dollars(got)} back, by Chainlink prices.",
                claim_ids=("sim", "prices"),
            )
        )
    if decoded.swaps:
        result = trade_of(decoded, chain_id)
        most = {t: a for t, a in result.sold.items() if a is not None}
        least = {t: a for t, a in result.minimum.items() if a is not None}
        known = len(most) == len(result.sold) and set(least) == result.bought
        sold = prices.value(most) if known and not result.unreadable else None
        floor = prices.value(least)
        # A minimum of zero has its own reason.
        if sold and floor and floor * 100 < sold * LOW_MINIMUM:
            reasons.append(
                Reason(
                    rule="LOW_MINIMUM_OUTPUT",
                    severity="warn",
                    text=f"This swap can sell about {dollars(sold)} and accepts as little as "
                    f"{dollars(floor)} in return, by Chainlink prices.",
                    claim_ids=("input", "prices"),
                )
            )
        # Either what it returned when simulated or the least it accepts shows the rate. A token
        # that isn't listed never has a price, and has its own reason.
        listed = all(recognised(t, chain_id) or t in named for t in result.bought)
        traded = any(not s.position for s in decoded.swaps)
        if traded and listed and not result.unreadable and not measured and not (sold and floor):
            reasons.append(
                Reason(
                    rule="RATE_NOT_CHECKED",
                    severity="warn",
                    text="Could not verify the rate of this swap: there was no price for a token "
                    "in it, or it could not be simulated. It may return far less than it takes.",
                    claim_ids=("input",),
                )
            )
    return reasons


def dollars(value: float) -> str:
    return "under $0.01" if value < 0.01 else f"${value:,.2f}"


def is_plain(decoded: Decoded) -> bool:
    return decoded.status != "unrecognised" and (
        decoded.function is None or decoded.function in PLAIN_CALLS
    )


def undeclared_losses(decoded: Decoded, simulation: Simulation) -> list[AssetChange]:
    """Measured losses that decoding does not account for: an asset it did not report, more
    of it than it reported, or a recipient it did not name."""
    found = []
    for loss in simulation.losses:
        flows = [
            f
            for f in decoded.outflows
            if f.kind not in ("fee", "listing", "swap_output", "position") and f.asset == loss.asset
        ]
        amounts = [1 if f.kind == "nft" and f.amount_raw is None else f.amount_raw for f in flows]
        total = None if None in amounts else sum(int(a) for a in amounts if a is not None)
        if (
            not flows
            or (
                loss.kind != "nft"
                and total is not None
                and int(loss.amount_raw) > total + (ROUNDING if loss.kind == "token" else 0)
            )
            or not _reaches(loss, {f.recipient for f in flows if f.recipient}, simulation)
        ):
            found.append(loss)
    return found


def _reaches(loss: AssetChange, payees: set[str], simulation: Simulation) -> bool:
    """Whether what left went to the decoded recipients. A token may keep a small fee for
    itself or burn it: the total is still bounded by what the calldata says."""
    if set(loss.recipients) <= payees:
        return True
    paid = simulation.paid.get(loss.asset or "", {})
    total = sum(paid.values())
    diverted = sum(v for to, v in paid.items() if to not in payees)
    return loss.kind == "token" and diverted * 100 <= total * MAX_TRANSFER_FEE and total > 0


def simulation_reasons(
    decoded: Decoded, simulation: Simulation | None, hidden: tuple[str, ...] = ()
) -> list[Reason]:
    """Reasons from executing the transaction. They only ever tighten the verdict: a
    contract can detect a simulation, so a clean one is never a reason to allow."""
    if simulation is None or simulation.status == "unavailable":
        return []
    cited = ("sim",)
    if simulation.status == "fails":
        return [
            Reason(
                rule="WOULD_FAIL",
                severity="warn",
                text="Simulated now, this transaction fails: "
                + (
                    "the signer does not hold the amount it sends."
                    if simulation.insufficient_funds
                    else "it reverts. Signing it would cost gas and do nothing, and what it "
                    "does when it succeeds could not be measured."
                ),
                claim_ids=cited,
            )
        ]
    if simulation.status == "unstable":
        return [
            Reason(
                rule="COULD_NOT_VERIFY",
                severity="warn",
                text="Could not verify what this transaction does: it ran once when simulated, "
                "but its effects could not be measured or were not the same a second time.",
                claim_ids=cited,
            )
        ]
    reasons: list[Reason] = []
    for pid in hidden:
        reasons.append(
            Reason(
                rule="HIDDEN_GRANT",
                severity="warn",
                text="When simulated, this transaction creates a token permission that its "
                "calldata does not show.",
                permission_id=pid,
                claim_ids=(pid, "sim"),
            )
        )
    declared = {(i.token, i.spender) for i in decoded.intents}
    for grant in simulation.nft_approvals:
        if (grant.token, grant.spender) not in declared:
            reasons.append(
                Reason(
                    rule="HIDDEN_GRANT",
                    severity="warn",
                    text=f"When simulated, this transaction lets {short(grant.spender)} take one "
                    f"of your NFTs from collection {short(grant.token)}.",
                    claim_ids=cited,
                )
            )
    losses = undeclared_losses(decoded, simulation)
    # A swap paid out to someone else is reported as an outflow already.
    paid_out = any(f.kind in ("swap_output", "position") for f in decoded.outflows)
    if losses and is_plain(decoded):
        reasons.append(
            Reason(
                rule="NOT_AS_DECODED",
                severity="warn",
                text="When simulated, this transaction takes assets, or sends them to someone, "
                "that its calldata does not show.",
                claim_ids=cited,
            )
        )
    elif losses and not simulation.gains and not (paid_out and decoded.status != "unrecognised"):
        emptied = {c.asset for c in losses if c.emptied}
        if len(emptied) > 1:
            reasons.append(
                Reason(
                    rule="DRAINS_WALLET",
                    severity="block",
                    text=f"When simulated, this transaction takes all or nearly all you hold of "
                    f"{len(emptied)} assets and gives nothing back. That is what a wallet "
                    "drainer does.",
                    claim_ids=cited,
                )
            )
        else:
            reasons.append(
                Reason(
                    rule="NOTHING_IN_RETURN",
                    severity="warn",
                    text="When simulated, assets leave your wallet and nothing comes back in "
                    "the same transaction. Deposits and bridges do this, and so does theft: "
                    "confirm it is what you expect.",
                    claim_ids=cited,
                )
            )
    if simulation.left_in_router:
        reasons.append(
            Reason(
                rule="OUTPUT_LEFT_BEHIND",
                severity="warn",
                text="When simulated, this transaction leaves assets in a router, where anyone "
                "can take them.",
                claim_ids=cited,
            )
        )
    if simulation.overflow:
        reasons.append(
            Reason(
                rule="TOO_MUCH_TO_CHECK",
                severity="block",
                text="When simulated, this transaction sends more assets or grants more "
                "permissions than can be measured. Flooding a check is a way to hide a theft.",
                claim_ids=cited,
            )
        )
    if simulation.truncated:
        reasons.append(
            Reason(
                rule="COULD_NOT_VERIFY",
                severity="warn",
                text="Could not verify every balance: the simulated transaction touches more "
                "assets or permissions than are measured, or one that does not report them.",
                claim_ids=cited,
            )
        )
    return reasons


def intent_reasons(facts: Facts, claims: set[str], block_timestamp: int | None) -> list[Reason]:
    pid, intent, state = facts.pid, facts.intent, facts.state
    spender = short(intent.spender)

    def cite(*suffixes: str) -> tuple[str, ...]:
        ids = [pid] + [f"{pid}:{s}" for s in suffixes]
        return tuple(i for i in ids if i in claims)

    def reason(rule: str, severity: Severity, text: str, *suffixes: str) -> Reason:
        return Reason(
            rule=rule,
            severity=severity,
            text=text,
            permission_id=pid,
            claim_ids=cite(*suffixes),
        )

    if intent.may_be_nft and (state is None or state.allowance is None):
        return [
            reason(
                "COULD_NOT_VERIFY",
                "warn",
                f"Could not verify that this is a revoke: on an NFT collection, the same call "
                f"gives {spender} token #0.",
            )
        ]
    if not intent.grants:
        return [
            reason(
                "REDUCES_EXPOSURE",
                "allow",
                f"This lowers or removes {spender}'s permission; it grants nothing new.",
            )
        ]
    reasons: list[Reason] = []
    gaps: list[str] = []
    if state is None:
        gaps.append("chain state")
    else:
        if state.target_has_code is False:
            gaps.append(f"target {short(intent.target)} has no contract code")
        gaps += state.unverified
    if intent.mode == "increase" and facts.effective_amount is None:
        gaps.append("the current allowance, so the new total is unknown")
    if "spender_profile" in facts.failed_tools or "kind" not in facts.spender:
        gaps.append("the spender's code")
    if gaps:
        reasons.append(
            reason(
                "COULD_NOT_VERIFY",
                "warn",
                "Could not verify " + "; ".join(dict.fromkeys(gaps)) + ".",
                "target",
            )
        )

    profile = facts.spender
    kind = profile.get("kind")
    known = profile.get("known")
    proxy = bool(profile.get("proxy"))
    control = profile.get("control")
    wide = facts.effective_unlimited
    unknown_contract = kind == "contract" and not known
    if kind in ("eoa", "delegated"):
        reasons.append(
            reason(
                "SPENDER_IS_KEY",
                "block",
                f"Spender {spender} is a private-key account, not a contract: whoever holds "
                "the key could move the tokens at any time.",
                "spender",
            )
        )
    if unknown_contract and profile.get("age") == "new":
        days = profile.get("age_days")
        age = f"{days:g} days ago" if days is not None else "recently"
        if facts.covers_balance or intent.kind == "nft_operator":
            reasons.append(
                reason(
                    "NEW_UNKNOWN_SPENDER",
                    "block",
                    f"Spender {spender} is a contract deployed {age} that TraceIntel does not "
                    "recognise, and this grant covers everything you hold of the token. "
                    "Wallet drainers use freshly deployed contracts like this.",
                    "age",
                    "known",
                    "reach",
                )
            )
        else:
            reasons.append(
                reason(
                    "NEW_SPENDER",
                    "warn",
                    f"Spender {spender} is a contract deployed {age} that TraceIntel does not "
                    "recognise.",
                    "age",
                    "known",
                )
            )
    if (
        intent.kind == "nft_operator"
        and kind is not None
        and intent.spender not in NFT_MARKETPLACES
    ):
        reasons.append(
            reason(
                "NFT_OPERATOR_UNKNOWN",
                "block",
                f"This hands {spender} every NFT in the collection, now and later, and it is "
                "not a recognised marketplace contract.",
                "spender",
                "known",
            )
        )
    if proxy and wide and control == "single_key":
        reasons.append(
            reason(
                "UNLIMITED_TO_SINGLE_KEY_PROXY",
                "block",
                f"An unlimited grant to {spender}, an upgradeable proxy whose upgrades one key "
                "controls: that key could swap in new logic and take everything approved.",
                "control",
                "spender",
            )
        )
    elif proxy and control != "contract":
        reasons.append(
            reason(
                "UPGRADEABLE_SPENDER",
                "warn",
                f"Spender {spender} is upgradeable and its upgrade authority is "
                + ("a single key." if control == "single_key" else "not determined."),
                "control",
                "spender",
            )
        )
    if unknown_contract and not proxy and profile.get("owner_control") == "single_key":
        reasons.append(
            reason(
                "OWNED_BY_KEY",
                "warn",
                f"Spender {spender} cannot be upgraded, but one key owns it, and owner-only "
                "code may be able to move what you approve.",
                "owner",
            )
        )
    if unknown_contract and not proxy and profile.get("delegatecall"):
        reasons.append(
            reason(
                "MAY_RUN_OTHER_CODE",
                "warn",
                f"Spender {spender} can DELEGATECALL, so its behaviour may come from code "
                "TraceIntel did not inspect.",
                "spender",
            )
        )
    if intent.kind != "nft_operator" and kind is not None and not known:
        reasons.append(
            reason(
                "UNKNOWN_SPENDER",
                "warn",
                f"Spender {spender} is not a recognised protocol contract. Confirm it is the "
                "contract you meant to use.",
                "known",
            )
        )
    if intent.kind != "nft_operator" and wide:
        # Unlimited approvals to published protocol contracts are how most apps work; the
        # advice stays, but it is not a warning. To anyone else it is.
        reasons.append(
            reason(
                "UNLIMITED_AMOUNT",
                "allow" if known else "warn",
                (
                    f"The grant to {spender} is unlimited, but {spender} is a published "
                    "protocol contract, so that alone is not a warning. A finite amount "
                    "still caps what a future bug could take."
                )
                if known
                else f"The grant to {spender} is unlimited. A finite amount covers a single trade.",
                "reach",
                "known",
            )
        )
    if (
        intent.kind in ("permit2_approve", "permit2_permit")
        and intent.expiration
        and block_timestamp is not None
        and intent.expiration - block_timestamp > LONG_LIVED_SECONDS
    ):
        reasons.append(
            reason(
                "LONG_LIVED",
                "warn",
                f"The Permit2 grant to {spender} stays valid for more than 30 days.",
            )
        )
    return reasons


def evaluate(
    decoded: Decoded,
    chain_id: int,
    items: list[Facts],
    claims: set[str],
    block_timestamp: int | None,
    request: RequestCheck | None = None,
    simulation: Simulation | None = None,
    hidden: tuple[str, ...] = (),
    prices: Prices | None = None,
) -> tuple[Severity, list[Reason], int]:
    """The verdict, the reasons to show, and how many more there were."""
    reasons = payload_reasons(decoded, chain_id, request)
    reasons += trade_reasons(decoded, chain_id, simulation, request.output_ok if request else set())
    reasons += price_reasons(
        decoded, chain_id, simulation, prices, request.output_ok if request else frozenset()
    )
    reasons += simulation_reasons(decoded, simulation, hidden)
    for facts in items:
        reasons += intent_reasons(facts, claims, block_timestamp)
    # Most severe first; then keep the order the rules were written in.
    ordered = sorted(reasons, key=lambda r: -RANK[r.severity])[:MAX_REASONS]
    return verdict(reasons), ordered, len(reasons) - len(ordered)
