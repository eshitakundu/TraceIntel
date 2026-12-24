"""Where a payload sends assets.

An approval is one way to lose tokens; sending them is the other. This module reads the
recipients of the transfers, swaps and payments the decoder recognises, so a payload that
sends assets to someone other than the signer is never cleared as harmless. Nothing here
touches the network.

Uniswap's routers use two sentinel recipients: address(1) means "the caller" and
address(2) means "this router". Both, the router itself and the signer count as the
signer's own. Every other recipient is reported.
"""

from collections.abc import Sequence
from typing import Literal

from eth_abi.abi import decode as abi_decode

from app.models.base import FrozenModel
from app.models.blockchain import Address
from app.models.exposure import Quantity

MSG_SENDER = "0x" + "00" * 19 + "01"
ADDRESS_THIS = "0x" + "00" * 19 + "02"
NATIVE = "0x" + "00" * 20
# A share of at most 1% paid to a third party reads as an interface fee, not a transfer.
FEE_BIPS = 100
FEE_FULL_PRECISION = 10**16
# Router amounts at or above this are sentinels ("whatever the router holds"), not numbers.
SENTINEL_FROM = 2**127

OutflowKind = Literal[
    "native", "token", "token_or_nft", "nft", "swap_output", "position", "fee", "listing"
]


class Outflow(FrozenModel):
    """Assets the payload would send from the signer to someone else."""

    kind: OutflowKind
    # None for a marketplace listing: whoever fills the order receives the item.
    recipient: Address | None
    # The token or collection; None for the native currency or a swap's output token.
    asset: Address | None = None
    amount_raw: Quantity | None = None
    token_id: Quantity | None = None
    via: str


# Routers older than the sentinels: there, address(1) and address(2) are burn addresses.
NO_SENTINELS = frozenset({"0xe592427a0aece92de3edee1f18e0157c05861564"})


def is_own(recipient: str, owner: str, to: str) -> bool:
    if recipient in (owner, to):
        return True
    return recipient in (MSG_SENDER, ADDRESS_THIS) and to not in NO_SENTINELS


def _word(data: bytes, index: int) -> bytes:
    word = data[32 * index : 32 * index + 32]
    if len(word) != 32:
        raise ValueError("input too short for its recipient")
    return word


def _address(data: bytes, index: int) -> str:
    word = _word(data, index)
    if any(word[:12]):
        raise ValueError("not an address word")
    return "0x" + word[12:].hex()


def _uint(data: bytes, index: int) -> int:
    return int.from_bytes(_word(data, index))


def _amount(value: int) -> str | None:
    return None if value == 0 or value >= SENTINEL_FROM else str(value)


def _payment(
    via: str, token: str, recipient: str, amount: int | None, fee: bool = False
) -> Outflow:
    native = token == NATIVE
    return Outflow(
        kind="fee" if fee else "native" if native else "token",
        recipient=recipient,
        asset=None if native else token,
        amount_raw=None if amount is None else _amount(amount),
        via=via,
    )


# --- Uniswap v4 actions (v4-periphery Actions.sol), run by the Universal Router's V4_SWAP
# and by PositionManager.modifyLiquidities. Actions without a recipient pay the caller or
# keep value inside the pool manager. CLEAR_OR_TAKE (0x13) is left out: it can forfeit it all.
V4_NO_RECIPIENT = {
    0x00: "INCREASE_LIQUIDITY",
    0x01: "DECREASE_LIQUIDITY",
    0x03: "BURN_POSITION",
    0x04: "INCREASE_LIQUIDITY_FROM_DELTAS",
    0x06: "SWAP_EXACT_IN_SINGLE",
    0x07: "SWAP_EXACT_IN",
    0x08: "SWAP_EXACT_OUT_SINGLE",
    0x09: "SWAP_EXACT_OUT",
    0x0B: "SETTLE",
    0x0C: "SETTLE_ALL",
    0x0D: "SETTLE_PAIR",
    0x0F: "TAKE_ALL",
    0x12: "CLOSE_CURRENCY",
    0x15: "WRAP",
    0x16: "UNWRAP",
}


def check_overlap(items: Sequence[bytes], payload: bytes) -> None:
    """Honest calldata holds each inner call once. Pointers can also share one copy, and then
    a few kilobytes unfold into millions of calls."""
    if sum(map(len, items)) > len(payload):
        raise ValueError("inner calls overlap")


def v4_actions(
    actions: bytes, params: list[bytes], owner: str, to: str
) -> tuple[list[Outflow], list[str]]:
    """Outflows of a v4 action plan, and the actions that were not inspected."""
    if len(actions) != len(params):
        return [], ["v4 actions and parameters do not line up"]
    flows: list[Outflow] = []
    skipped: list[str] = []
    for action, param in zip(actions, params, strict=True):
        if action in V4_NO_RECIPIENT:
            continue
        if action == 0x0E:  # TAKE(currency, recipient, amount)
            flows.append(_payment("TAKE", _address(param, 0), _address(param, 1), _uint(param, 2)))
        elif action == 0x10:  # TAKE_PORTION(currency, recipient, bips)
            bips = _uint(param, 2)
            flows.append(
                _payment(
                    "TAKE_PORTION", _address(param, 0), _address(param, 1), None, bips <= FEE_BIPS
                )
            )
        elif action == 0x11:  # TAKE_PAIR(currency0, currency1, recipient)
            for index in (0, 1):
                flows.append(_payment("TAKE_PAIR", _address(param, index), _address(param, 2), 0))
        elif action == 0x14:  # SWEEP(currency, to)
            flows.append(_payment("SWEEP", _address(param, 0), _address(param, 1), 0))
        elif action in (0x02, 0x05):  # MINT_POSITION(_FROM_DELTAS): the position NFT's owner
            recipient = _address(param, 10 if action == 0x02 else 9)
            flows.append(Outflow(kind="position", recipient=recipient, asset=to, via="MINT"))
        else:
            skipped.append(f"v4 action 0x{action:02x}")
    return [f for f in flows if f.recipient and not is_own(f.recipient, owner, to)], skipped


# --- Universal Router commands that grant nothing (Commands.sol / Dispatcher.sol).
RECIPIENT_FIRST = {0x00, 0x01, 0x08, 0x09, 0x0B, 0x0C}  # swaps, WRAP_ETH, UNWRAP_WETH


def router_command(
    command: int, name: str, payload: bytes, owner: str, router: str
) -> tuple[list[Outflow], list[str]]:
    flows: list[Outflow] = []
    skipped: list[str] = []
    if command in RECIPIENT_FIRST:
        flows.append(Outflow(kind="swap_output", recipient=_address(payload, 0), via=name))
    elif command in (0x02, 0x05):  # PERMIT2_TRANSFER_FROM, TRANSFER: (token, recipient, amount)
        flows.append(_payment(name, _address(payload, 0), _address(payload, 1), _uint(payload, 2)))
    elif command == 0x04:  # SWEEP(token, recipient, amountMin)
        flows.append(_payment(name, _address(payload, 0), _address(payload, 1), 0))
    elif command in (0x06, 0x07):  # PAY_PORTION(token, recipient, bips | 1e18 portion)
        share = _uint(payload, 2)
        fee = share <= (FEE_BIPS if command == 0x06 else FEE_FULL_PRECISION)
        flows.append(_payment(name, _address(payload, 0), _address(payload, 1), None, fee))
    elif command == 0x0D:  # PERMIT2_TRANSFER_FROM_BATCH: (from, to, amount, token)[]
        (details,) = abi_decode(["(address,address,uint160,address)[]"], payload)
        for _sender, recipient, amount, token in details:
            flows.append(_payment(name, token.lower(), recipient.lower(), int(amount)))
    elif command == 0x10:  # V4_SWAP(actions, params)
        actions, params = abi_decode(["bytes", "bytes[]"], payload)
        check_overlap(params, payload)
        return v4_actions(actions, list(params), owner, router)
    # BALANCE_CHECK_ERC20 and V4_INITIALIZE_POOL move nothing.
    return [f for f in flows if f.recipient and not is_own(f.recipient, owner, router)], skipped


# --- Direct transfers of the signer's own assets: (kind, from, to, amount, token ID) indexes.
TRANSFERS: dict[str, tuple[OutflowKind, int | None, int, int | None, int | None]] = {
    "transfer(address,uint256)": ("token", None, 0, 1, None),
    "transferFrom(address,address,uint256)": ("token_or_nft", 0, 1, 2, None),
    "safeTransferFrom(address,address,uint256)": ("nft", 0, 1, None, 2),
    "safeTransferFrom(address,address,uint256,bytes)": ("nft", 0, 1, None, 2),
    "safeTransferFrom(address,address,uint256,uint256,bytes)": ("nft", 0, 1, 3, 2),
    "safeBatchTransferFrom(address,address,uint256[],uint256[],bytes)": ("nft", 0, 1, None, None),
}


def split_types(signature: str) -> list[str]:
    """Top-level argument types of a function signature, tuples kept whole."""
    inner = signature[signature.index("(") + 1 : -1]
    types: list[str] = []
    depth, start = 0, 0
    for index, char in enumerate(inner):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if char == "," and depth == 0:
            types.append(inner[start:index])
            start = index + 1
    if inner:
        types.append(inner[start:])
    return types


def transfer(signature: str, data: str, owner: str, token: str) -> list[Outflow]:
    """The signer's assets that a direct transfer call moves to someone else."""
    kind, sender, recipient, amount, token_id = TRANSFERS[signature]
    args = abi_decode(split_types(signature), bytes.fromhex(data[10:]), strict=True)
    if sender is not None and args[sender].lower() != owner:
        return []  # moves someone else's tokens under an allowance they gave the signer
    to = args[recipient].lower()
    if to == owner:
        return []
    return [
        Outflow(
            kind=kind,
            recipient=to,
            asset=token,
            amount_raw=str(int(args[amount])) if amount is not None else None,
            token_id=str(int(args[token_id])) if token_id is not None else None,
            via=signature.split("(")[0],
        )
    ]


def native(value: int, to: str, owner: str, known: frozenset[str]) -> list[Outflow]:
    """Native currency sent with a call. Paying a published protocol contract is part of
    using it (a swap with ETH in, for example); paying anyone else is an outflow."""
    if value <= 0 or to == owner or to in known:
        return []
    return [Outflow(kind="native", recipient=to, amount_raw=str(value), via="value")]
