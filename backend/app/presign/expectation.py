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
  separately as a false relaxation.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.catalog import short
from app.presign.intents import Decoded, Intent
from app.presign.rules import Reason

Action = Literal["send", "swap", "approve", "revoke", "list", "sign_in", "other"]
MAX_REQUEST_CHARS = 1_000
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
NATIVE_NAMES = {"eth", "ether", "mon"}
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


def _numbers(text: str) -> set[Decimal]:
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
    text = request[:MAX_REQUEST_CHARS]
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
    return int(amount * 10**18)


def compare(
    expectation: Expectation, decoded: Decoded, intents: list[Intent], request: str = ""
) -> RequestCheck:
    """Reasons from comparing the reading with the payload. Pure: no network, no model."""
    check = RequestCheck()
    may_relax = not INJECTION_MARKERS.search(request)
    named = {a.lower() for a in expectation.recipients}
    avoid = {a.lower() for a in expectation.avoid}
    asked = expectation.action
    amount = _decimal(expectation.amount)
    native_asked = (expectation.asset or "").lower() in NATIVE_NAMES

    def add(rule: str, severity: Literal["allow", "warn", "block"], text: str) -> None:
        check.reasons.append(
            Reason(rule=rule, severity=severity, text=text, claim_ids=("request",))
        )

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
        too_much = (
            flow.kind == "native"
            and native_asked
            and amount is not None
            and flow.amount_raw is not None
            and int(flow.amount_raw) > _wei(amount)
        )
        if too_much:
            add(
                "REQUEST_AMOUNT_EXCEEDED",
                "block",
                f"Your request was to send {amount} "
                f"{expectation.asset}, but this payload sends more to {recipient}.",
            )
        elif native_asked and flow.kind != "native":
            add(
                "REQUEST_OTHER_ASSET",
                "block",
                f"Your request was to send {expectation.asset}, "
                f"but this payload sends a token to {recipient}.",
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
