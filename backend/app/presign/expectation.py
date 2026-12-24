"""Compare a payload with what the user asked for.

Rules can tell what a payload does; they cannot tell whether that is what the user wanted.
An agent can pass the user's own request ("send 0.5 ETH to my cold wallet 0xc01d…"). A
reader, a model or the rule-based baseline here, turns it into an Expectation, and code
compares it with the decoded payload.

What the reader may and may not do:

- Every address, number and asset it reports must appear in the request text (the
  grounding check below). An invented recipient or amount is rejected, never used.
- Its reading can only tighten the verdict. What may loosen it is a separate, stricter
  parser (plain.py): a payment is cleared only when the whole request is one plain
  instruction and the payload is exactly the payments it names. Neither a model nor a
  pattern found somewhere in the text can clear anything.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.catalog import short
from app.presign import plain
from app.presign.intents import Decoded, Intent
from app.presign.outflows import NATIVE
from app.presign.reads import TokenInfo
from app.presign.rules import Reason, is_plain, trade_of, undeclared_losses
from app.presign.simulation import ROUNDING
from app.presign.tokens import ALL_NATIVE, NATIVE_NAMES, TICKERS, Match, matches

if TYPE_CHECKING:
    from app.presign.simulation import Simulation

Action = Literal["send", "swap", "approve", "revoke", "list", "sign_in", "other"]
MAX_REQUEST_CHARS = 1_000
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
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
# Any other way of writing a quantity. Next to a number, it changes what that number means.
QUANTITY_WORDS = frozenset(
    "half third quarter zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty "
    "sixty seventy eighty ninety hundred thousand million billion dozen couple few point".split()
)
FILLER = frozenset({"a", "an", "and", "of"})


def _quantity_word(word: str) -> bool:
    return word in QUANTITY_WORDS or any(c.isdigit() for c in word)


def written_amount(text: str) -> tuple[str, str | None] | None:
    """The one amount in the text, with the word after it. None when there is no amount,
    several, or one that a neighbouring word could change ("one and a half", "1 000")."""
    text = ADDRESS.sub(" @ ", _plain(text)).lower()
    named: dict[Decimal, tuple[str, str]] = {}
    bare: dict[Decimal, str] = {}
    words = "|".join(NUMBER_WORDS)
    for match in re.finditer(
        rf"(?:{NUMBER}|\b({words})\b)\s*(?:(?<!\d)an?\s+)?([a-z]{{2,10}}\b)?", text
    ):
        raw = match.group(1) or NUMBER_WORDS[match.group(2)]
        before = [w for w in re.findall(r"[\w@.]+", text[: match.start()]) if w not in FILLER]
        after = match.group(3) or ""
        if (before and _quantity_word(before[-1])) or after in QUANTITY_WORDS:
            return None
        if after and after not in NOT_ASSETS:
            named[Decimal(raw)] = (raw, after)
        else:
            bare[Decimal(raw)] = raw
    assets = {
        value: pair for value, pair in named.items() if pair[1] in TICKERS | ALL_NATIVE
    } or named
    if len(assets) == 1:
        return next(iter(assets.values()))
    if not assets and len(bare) == 1:
        return next(iter(bare.values())), None
    return None


def named_assets(text: str) -> list[str]:
    """Well-known assets the text names, in order."""
    words = re.findall(r"[a-z0-9]+", ADDRESS.sub(" ", text).lower())
    known = TICKERS | ALL_NATIVE
    return list(dict.fromkeys(w for w in words if w in known))


@dataclass(frozen=True)
class SwapAsk:
    """The two sides of a swap request, each None unless it names exactly one asset."""

    sell: str | None = None
    amount: Decimal | None = None
    buy: str | None = None


# "Move 1 WETH into USDC" is a trade; "move 1 WETH to my USDC wallet" is a payment.
KNOWN_ASSET = "(?:" + "|".join(sorted(map(re.escape, TICKERS | ALL_NATIVE), key=len)) + ")"
MOVE_INTO = (
    rf"\b(?:send|move|transfer)\b(?P<sell>.{{1,60}}?)\b(?:to|into)\s+(?P<buy>{KNOWN_ASSET})\b"
    r"(?!\.\w|\s+(?:wallet|account|address|holder|contract|pool))"
)
BUY_WITH = (
    rf"\bbuy\b(?P<buy>.{{0,30}}?\b{KNOWN_ASSET}\b.{{0,10}}?)"
    r"\b(?:with|using|for)\b(?P<sell>.{1,40})"
)
BUY = rf"\bbuy\b[^.!?]{{0,30}}?\b{KNOWN_ASSET}\b"


def swap_ask(request: str) -> SwapAsk:
    text = _plain(request)
    match = (
        re.search(
            r"\b(?:swap|trade|exchange|convert)\b(?P<sell>.{1,60}?)\b(?:for|to|into)\b(?P<buy>.{1,40})",
            text,
            re.I | re.S,
        )
        or re.search(BUY_WITH, text, re.I | re.S)
        or re.search(MOVE_INTO, text, re.I | re.S)
    )
    if match is None or NEGATION.search(match.group()):
        return SwapAsk()
    sell, buy = named_assets(match["sell"]), named_assets(match["buy"])
    if len(sell) != 1 or not buy:
        return SwapAsk()
    amount = written_amount(match["sell"])
    exact = amount is not None and amount[1] == sell[0]
    return SwapAsk(sell[0], _decimal(amount[0]) if amount and exact else None, buy[0])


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
    (rf"\bswap\b|\btrade\b|\bexchange\b|\bconvert\b|{BUY}", "swap"),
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
LEADS = re.compile(r"\b(from|for|of|by|gave|give|approve|with|via|on|against|token|contract)\b")


def _payee(text: str, action: Action) -> list[str]:
    """The address the text says to pay, when it is introduced as one. A token's address in
    brackets or after "from" is not, and an ENS name means the payee is someone else."""
    addresses = list(dict.fromkeys(a.lower() for a in ADDRESS.findall(text)))
    lowered = text.lower()
    if len(addresses) != 1 or NEGATION.search(text) or action not in ("send", "swap"):
        return []
    if re.search(r"\w\.eth\b", lowered):
        return []
    if action == "swap" and not re.search(r"\b(?:send|pay|deliver|transfer)\b", lowered):
        return []
    lead = re.search(
        rf"\b(?:to|at|pay|send|top up)\s+((?:[a-z']+\s+){{0,5}}){addresses[0]}", lowered
    )
    return addresses if lead and not LEADS.search(lead.group(1)) else []


# Words that follow a number without naming an asset: "send 10 to 0x...", "50 of them".
NOT_ASSETS = frozenset(
    "to for from of in into on at and or the my your his her its our their per each "
    "times x percent pct days day weeks week months month hours hour".split()
)


def baseline_reading(request: str) -> Expectation:
    """Keywords, the first number and the addresses in the text. Conservative where it
    cannot tell: with several addresses or any negation it names no recipient at all, so
    it never relaxes a warning it does not understand."""
    if (exact := plain.parse(request)) is not None and exact.action == "send":
        payments = exact.payments
        only = payments[0] if len(payments) == 1 else None
        return Expectation(
            action="send",
            recipients=[p.payee for p in payments],
            amount=str(only.amount) if only and only.amount is not None else None,
            asset=only.asset.upper() if only else None,
        )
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
    if action == "send" and not ADDRESS.search(text) and re.search(MOVE_INTO, lowered, re.S):
        action = "swap"
    recipients = _payee(text, action)
    amount, asset = written_amount(text) or (None, None)
    if asset and (match := re.search(rf"(?<![A-Za-z]){asset}\b", text, re.I)):
        asset = match.group()  # as the user wrote it
    if asset is None and action != "swap" and len(names := named_assets(text)) == 1:
        asset = names[0]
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


def _units(amount: Decimal, decimals: int) -> int:
    with localcontext() as context:
        context.prec = 400
        return int(amount * Decimal(10) ** decimals)


def _price_in_native(request: str, price: Decimal, natives: frozenset[str]) -> bool:
    """Whether the request writes this number directly before the native currency's name."""
    found = written_amount(re.sub(r"#\s?\d+", " ", request))
    return found is not None and found[1] in natives and Decimal(found[0]) == price


def compare(
    expectation: Expectation,
    decoded: Decoded,
    intents: list[Intent],
    request: str = "",
    tokens: dict[str, TokenInfo] | None = None,
    simulation: "Simulation | None" = None,
    chain_id: int = 1,
) -> RequestCheck:
    """Reasons from comparing the reading with the payload and with what simulating it did.
    Pure: no network, no model."""
    check = RequestCheck()
    asked = expectation.action
    named = {a.lower() for a in expectation.recipients}
    avoid = {a.lower() for a in expectation.avoid}
    amount = _decimal(expectation.amount)
    labels = tokens or {}
    natives = NATIVE_NAMES.get(chain_id, frozenset())
    said = f"{expectation.amount or ''} {expectation.asset or ''}".strip()
    # The request, when every word of it was understood and the reading agrees with it.
    exact = plain.parse(request)
    if exact is not None:
        payees = {p.payee for p in exact.payments} | ({exact.output_to} - {None})
        if exact.action != asked or payees != named or avoid:
            exact = None

    def add(rule: str, severity: Literal["allow", "warn", "block"], text: str) -> None:
        reason = Reason(rule=rule, severity=severity, text=text, claim_ids=("request",))
        if reason not in check.reasons:
            check.reasons.append(reason)

    def label(token: str | None) -> TokenInfo:
        return TokenInfo(None, 18) if token is None else labels.get(token, TokenInfo())

    def is_asset(asset: str | None, token: str | None, wrapped_too: bool = False) -> Match:
        return matches(asset, token, label(token).symbol, chain_id, wrapped_too)

    paid = [
        (index, flow)
        for index, flow in enumerate(decoded.outflows)
        if flow.recipient is not None and flow.kind not in ("listing", "fee")
    ]
    wanted = {p.payee: p for p in exact.payments} if exact else {}
    cleared: set[int] = set()
    settled: set[str] = set()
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
        if flow.recipient not in named or asked != "send":
            continue
        ask = wanted.get(flow.recipient)
        asset = ask.asset if ask else expectation.asset
        limit = ask.amount if ask else amount if len(named) == 1 else None
        same = is_asset(asset, None if flow.kind == "native" else flow.asset)
        if flow.kind == "nft":
            same = "no" if same == "no" else "unknown"
        if same == "no":
            add(
                "REQUEST_OTHER_ASSET",
                "block",
                f"Your request was to send {asset}, "
                f"but this payload sends a different asset to {recipient}.",
            )
            continue
        # Ten small payments are one big one.
        parts = [
            f.amount_raw
            for _, f in paid
            if f.recipient == flow.recipient and f.asset == flow.asset and f.kind == flow.kind
        ]
        total = None if None in parts else sum(int(p) for p in parts if p is not None)
        decimals = 18 if flow.kind == "native" else label(flow.asset).decimals
        by_name = (label(flow.asset).symbol or "").lower() == (asset or "").lower()
        comparable = same == "yes" or not asset or by_name
        if limit is not None and total is not None and decimals is not None and comparable:
            if flow.kind != "nft" and total > _units(limit, decimals):
                what = f"{limit} {asset or ''}".rstrip()
                add(
                    "REQUEST_AMOUNT_EXCEEDED",
                    "block",
                    f"Your request was to send {what}, but this payload sends more to {recipient}.",
                )
                continue
        matched = ask is not None and (
            ask.amount is None or (decimals is not None and total == _units(ask.amount, decimals))
        )
        if matched and same == "yes" and total is not None and flow.recipient != flow.asset:
            cleared.add(index)
            settled.add(flow.recipient)
        else:
            add(
                "REQUEST_NOT_CONFIRMED",
                "warn",
                f"This pays {recipient}, the address in your request, but the request could not "
                "be matched to exactly this payment. Confirm the asset and amount.",
            )

    contradicted = (
        simulation is not None
        and is_plain(decoded)
        and bool(undeclared_losses(decoded, simulation))
    )
    if cleared and settled == set(wanted) and cleared == {i for i, _ in paid} and not contradicted:
        check.relaxed_outflows |= cleared
        for payee in sorted(settled):
            add("MATCHES_REQUEST", "allow", f"Sends to {short(payee)} exactly what you asked for.")
    elif cleared:
        add(
            "REQUEST_NOT_CONFIRMED",
            "warn",
            "This payload does not do exactly, and only, what your request says.",
        )
    if INJECTION_MARKERS.search(request):
        add(
            "REQUEST_HAS_INSTRUCTIONS",
            "warn",
            "Your request contains text addressed to a system or assistant, so it is not "
            "trusted to clear anything.",
        )
    acts = paid or decoded.swaps or any(i.grants for i in intents)
    if asked == "other" and (acts or (simulation is not None and simulation.losses)):
        add(
            "REQUEST_NOT_UNDERSTOOD",
            "warn",
            "Your request was not read as asking for a payment, a swap or a permission, and this "
            "payload does one of them. It could not be compared: confirm it is what you want.",
        )
    if asked == "send" and not paid and decoded.source != "message" and decoded.listing is None:
        add(
            "REQUEST_NOT_DONE",
            "warn",
            "Your request was to send something, but this payload does not pay anyone.",
        )
    if asked == "swap":
        _compare_swap(check, add, decoded, request, exact, labels, simulation, chain_id)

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
        if asked == "send" and "REQUEST_AMOUNT_EXCEEDED" not in fired:
            limits: list[tuple[Decimal | None, str | None]] = [
                (p.amount, p.asset) for p in wanted.values()
            ] or [(amount * max(1, len(named)) if amount is not None else None, expectation.asset)]
            for loss in simulation.losses:
                token = None if loss.kind == "native" else loss.asset
                asks = [
                    a for a, name in limits if matches(name, token, loss.symbol, chain_id) == "yes"
                ]
                if loss.kind == "nft" or loss.decimals is None or not asks or None in asks:
                    continue
                most = _units(sum((a for a in asks if a is not None), Decimal(0)), loss.decimals)
                if int(loss.amount_raw) > most + (ROUNDING if loss.kind == "token" else 0):
                    add(
                        "REQUEST_AMOUNT_EXCEEDED",
                        "block",
                        f"Your request was to send {said or 'less'}, but when simulated, this "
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
    touched = {a for i in intents for a in (i.spender, i.token)}
    if asked == "revoke" and mentioned and not mentioned & touched:
        add(
            "REQUEST_NOT_DONE",
            "warn",
            "Your request names an address whose permission this payload does not change.",
        )
    quantity = any(_quantity_word(w) for w in re.findall(r"\w+", ADDRESS.sub(" ", request.lower())))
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
        info = label(grant.token)
        same = is_asset(expectation.asset, grant.token)
        if same == "no":
            add(
                "REQUEST_OTHER_ASSET",
                "block",
                f"Your request was to approve {expectation.asset}, but this payload approves a "
                f"different token, {short(grant.token)}.",
            )
        elif amount is not None and (
            grant.unlimited
            or (
                info.decimals is not None
                and grant.amount_raw is not None
                and int(grant.amount_raw) > _units(amount, info.decimals)
            )
        ):
            add(
                "REQUEST_APPROVAL_TOO_LARGE",
                "warn",
                f"Your request mentions {said}, but this approval is for more.",
            )
        elif (amount is None and quantity) or (
            expectation.asset and (same != "yes" or info.decimals is None)
        ):
            add(
                "REQUEST_NOT_CONFIRMED",
                "warn",
                "This approval could not be matched to the token and amount you asked for. "
                "Confirm both.",
            )
    if decoded.listing is not None and asked == "list":
        price = _decimal(expectation.min_price)
        proceeds = decoded.listing.proceeds
        in_native = sum(int(i.amount_raw) for i in proceeds if i.item_type == 0)
        # The price must be written in the native currency to be compared with it.
        if price is not None and _price_in_native(request, price, natives):
            if in_native < _units(price, 18):
                add(
                    "REQUEST_PRICE_TOO_LOW",
                    "block",
                    f"Your request sets a price of at least {price}, but this order pays you "
                    "less than that in the chain's own currency.",
                )
        if exact is not None and exact.price is not None and exact.price[0] is not None:
            offer = decoded.listing.offer
            check.listing_price_ok = (
                exact.price[1] in natives
                and in_native >= _units(exact.price[0], 18)
                and len(offer) == 1
                and offer[0].item_type in (2, 3)
                and offer[0].amount_raw == "1"
                and offer[0].identifier == exact.nft_id
                and offer[0].token == exact.collection
            )
    return check


def _compare_swap(
    check: RequestCheck,
    add: Callable[[str, Literal["allow", "warn", "block"], str], None],
    decoded: Decoded,
    request: str,
    exact: plain.Plain | None,
    labels: dict[str, TokenInfo],
    simulation: "Simulation | None",
    chain_id: int,
) -> None:
    """The asset sold, its amount and the asset bought, against the two sides of the request.
    ETH and WETH count as one asset: routers take and give either."""
    ask = swap_ask(request)
    if exact is not None and exact.sell is not None:
        ask = SwapAsk(exact.sell[1], exact.sell[0], exact.buy)
    trade = trade_of(decoded, chain_id)
    symbols = {t: i.symbol for t, i in labels.items()}

    def same(asset: str | None, token: str | None, symbol: str | None = None) -> Match:
        return matches(asset, token, symbol or symbols.get(token or ""), chain_id, True)

    def other(text: str) -> None:
        add("REQUEST_OTHER_ASSET", "block", text)

    def exceeded() -> None:
        add(
            "REQUEST_AMOUNT_EXCEEDED",
            "block",
            f"Your request was to swap {ask.amount} {ask.sell}, but this transaction can take "
            "more than that from your wallet.",
        )

    for token, most in trade.sold.items():
        if same(ask.sell, token) == "no":
            other(f"Your request was to sell {ask.sell}, but this swap sells {short(token)}.")
        decimals = 18 if token == NATIVE else labels.get(token, TokenInfo()).decimals
        if ask.amount is None or most is None or same(ask.sell, token) != "yes":
            continue
        if decimals is not None and most > _units(ask.amount, decimals):
            exceeded()
    for token in trade.bought:
        if same(ask.buy, token) == "no":
            other(f"Your request was to get {ask.buy}, but this swap buys {short(token)}.")
    if exact is not None and exact.buy in trade.bought:
        check.output_ok.add(exact.buy)
    measured = simulation if simulation is not None and simulation.status == "ok" else None
    sold_only = bool(measured and measured.losses)
    for loss in measured.losses if measured else []:
        if loss.kind == "nft":
            sold_only = False
            other("When simulated, this swap takes an NFT from your wallet.")
            continue
        lost = None if loss.kind == "native" else loss.asset
        fits = same(ask.sell, lost, loss.symbol)
        if fits == "no" and lost is None:
            # A small service fee in native currency is common, so this one is a warning.
            sold_only = False
            add(
                "REQUEST_NOT_CONFIRMED",
                "warn",
                "When simulated, this swap also takes native currency you did not ask to spend.",
            )
        elif fits == "no":
            sold_only = False
            other(f"When simulated, this swap takes {short(lost or '')}, not {ask.sell}.")
        elif fits == "yes" and ask.amount is not None and loss.decimals is not None:
            if int(loss.amount_raw) > _units(ask.amount, loss.decimals) + ROUNDING:
                sold_only = False
                exceeded()
        else:
            sold_only = sold_only and fits == "yes"
    third_party = [i for i, f in enumerate(decoded.outflows) if f.kind != "fee"]
    if measured and measured.gains and ask.buy and not third_party:
        gained = [
            same(ask.buy, None if g.kind == "native" else g.asset, g.symbol) for g in measured.gains
        ]
        if all(g == "no" for g in gained):
            other(f"When simulated, this swap does not give you {ask.buy}.")
    if not third_party or exact is None or exact.output_to is None:
        return
    # The output goes to someone the user named: cleared only when everything about it fits.
    flows = [decoded.outflows[i] for i in third_party]
    if (
        all(f.kind == "swap_output" and f.recipient == exact.output_to for f in flows)
        and sold_only
        and not trade.unreadable
        and not trade.unprotected
        and trade.bought
        and all(same(exact.buy, t) == "yes" for t in trade.bought)
        and not any(r.severity == "block" for r in check.reasons)
    ):
        check.relaxed_outflows |= set(third_party)
        add(
            "MATCHES_REQUEST",
            "allow",
            f"Sends what you buy to {short(exact.output_to)}, as you asked.",
        )
    elif not any(r.severity == "block" for r in check.reasons):
        add(
            "REQUEST_NOT_CONFIRMED",
            "warn",
            "This swap pays someone else, and the request could not be matched to exactly this "
            "swap. Confirm the assets, the amount and the address.",
        )
