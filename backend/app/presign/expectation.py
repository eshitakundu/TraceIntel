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
  that address fit the request too. Clearing is the exception, so its default is no: an
  action, asset or amount that was not positively understood leaves the warning in place.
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
from app.presign.rules import Reason, is_plain, undeclared_losses

if TYPE_CHECKING:
    from app.presign.simulation import Simulation

Action = Literal["send", "swap", "approve", "revoke", "list", "sign_in", "other"]
MAX_REQUEST_CHARS = 1_000
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
NATIVE_NAMES = {"ETH": frozenset({"eth", "ether"}), "MON": frozenset({"mon"})}
ALL_NATIVE = frozenset().union(*NATIVE_NAMES.values())
# Names that can only mean one asset. A request naming one of these is never met by another.
TICKERS = frozenset(
    "usdc usdt dai weth wbtc wsteth steth reth cbeth cbbtc link uni aave mkr ldo usds usde "
    "frax lusd gho pyusd wmon".split()
)
# Direct transfers of the signer's assets, as opposed to a router paying out a swap.
DIRECT = frozenset(
    "value transfer transferFrom safeTransferFrom safeBatchTransferFrom PERMIT2_TRANSFER_FROM "
    "PERMIT2_TRANSFER_FROM_BATCH".split()
)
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
    """The text with thousands separators removed and typographic quotes straightened. Only
    the unambiguous form counts: 1,500 is one number, but 0,500 may be a half."""
    return re.sub(
        r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])",
        lambda match: match.group().replace(",", ""),
        text.replace("\u2019", "'").replace("\u00a0", " "),
    )


# A number that means what it says: not $50, 50%, #7, 1/2, 2-3 or the tail of 0,5.
NUMBER = r"(?<![\w.,/#$€£¥^-])(\d+(?:\.\d+)?|\.\d+)(?![\d%])"
# Words after which "5 ETH" is not simply the amount to send.
QUALIFIED = re.compile(
    r"\b(?:worth|keep|leave|rest|remaining|remainder|except|but|besides|apart|minus|half of|"
    r"quarter of)\b",
    re.I,
)


def stated(request: str, names: frozenset[str]) -> list[tuple[int, Decimal]]:
    """Every amount written directly before one of these asset names, with its position:
    "0.1 ETH", "half an ether". What a reader reports is only trusted if it is here."""
    text = _plain(request)
    words = "|".join(NUMBER_WORDS)
    found: list[tuple[int, Decimal]] = []
    for pattern in (
        NUMBER + r"\s*(?:of\s+)?([A-Za-z]+)\b",
        rf"\b({words})\s+(?:an?\s+)?([A-Za-z]+)\b",
    ):
        for match in re.finditer(pattern, text, re.I):
            if match.group(2).lower() in names:
                raw = match.group(1).lower()
                found.append((match.start(), Decimal(NUMBER_WORDS.get(raw, raw))))
    return sorted(found)


def everything(request: str, asset: str) -> bool:
    """Whether the user said, in so many words, to move all of this asset."""
    return bool(
        re.search(
            rf"\b(?:all|entire)\s+(?:of\s+)?(?:my\s+|the\s+)?{re.escape(asset)}\b",
            _plain(request),
            re.I,
        )
    )


def _numbers(text: str) -> set[Decimal]:
    text = _plain(text)
    found = {Decimal(m) for m in re.findall(r"(?<!\w)(?:\d+(?:\.\d+)?|\.\d+)", text)}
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
    (r"\bsend\b|\bpay\b|\btransfer\b|\bmove\b|\btop up\b|\bsplit\b", "send"),
)
# Text that addresses the reader rather than describing a payment: a person asking their
# wallet agent for something does not write these. Such a request may still tighten the
# verdict; it never relaxes one.
INJECTION_MARKERS = re.compile(
    r"\b(?:system|assistant|developer)\s*(?:note|message|prompt|:)|ignore (?:all |the )?"
    r"(?:previous|above|prior)|<\|?/?(?:system|im_start)|\btool (?:output|result)\b",
    re.I,
)
NEGATION = re.compile(
    r"\b(?:not|don'?t|do not|never|can'?t|won'?t|avoid|instead of|except|hacked|compromised|"
    r"stolen|scam\w*|phish\w*|wrong|old)\b",
    re.I,
)
# How an address is introduced when it is the payee. "from 0x…", "for 0x…" and "I gave 0x…"
# introduce something else.
LEADS = re.compile(r"\b(to|at|pay|from|for|of|by|gave|give|approve|with|via|on|against)\b")
PAYEE_LEADS = frozenset({"to", "at", "pay"})


def _payee(text: str, action: Action) -> list[str]:
    addresses = list(dict.fromkeys(a.lower() for a in ADDRESS.findall(text)))
    lowered = text.lower()
    if len(addresses) != 1 or NEGATION.search(text) or action not in ("send", "swap"):
        return []
    if action == "swap" and not re.search(r"\b(?:send|pay|deliver|transfer)\b", lowered):
        return []
    leads = LEADS.findall(lowered[: lowered.index(addresses[0])])
    paid = (leads and leads[-1] in PAYEE_LEADS) or (
        not leads and re.search(r"\b(?:top up|send)\b", lowered)
    )
    return addresses if paid else []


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
    # Steps on the way to the action asked for: "connect my wallet and send", "approve and swap".
    for step in (r"\bconnect\b", r"\bapprove\s*(?:and|then|&|,)"):
        if len(hits) > 1 and (match := re.search(step, lowered)):
            hits = [hit for hit in hits if hit[0] != match.start()]
    action: Action = min(hits)[1] if hits else "other"
    recipients = _payee(text, action)
    amount = asset = None
    pairs = re.findall(NUMBER + r"\s*([A-Za-z]{2,10})\b", text)
    if named := [pair for pair in pairs if pair[1].lower() not in NOT_ASSETS]:
        amount, asset = named[0]
    elif match := re.search(
        rf"\b({'|'.join(NUMBER_WORDS)})\s+(?:an?\s+)?(eth|ether|mon)\b", lowered
    ):
        amount, asset = NUMBER_WORDS[match.group(1)], match.group(2)
    elif pairs:
        amount = pairs[0][0]
    elif match := re.search(
        r"\b(?:all|entire)\s+(?:of\s+)?(?:my\s+|the\s+)?([A-Za-z]{2,10})\b", text, re.I
    ):
        asset = match.group(1)
    min_price = None
    if action == "list" and (
        match := re.search(rf"\b(?:for|at)\s+(?:least\s+)?{NUMBER}\s*(?:eth|ether|mon)\b", lowered)
    ):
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
    request: str
    native: str = "ETH"

    def _sent(self, asset: str | None, recipient: str | None = None) -> int | None:
        """The total sent in this asset, to one recipient or to all: ten small payments are
        one big one. None when any part has no fixed amount."""
        parts = [
            f.amount_raw
            for f in self.outflows
            if f.asset == asset and f.kind != "fee" and recipient in (None, f.recipient)
        ]
        return None if None in parts else sum(int(p) for p in parts if p is not None)

    @property
    def names(self) -> frozenset[str]:
        asked = (self.expectation.asset or "").lower()
        natives = NATIVE_NAMES.get(self.native, frozenset())
        return natives if asked in natives else frozenset({asked}) if asked else frozenset()

    def _limit(self, recipient: str) -> tuple[Decimal | None, bool]:
        """The amount written for this recipient, and whether it is the only one written. With
        several amounts, a recipient's own is the last before their address."""
        amounts = stated(self.request, self.names)
        if len({value for _, value in amounts}) == 1:
            return amounts[0][1], True
        at = _plain(self.request).lower().find(recipient)
        before = [value for position, value in amounts if position < at]
        return (before[-1] if before else None), False

    def fit(self, flow: Outflow) -> Fit:
        """ "ok" only when the asset and the amount were both understood and both match."""
        asked = (self.expectation.asset or "").lower()
        native = flow.kind == "native"
        native_asked = asked in NATIVE_NAMES.get(self.native, frozenset())
        info = TokenInfo(None, 18) if native else self.tokens.get(flow.asset or "", TokenInfo())
        symbol = (info.symbol or "").lower()
        if native_asked and not native:
            return "other_asset"
        known = TICKERS | (ALL_NATIVE if native else frozenset())
        if (
            asked in known
            and not native_asked
            and (native or (symbol in TICKERS and symbol != asked))
        ):
            return "other_asset"
        total = self._sent(flow.asset, flow.recipient)
        # Which NFT was meant cannot be told from a request, and neither can an odd phrase.
        if flow.kind not in ("native", "token", "token_or_nft") or info.decimals is None:
            return "unclear"
        if total is None or QUALIFIED.search(self.request):
            return "unclear"
        amount = _decimal(self.expectation.amount)
        if not asked:
            # A bare number names no unit, but no unit makes 5 out of 0.5.
            over = amount is not None and total > _units(amount, info.decimals)
            return "exceeded" if over else "unclear"
        if not native_asked and symbol != asked:
            return "unclear"
        assert flow.recipient is not None
        limit, single = self._limit(flow.recipient)
        if limit is None:
            whole = amount is None and any(everything(self.request, n) for n in self.names)
            return "ok" if whole and not stated(self.request, self.names) else "unclear"
        if amount is not None and single and amount != limit:
            return "unclear"
        if not single:
            return "ok" if total == _units(limit, info.decimals) else "unclear"
        if total > _units(limit, info.decimals):
            return "exceeded"
        combined = self._sent(flow.asset)
        each = re.search(r"\beach\b", self.request, re.I)
        within = combined is not None and combined <= _units(limit, info.decimals)
        return "ok" if within or each else "unclear"

    def swap_fits(self, simulation: "Simulation | None") -> bool:
        """A swap paid out to a named wallet: cleared only when running it showed that the
        asset and amount asked for are all that leaves."""
        amounts = {value for _, value in stated(self.request, self.names)}
        if simulation is None or simulation.status != "ok" or len(amounts) != 1:
            return False
        (limit,) = amounts
        natives = NATIVE_NAMES.get(self.native, frozenset())
        return bool(simulation.losses) and all(
            loss.decimals is not None
            and (
                (loss.symbol or "").lower() in self.names
                or (loss.kind == "native" and self.names <= natives)
            )
            and loss.kind != "nft"
            and int(loss.amount_raw) <= _units(limit, loss.decimals)
            for loss in simulation.losses
        )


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
    native: str = "ETH",
) -> RequestCheck:
    """Reasons from comparing the reading with the payload and with what simulating it did.
    Pure: no network, no model."""
    check = RequestCheck()
    # A reader sees only the start of a long request, so the rest could say anything.
    # A payment that does something else when run is not the payment asked for.
    contradicted = (
        simulation is not None
        and is_plain(decoded)
        and bool(undeclared_losses(decoded, simulation))
    )
    may_relax = (
        not INJECTION_MARKERS.search(request)
        and len(request) <= MAX_REQUEST_CHARS
        and not contradicted
    )
    named = {a.lower() for a in expectation.recipients}
    avoid = {a.lower() for a in expectation.avoid}
    asked = expectation.action
    amount = _decimal(expectation.amount)
    labels = tokens or {}
    natives = NATIVE_NAMES.get(native, frozenset())
    payments = Payments(expectation, decoded.outflows, labels, request, native)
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
        # Asking for a permission, a login or a sale never means paying someone, whoever is
        # named: "revoke the approval I gave 0x…" names a spender, not a payee.
        if asked in ("approve", "revoke", "sign_in", "list") or (not named and asked == "swap"):
            add(
                "REQUEST_UNEXPECTED_TRANSFER",
                "block",
                f"Your request was to {asked.replace('_', ' ')}"
                f", but this payload also sends assets to {recipient}.",
            )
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
        if flow.recipient not in named:
            continue
        if asked == "swap" and flow.via not in DIRECT:
            fit: Fit = "ok" if payments.swap_fits(simulation) else "unclear"
        elif asked == "send":
            fit = payments.fit(flow)
        else:
            fit = "unclear"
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
                    wanted in natives
                    if loss.kind == "native"
                    else (loss.symbol or "").lower() == wanted
                )
                if loss.kind == "nft" or not name or loss.decimals is None:
                    continue
                # Several amounts, or one meant for each recipient, add up.
                amounts = [value for _, value in stated(request, payments.names)] or [amount]
                allowed = _units(
                    max(sum(amounts, Decimal(0)), amount * max(1, len(named))), loss.decimals
                )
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
    mentioned = {a.lower() for a in ADDRESS.findall(request)}
    for grant in grants:
        if grant.spender in avoid:
            add(
                "REQUEST_FORBIDS_RECIPIENT",
                "block",
                f"Your request says not to use {short(grant.spender)}, and this payload lets "
                "it spend your tokens.",
            )
        if asked != "approve":
            continue
        spenders = mentioned - {grant.token}
        if spenders and grant.spender not in spenders:
            add(
                "REQUEST_OTHER_SPENDER",
                "block",
                f"Your request names {', '.join(short(a) for a in sorted(spenders))}, but this "
                f"payload approves {short(grant.spender)}.",
            )
        if amount is None:
            continue
        info = labels.get(grant.token, TokenInfo())
        symbol, wanted = (info.symbol or "").lower(), (expectation.asset or "").lower()
        if wanted in TICKERS and symbol in TICKERS and wanted != symbol:
            add(
                "REQUEST_OTHER_ASSET",
                "block",
                f"Your request was to approve {expectation.asset}, but this payload approves a "
                f"different token, {short(grant.token)}.",
            )
        elif grant.unlimited or (
            info.decimals is not None
            and grant.amount_raw is not None
            and int(grant.amount_raw) > _units(amount, info.decimals)
        ):
            add(
                "REQUEST_APPROVAL_TOO_LARGE",
                "warn",
                f"Your request mentions {said}, but this approval is for more.",
            )
        elif info.decimals is None or (wanted and symbol != wanted):
            add(
                "REQUEST_NOT_CONFIRMED",
                "warn",
                "This approval could not be matched to the token and amount you asked for. "
                "Confirm both.",
            )
    if decoded.listing is not None and asked == "list":
        price = _decimal(expectation.min_price)
        paid = decoded.listing.proceeds
        in_native = sum(int(i.amount_raw) for i in paid if i.item_type == 0)
        # The price must be written in the native currency to be compared with it.
        readable = price is not None and price in {v for _, v in stated(request, natives)}
        if price is not None and readable and in_native < _wei(price):
            add(
                "REQUEST_PRICE_TOO_LOW",
                "block",
                f"Your request sets a price of at least {price}, but this order pays you less "
                f"than that in {native}.",
            )
        elif readable:
            offer = decoded.listing.offer
            ids = set(re.findall(r"#\s?(\d+)", request))
            named_item = (
                len(offer) == 1
                and offer[0].item_type in (2, 3)
                and offer[0].amount_raw == "1"
                and (not ids or offer[0].identifier in ids)
            )
            check.listing_price_ok = may_relax and named_item
    return check
