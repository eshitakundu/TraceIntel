"""Requests plain enough to clear a warning.

`MATCHES_REQUEST` is the one thing in this check that removes a warning, so it needs proof
that the user asked for exactly this. Searching a request for an amount and an address is not
proof: "I have 10 ETH, send 1", "should I send 5 ETH to 0x…?" and "send half my 4 ETH" all
contain a matching fragment. So the *whole* request must be one of the few sentences below,
from the first character to the last. One leftover word and there is no match, and the
warning stays. Nothing here is searched for, and no list of dangerous words is needed.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

WORDS = "one two three four five six seven eight nine ten".split()
NUMBER = r"(?:[1-9]\d{0,2}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+"
SYMBOL = r"[a-z][a-z0-9]{1,9}"
ADDRESS = r"0x[0-9a-f]{40}"
QUANTITY = (
    rf"(?:(?P<number>{NUMBER})\s?(?P<asset>{SYMBOL})"
    rf"|(?P<word>{'|'.join(WORDS)}) (?P<word_asset>{SYMBOL})"
    r"|half an? (?P<half_asset>ether|eth|mon)"
    rf"|(?P<all>all|all of) (?:my |the )?(?P<all_asset>{SYMBOL}))(?!\w)"
)
# Ways to describe the payee that say nothing about whether to pay them.
PEOPLE = (
    "landlord friend brother sister mom mum dad partner wife husband roommate accountant "
    "employee contractor supplier"
).split()
PLACES = "cold hot hardware ledger trezor main second backup savings wallet account".split()
PAYEE = (
    rf"(?:(?:my|our|the) )?(?:(?:{'|'.join(PEOPLE)})(?:'s)? )?(?:(?:{'|'.join(PLACES)}) ){{0,3}}"
    rf"(?:at |address )?(?P<payee>{ADDRESS})"
)
MEMO = r"(?: for (?:the |my |our )?(?:rent|dinner|lunch|coffee|drinks|groceries|utilities))?"
START = r"(?:(?:hi|hey|hello|ok|please|pls),? )*(?P<asks>(?:can|could|would) you (?:please )?)?"
END = r"(?:,? (?:please|thanks|thank you|now))?"
AND = r"(?:,? and (?:then )?|, (?:then )?|; ?)"
SEND = r"(?:send|pay|transfer|move)"


@dataclass(frozen=True)
class Payment:
    payee: str
    # None when the user said to send all of it.
    amount: Decimal | None
    asset: str


@dataclass(frozen=True)
class Plain:
    """A request that was understood completely."""

    action: Literal["send", "swap", "list"]
    payments: tuple[Payment, ...] = ()
    # For a swap: what is sold, and the asset wanted for it (a symbol or a token address).
    sell: tuple[Decimal | None, str] | None = None
    buy: str | None = None
    # Where the user wants the swap's output sent, when not to themselves.
    output_to: str | None = None
    # For a listing: the NFT's collection and ID, and the lowest price in native currency.
    collection: str | None = None
    nft_id: str | None = None
    price: tuple[Decimal | None, str] | None = None


def _quantity(match: re.Match[str]) -> tuple[Decimal | None, str]:
    if match["number"]:
        return Decimal(match["number"].replace(",", "")), match["asset"]
    if match["word"]:
        return Decimal(WORDS.index(match["word"]) + 1), match["word_asset"]
    if match["half_asset"]:
        return Decimal("0.5"), match["half_asset"]
    return None, match["all_asset"]


def _payments(text: str) -> tuple[Payment, ...] | None:
    """One or more payments, all written the same way round, joined by "and" or a comma."""
    for first, item in (
        (SEND, rf"{QUANTITY} (?:over )?to {PAYEE}"),
        (SEND, rf"{PAYEE} {QUANTITY}"),
        ("top up", rf"{PAYEE} with {QUANTITY}"),
    ):
        found: list[Payment] = []
        match = re.match(rf"{first} {item}", text)
        while match:
            amount, asset = _quantity(match)
            found.append(Payment(match["payee"], amount, asset))
            text_left = text[match.end() :]
            if not text_left:
                payees = {p.payee for p in found}
                return tuple(found) if len(payees) == len(found) else None
            match = re.match(rf"{AND}(?:{first} )?{item}", text_left)
            text = text_left
    return None


def parse(request: str) -> Plain | None:
    """The request's meaning when every word of it is understood, else None."""
    text = " ".join(request.replace("\u2019", "'").lower().split())
    if not text.isascii():
        return None  # a digit or space that only looks like one
    opening = re.match(START, text)
    assert opening is not None
    text = text[opening.end() :]
    # "Can you send…?" is an instruction. "Send…?" is not clearly one.
    text = re.sub(r"[.!?]$" if opening["asks"] else r"[.!]$", "", text)
    body = re.sub(rf"{END}$", "", text)
    if payments := _payments(re.sub(rf"{MEMO}$", "", body)):
        return Plain("send", payments)
    swap = re.fullmatch(
        rf"(?:swap|trade|exchange|convert) {QUANTITY} (?:to|for|into) "
        rf"(?P<buy>{ADDRESS}|{SYMBOL})(?: on uniswap)?"
        rf"(?:,? (?:and|then|and then) (?:send|transfer) (?:it|the (?P<out>{SYMBOL})) to {PAYEE})?",
        body,
    )
    if swap and swap["out"] in (None, swap["buy"]):
        return Plain("swap", sell=_quantity(swap), buy=swap["buy"], output_to=swap["payee"])
    listing = re.fullmatch(
        rf"(?:list|sell) my nft #(?P<id>\d+) (?:from|of|in) (?:collection )?"
        rf"(?P<collection>{ADDRESS}) for (?:at least )?{QUANTITY}",
        body,
    )
    if listing and not listing["all"]:
        return Plain(
            "list",
            collection=listing["collection"],
            nft_id=listing["id"],
            price=_quantity(listing),
        )
    return None
