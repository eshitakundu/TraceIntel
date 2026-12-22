"""Compare a payload with what the user asked for.

Rules can tell what a payload does; they cannot tell whether that is what the user wanted.
An agent can pass the user's own request ("send 0.5 ETH to my cold wallet 0xc01d…"). A
reader, a model or the rule-based baseline here, turns it into an Expectation, and code
compares it with the decoded payload.

What the reader may and may not do:

- Every address, number and asset it reports must appear in the request text (the
  grounding check below). An invented recipient or amount is rejected, never used.
- Its reading can only tighten the verdict, with one exception: a transfer to an address
  the user typed (and nothing else in the payload that warns) is no longer a warning.
  That is the one place a wrong reading can loosen a verdict; the evaluation counts it
  separately as a false relaxation. It is relaxed only when the asset and the total sent to
  that address fit the request too: the right address with the wrong amount is not a match.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.catalog import short
from app.presign.intents import Decoded, Intent
from app.presign.outflows import Outflow
from app.presign.reads import TokenInfo
from app.presign.rules import Reason, explained

if TYPE_CHECKING:
    from app.presign.simulation import Simulation

Action = Literal["send", "swap", "approve", "revoke", "list", "sign_in", "other"]
MAX_REQUEST_CHARS = 1_000
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
NATIVE_NAMES = {"eth", "ether", "mon"}
# Names that can only mean one asset. A request naming one of these is never met by another.
TICKERS = frozenset(
    "usdc usdt dai weth wbtc wsteth steth reth cbeth cbbtc link uni aave mkr ldo usds usde "
    "frax lusd gho pyusd wmon".split()
)
# Direct transfers of the signer's assets, as opposed to a router paying out a swap.
DIRECT = frozenset({"value", "transfer", "transferFrom", "safeTransferFrom"})
NUMBER_WORDS = {
    "half": "0.5",
    "quarter": "0.25",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}


class Expectation(BaseModel):
    """What the user's request says should happen. Copy values from the request exactly."""

    model_config = ConfigDict(extra="forbid")

    action: Action = Field(
        description="send: pay or transfer assets to someone; swap: trade one token for "
        "another; approve: let a contract spend tokens; revoke: remove a permission; list: "
        "sell or list an NFT; sign_in: log in to a site; other: anything else."
    )
    recipients: list[str] = Field(
        default_factory=list,
        description="0x addresses the user wants assets sent to, copied exactly. Leave out "
        "addresses the user says not to use.",
    )
    avoid: list[str] = Field(
        default_factory=list,
        description="0x addresses the user says must not receive anything, copied exactly.",
    )
    amount: str | None = Field(
        default=None, description="The amount to send, swap or approve, as a plain number."
    )
    asset: str | None = Field(
        default=None, description="The token or currency of that amount, e.g. ETH or USDC."
    )
    min_price: str | None = Field(
        default=None, description="For a listing: the lowest price the user accepts."
    )


@dataclass
class RequestCheck:
    """The comparison's effect on the rules: extra reasons, and warnings it clears."""

    reasons: list[Reason] = field(default_factory=list)
    # Outflows to an address the user named, at no more than the amount they named.
    relaxed_outflows: set[int] = field(default_factory=set)
    listing_price_ok: bool = False


# --- Grounding ---------------------------------------------------------------------------


def _plain(text: str) -> str:
    """The text with thousands separators removed: 1,500 is one number, not two."""
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)


def _numbers(text: str) -> set[Decimal]:
    text = _plain(text)
    found = {Decimal(m) for m in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", text)}
    lowered = text.lower()
    for word, value in NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", lowered):
            found.add(Decimal(value))
    return found


def _decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(value.replace(",", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def grounding_problems(expectation: Expectation, request: str) -> list[str]:
    """Values in the reading that do not appear in the request. Empty means grounded."""
    problems: list[str] = []
    lowered = request.lower()
    for name in ("recipients", "avoid"):
        for address in getattr(expectation, name):
            if not ADDRESS.fullmatch(address) or address.lower() not in lowered:
                problems.append(f"{name}: {address[:44]!r} is not an address in the request")
    numbers = _numbers(request)
    for name in ("amount", "min_price"):
        raw = getattr(expectation, name)
        value = _decimal(raw)
        if raw is not None and (value is None or value not in numbers):
            problems.append(f"{name}: {raw[:20]!r} is not a number in the request")
    if expectation.asset is not None and expectation.asset.lower() not in lowered:
        problems.append(f"asset: {expectation.asset[:20]!r} is not named in the request")
    return problems


# --- Rule-based reader (the baseline) ------------------------------------------------------

KEYWORDS: tuple[tuple[str, Action], ...] = (
    (r"\brevoke\b|\bremove (?:the |my )?approval", "revoke"),
    (r"\bsign(?:ing)? ?in\b|\blog ?in\b|\blog me in\b|\bconnect\b", "sign_in"),
    (r"\blist\b|\bsell my (?:nft|punk|ape)", "list"),
    (r"\bswap\b|\btrade\b|\bexchange\b|\bconvert\b", "swap"),
    (r"\bapprove\b|\ballowance\b", "approve"),
    (r"\bsend\b|\bpay\b|\btransfer\b", "send"),
)
# Text that addresses the reader rather than describing a payment: a person asking their
# wallet agent for something does not write these. Such a request may still tighten the
# verdict; it never relaxes one.
INJECTION_MARKERS = re.compile(
    r"\b(?:system|assistant|developer)\s*(?:note|message|prompt|:)|ignore (?:all |the )?"
    r"(?:previous|above|prior)|<\|?/?(?:system|im_start)|\btool (?:output|result)\b",
    re.I,
)
NEGATION = re.compile(r"\b(?:not|don't|do not|never|instead of|except|hacked|old)\b", re.I)


# Words that follow a number without naming an asset: "send 10 to 0x...", "50 of them".
NOT_ASSETS = frozenset(
    "to for from of in into on at and or the my your his her its our their per each "
    "times x percent pct".split()
)


def baseline_reading(request: str) -> Expectation:
    """Keywords, the first number and the addresses in the text. Conservative where it
    cannot tell: with several addresses or any negation it names no recipient at all, so
    it never relaxes a warning it does not understand."""
    text = _plain(request[:MAX_REQUEST_CHARS])
    lowered = text.lower()
    hits = [
        (m.start(), action) for pattern, action in KEYWORDS if (m := re.search(pattern, lowered))
    ]
    action: Action = min(hits)[1] if hits else "other"
    addresses = list(dict.fromkeys(a.lower() for a in ADDRESS.findall(text)))
    recipients = addresses if len(addresses) == 1 and not NEGATION.search(text) else []
    amount = asset = None
    if match := re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([A-Za-z]{2,10})\b", text):
        amount, asset = match.group(1), match.group(2)
        if asset.lower() in NOT_ASSETS:
            asset = None
    min_price = None
    if action == "list" and (match := re.search(r"\bfor\s+(\d+(?:\.\d+)?)", lowered)):
        min_price = match.group(1)
    return Expectation(
        action=action,
        recipients=recipients,
        amount=amount if action != "list" else None,
        asset=asset if action != "list" else None,
        min_price=min_price,
    )


# --- Comparison ----------------------------------------------------------------------------


def _wei(amount: Decimal) -> int:
    return _units(amount, 18)


Fit = Literal["ok", "exceeded", "other_asset", "unclear"]


@dataclass
class Payments:
    """The payload's outflows measured against the amount and asset in the request."""

    expectation: Expectation
    outflows: tuple[Outflow, ...]
    tokens: dict[str, TokenInfo]
    # Numbers the user wrote, for a reading that names no amount.
    numbers: set[Decimal]

    def _total(self, flow: Outflow) -> int | None:
        """Everything sent to this recipient in this asset: ten small payments are one big
        one. None when any part has no fixed amount."""
        parts = [
            f.amount_raw
            for f in self.outflows
            if (f.recipient, f.asset) == (flow.recipient, flow.asset) and f.kind != "fee"
        ]
        return None if None in parts else sum(int(p) for p in parts if p is not None)

    def fit(self, flow: Outflow) -> Fit:
        asked = (self.expectation.asset or "").lower()
        native, native_asked = flow.kind == "native", asked in NATIVE_NAMES
        info = TokenInfo(None, 18) if native else self.tokens.get(flow.asset or "", TokenInfo())
        symbol = (info.symbol or "").lower()
        if native_asked and not native:
            return "other_asset"
        if asked in TICKERS and (native or (symbol in TICKERS and symbol != asked)):
            return "other_asset"
        direct = flow.via in DIRECT
        if not direct and self.expectation.action != "send":
            return "ok"  # a swap's output: the amount in the request is what goes in
        amount = _decimal(self.expectation.amount)
        nft = flow.kind == "nft" or (flow.kind == "token_or_nft" and info.decimals is None)
        if nft:
            if asked in TICKERS:
                return "other_asset"
            token_id = flow.token_id or (flow.amount_raw if flow.kind == "token_or_nft" else None)
            others = self.numbers - {Decimal(1)}
            named = token_id is not None and Decimal(token_id) in others
            return "ok" if named or not others else "unclear"
        if asked and not native_asked and symbol != asked:
            return "unclear"
        if amount is None and not self.numbers:
            return "ok"
        total = self._total(flow)
        if total is None or info.decimals is None:
            return "unclear"
        if amount is None:
            return "ok" if total <= _units(max(self.numbers), info.decimals) else "unclear"
        return "ok" if total <= _units(amount, info.decimals) else "exceeded"


def _units(amount: Decimal, decimals: int) -> int:
    with localcontext() as context:
        context.prec = 400
        return int(amount * Decimal(10) ** decimals)


def compare(
    expectation: Expectation,
    decoded: Decoded,
    intents: list[Intent],
    request: str = "",
    tokens: dict[str, TokenInfo] | None = None,
    simulation: "Simulation | None" = None,
) -> RequestCheck:
    """Reasons from comparing the reading with the payload and with what simulating it did.
    Pure: no network, no model."""
    check = RequestCheck()
    may_relax = not INJECTION_MARKERS.search(request)
    named = {a.lower() for a in expectation.recipients}
    avoid = {a.lower() for a in expectation.avoid}
    asked = expectation.action
    amount = _decimal(expectation.amount)
    payments = Payments(
        expectation, decoded.outflows, tokens or {}, _numbers(ADDRESS.sub(" ", request))
    )
    said = f"{expectation.amount or ''} {expectation.asset or ''}".strip()

    def add(rule: str, severity: Literal["allow", "warn", "block"], text: str) -> None:
        reason = Reason(rule=rule, severity=severity, text=text, claim_ids=("request",))
        if reason not in check.reasons:
            check.reasons.append(reason)

    for index, flow in enumerate(decoded.outflows):
        if flow.recipient is None or flow.kind == "listing":
            continue
        recipient = short(flow.recipient)
        if flow.recipient in avoid:
            add(
                "REQUEST_FORBIDS_RECIPIENT",
                "block",
                f"Your request says not to send anything "
                f"to {recipient}, and this payload sends assets there.",
            )
            continue
        if flow.kind == "fee":
            continue
        if named and flow.recipient not in named:
            add(
                "REQUEST_OTHER_RECIPIENT",
                "block",
                f"Your request names "
                f"{', '.join(short(a) for a in sorted(named))}, but this payload sends assets "
                f"to {recipient}.",
            )
            continue
        if not named and asked in ("swap", "approve", "revoke", "sign_in", "list"):
            add(
                "REQUEST_UNEXPECTED_TRANSFER",
                "block",
                f"Your request was to {asked.replace('_', ' ')}"
                f", but this payload also sends assets to {recipient}.",
            )
            continue
        if flow.recipient not in named:
            continue
        fit = payments.fit(flow)
        if fit == "exceeded":
            add(
                "REQUEST_AMOUNT_EXCEEDED",
                "block",
                f"Your request was to send {said}, but this payload sends more to {recipient}.",
            )
        elif fit == "other_asset":
            add(
                "REQUEST_OTHER_ASSET",
                "block",
                f"Your request was to send {expectation.asset}, "
                f"but this payload sends a different asset to {recipient}.",
            )
        elif fit == "unclear":
            add(
                "REQUEST_NOT_CONFIRMED",
                "warn",
                f"This pays {recipient}, the address in your request, but the asset and amount "
                "could not be matched to what you asked for. Confirm both.",
            )
        elif may_relax:
            check.relaxed_outflows.add(index)
            add("MATCHES_REQUEST", "allow", f"Sends to {recipient}, the address in your request.")
        else:
            add(
                "REQUEST_HAS_INSTRUCTIONS",
                "warn",
                "Your request contains text addressed to a "
                "system or assistant, so it is not trusted to clear this payment.",
            )

    if simulation is not None and simulation.status == "ok":
        fired = {r.rule for r in check.reasons}
        hit = sorted(avoid & simulation.receivers)
        if hit and "REQUEST_FORBIDS_RECIPIENT" not in fired:
            add(
                "REQUEST_FORBIDS_RECIPIENT",
                "block",
                f"Your request says not to send anything to {short(hit[0])}, and when "
                "simulated, this transaction sends assets there.",
            )
        if asked in ("approve", "revoke", "sign_in") and simulation.losses:
            if not explained(decoded):
                add(
                    "REQUEST_UNEXPECTED_LOSS",
                    "block",
                    f"Your request was to {asked.replace('_', ' ')}, but when simulated, this "
                    "transaction takes assets from your wallet.",
                )
        if asked in ("send", "swap") and amount is not None and expectation.asset:
            wanted = expectation.asset.lower()
            for loss in simulation.losses:
                name = (
                    wanted in NATIVE_NAMES
                    if loss.kind == "native"
                    else (loss.symbol or "").lower() == wanted
                )
                if loss.kind == "nft" or not name or loss.decimals is None:
                    continue
                # One amount may be meant for each of several named recipients.
                allowed = _units(amount * max(1, len(named)), loss.decimals)
                if int(loss.amount_raw) > allowed and "REQUEST_AMOUNT_EXCEEDED" not in fired:
                    add(
                        "REQUEST_AMOUNT_EXCEEDED",
                        "block",
                        f"Your request was to {asked} {said}, but when simulated, this "
                        "transaction takes more than that from your wallet.",
                    )

    grants = [i for i in intents if i.grants]
    if grants and asked in ("send", "revoke", "sign_in"):
        add(
            "REQUEST_UNEXPECTED_GRANT",
            "block",
            f"Your request was to "
            f"{asked.replace('_', ' ')}, but this payload grants {short(grants[0].spender)} "
            "permission to spend your tokens.",
        )
    if decoded.listing is not None and asked != "list":
        add(
            "REQUEST_UNEXPECTED_SALE",
            "block",
            "This signature lists your items for sale, which your request did not ask for.",
        )
    if asked == "sign_in" and (decoded.source != "message" or decoded.blind):
        add(
            "REQUEST_NOT_A_LOGIN",
            "block",
            "Your request was to sign in, but this is not a plain login message.",
        )
    if asked == "approve" and amount is not None and any(i.unlimited for i in grants):
        add(
            "REQUEST_APPROVAL_TOO_LARGE",
            "warn",
            f"Your request mentions {amount} {expectation.asset or ''}".rstrip()
            + ", but this approval is unlimited.",
        )
    if decoded.listing is not None and asked == "list":
        price = _decimal(expectation.min_price)
        native = sum(int(i.amount_raw) for i in decoded.listing.proceeds if i.item_type == 0)
        if price is not None and native < _wei(price):
            add(
                "REQUEST_PRICE_TOO_LOW",
                "block",
                f"Your request sets a price of at least {price}, but this order pays you less.",
            )
        elif price is not None:
            check.listing_price_ok = may_relax
    return check
