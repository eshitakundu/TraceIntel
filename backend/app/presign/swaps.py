"""What a decoded swap sells, buys and guarantees.

A swap on a published router that pays the signer grants nothing and sends nothing away, yet
it can still trade everything for a worthless token. So its input, output, minimum and
destination are read too. Nothing here touches the network, and nothing here knows a price.
"""

from dataclasses import dataclass, field
from typing import Any

from eth_abi.abi import decode as abi_decode
from eth_abi.exceptions import DecodingError

from app.models.base import FrozenModel
from app.models.blockchain import Address
from app.models.exposure import Quantity
from app.presign.outflows import ADDRESS_THIS, NATIVE, SENTINEL_FROM

WRAPPED = "wrapped"  # an unwrap: the chain's wrapped native token leaves the router
V4_SWAPS = {0x06, 0x07, 0x08, 0x09}
UNREADABLE = (DecodingError, ValueError, OverflowError, TypeError, IndexError)


class Swap(FrozenModel):
    """One trade. A field is None when it could not be read, which clears nothing."""

    via: str
    token_in: Address | None = None
    token_out: Address | None = None
    # The most that can be sold, and the least that must be received.
    amount_in: Quantity | None = None
    min_out: Quantity | None = None
    # The output stays in the router, for a later step to use or pay out.
    to_router: bool = False
    # Liquidity added to a pool, not a trade. Its tokens are None when only an ID is given.
    position: bool = False


class Exit(FrozenModel):
    """A step that takes a token out of the router, and the least it accepts."""

    token: str
    minimum: Quantity = "0"


def _path(raw: bytes) -> tuple[str, str]:
    """First and last token of a Uniswap v3 path: token, (fee, token)+."""
    if len(raw) < 43 or (len(raw) - 20) % 23:
        raise ValueError("not a v3 path")
    return "0x" + raw[:20].hex(), "0x" + raw[-20:].hex()


def _swap(
    via: str, token_in: str, token_out: str, most_in: int, least_out: int, router: bool
) -> Swap:
    return Swap(
        via=via,
        token_in=token_in.lower(),
        token_out=token_out.lower(),
        amount_in=None if most_in >= SENTINEL_FROM else str(most_in),
        min_out=str(least_out),
        to_router=router,
    )


def _position(via: str, token0: str, token1: str) -> list[Swap]:
    """Whoever trades with a pool can turn all of a position into either token, so opening
    one is agreeing to buy both."""
    pair = (token0.lower(), token1.lower())
    return [Swap(via=via, token_in=a, token_out=b, position=True) for a, b in (pair, pair[::-1])]


def router_function(
    name: str, args: tuple[Any, ...], to: str, recipient: str | None
) -> tuple[list[Swap], list[Exit]]:
    """A SwapRouter or SwapRouter02 call."""
    router = recipient in (to, ADDRESS_THIS)
    p = args[0] if args and isinstance(args[0], tuple) else args
    if name in ("exactInputSingle", "exactOutputSingle"):
        first, second = int(p[-3]), int(p[-2])  # the last field is a price limit
        sold, least = (first, second) if name == "exactInputSingle" else (second, first)
        return [_swap(name, p[0], p[1], sold, least, router)], []
    if name == "exactInput":
        return [_swap(name, *_path(p[0]), int(p[-2]), int(p[-1]), router)], []
    if name == "exactOutput":  # its path runs from the output to the input
        last, first_token = _path(p[0])
        return [_swap(name, first_token, last, int(p[-1]), int(p[-2]), router)], []
    if name == "swapExactTokensForTokens":
        return [_swap(name, p[2][0], p[2][-1], int(p[0]), int(p[1]), router)], []
    if name == "swapTokensForExactTokens":
        return [_swap(name, p[2][0], p[2][-1], int(p[1]), int(p[0]), router)], []
    if name == "mint":
        return _position(name, p[0], p[1]), []
    if name == "unwrapWETH9":
        return [], [Exit(token=WRAPPED, minimum=str(int(p[0])))]
    if name == "sweepToken":
        return [], [Exit(token=p[0].lower(), minimum=str(int(p[1])))]
    return [], []


def router_command(command: int, name: str, payload: bytes) -> tuple[list[Swap], list[Exit]]:
    """A Universal Router command. A swap that cannot be read is still reported as a swap."""
    try:
        if command in (0x00, 0x01, 0x08, 0x09):
            path_type = "bytes" if command < 0x08 else "address[]"
            recipient, first, second, path, *_ = abi_decode(
                ["address", "uint256", "uint256", path_type, "bool"], payload
            )
            ends: tuple[str, str] = _path(path) if command < 0x08 else (path[0], path[-1])
            exact_out = command in (0x01, 0x09)
            if command == 0x01:
                ends = ends[::-1]
            sold, least = (second, first) if exact_out else (first, second)
            return [_swap(name, *ends, sold, least, recipient.lower() == ADDRESS_THIS)], []
        if command in (0x04, 0x05):  # SWEEP / TRANSFER (token, recipient, minimum or value)
            token, _, least = abi_decode(["address", "address", "uint256"], payload)
            minimum = least if command == 0x04 else 0
            return [], [Exit(token=token.lower(), minimum=str(minimum))]
        if command == 0x0C:  # UNWRAP_WETH(recipient, minimum)
            _, least = abi_decode(["address", "uint256"], payload)
            return [], [Exit(token=WRAPPED, minimum=str(least))]
        if command == 0x10:
            actions, params = abi_decode(["bytes", "bytes[]"], payload)
            return v4_plan(actions, list(params)), []
    except UNREADABLE:
        return [Swap(via=name)], []
    return [], []


def _v4_minimum(action: int, param: bytes) -> int | None:
    """The minimum inside a v4 exact-input swap, or None when its layout is not the one known
    here: newer routers add fields, and a misread minimum would be a false statement."""
    words = [int.from_bytes(param[i : i + 32]) for i in range(0, len(param) - 31, 32)]
    # (PoolKey, zeroForOne, amountIn, amountOutMinimum, hookData): 9 words, hookData last.
    if action == 0x06 and len(words) > 9 and words[0] == 32 and words[9] == 9 * 32:
        return words[8]
    # (currencyIn, path, amountIn, amountOutMinimum): 4 words, the path second.
    if action == 0x07 and len(words) > 4 and words[0] == 32 and words[2] == 4 * 32:
        return words[4]
    return None


def v4_positions(actions: bytes, params: list[bytes]) -> list[Swap]:
    """Actions that add liquidity. MINT_POSITION and MINT_POSITION_FROM_DELTAS start with the
    pool's two tokens; the two INCREASE_LIQUIDITY actions only name a position."""
    found: list[Swap] = []
    for action, param in zip(actions, params, strict=True):
        if action in (0x02, 0x05):
            found += _position("MINT", *abi_decode(["address", "address"], param))
        elif action in (0x00, 0x04):
            found.append(Swap(via="INCREASE_LIQUIDITY", position=True))
    return found


def v4_plan(actions: bytes, params: list[bytes]) -> list[Swap]:
    """A v4 plan as one trade: what it settles against what it takes."""
    if not V4_SWAPS & set(actions):
        return []
    paid: list[tuple[str, int]] = []
    taken: list[tuple[str, int | None, bool]] = []
    inner = [_v4_minimum(a, p) for a, p in zip(actions, params, strict=True) if a in V4_SWAPS]
    # Several swaps can be hops of one route, so only a single swap's minimum is the plan's.
    own = inner[0] if len(inner) == 1 else None
    for action, param in zip(actions, params, strict=True):
        if action in (0x0B, 0x0C, 0x0F):  # SETTLE, SETTLE_ALL, TAKE_ALL (currency, amount)
            currency, value = abi_decode(["address", "uint256"], param)
            if action == 0x0F:
                taken.append((currency.lower(), max(value, own or 0) or own, False))
            else:
                paid.append((currency.lower(), value))
        elif action == 0x0E:  # TAKE(currency, recipient, amount)
            currency, recipient, _ = abi_decode(["address", "address", "uint256"], param)
            taken.append((currency.lower(), own, recipient.lower() == ADDRESS_THIS))
    if len({c for c, _ in paid}) != 1 or not taken:
        return [Swap(via="V4_SWAP")]
    amounts = [v for _, v in paid]
    # SETTLE with 0 means "whatever is owed", which is not a limit.
    limit = None if any(v == 0 or v >= SENTINEL_FROM for v in amounts) else str(sum(amounts))
    return [
        Swap(
            via="V4_SWAP",
            token_in=paid[0][0],
            token_out=token,
            amount_in=limit if index == 0 else "0",
            min_out=None if least is None else str(least),
            to_router=router,
        )
        for index, (token, least, router) in enumerate(taken)
    ]


@dataclass
class Trade:
    """All the swaps of a payload taken together."""

    # Token -> the most that can be sold of it, None when unlimited or unreadable.
    sold: dict[str, int | None] = field(default_factory=dict)
    bought: set[str] = field(default_factory=set)
    unreadable: bool = False
    # Output that no step takes out of the router: anyone can take it afterwards.
    left_behind: set[str] = field(default_factory=set)
    # Bought token -> the least the signer accepts; None when it could not be read.
    minimum: dict[str, int | None] = field(default_factory=dict)
    unprotected: bool = False


def trade(swaps: tuple[Swap, ...], exits: tuple[Exit, ...], wrapped: str | None) -> Trade:
    result = Trade()
    swaps = tuple(s for s in swaps if s.token_in or not s.position)
    leaving: dict[str, int] = {}
    for step in exits:
        token = wrapped if step.token == WRAPPED else step.token
        if token is not None:
            leaving[token] = max(leaving.get(token, 0), int(step.minimum))
    used = {s.token_in for s in swaps}
    made = {s.token_out for s in swaps if s.to_router}
    for swap in swaps:
        if swap.token_in is None or swap.token_out is None:
            result.unreadable = True
            continue
        if swap.token_in not in made:
            before = result.sold.get(swap.token_in, 0)
            more = None if swap.amount_in is None else int(swap.amount_in)
            result.sold[swap.token_in] = None if before is None or more is None else before + more
        if swap.to_router and swap.token_out in used:
            continue  # a hop: the next swap spends it
        token = swap.token_out
        result.bought.add(token)
        if swap.to_router and token not in leaving:
            result.left_behind.add(token)
        own = None if swap.min_out is None else int(swap.min_out)
        exit_minimum = leaving.get(token, 0) if swap.to_router else 0
        if own == 0 and not exit_minimum:
            result.unprotected = True
        known = result.minimum.get(token, 0)
        if swap.to_router and exit_minimum:
            result.minimum[token] = max(known or 0, exit_minimum)
        else:
            result.minimum[token] = None if known is None or own is None else known + own
    # Trades that feed each other in a circle end nowhere that can be shown.
    result.unreadable = result.unreadable or (bool(swaps) and not (result.bought and result.sold))
    return result


__all__ = ["NATIVE", "Exit", "Swap", "Trade", "router_command", "router_function", "trade"]
