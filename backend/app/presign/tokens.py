"""Which token a name means. A contract chooses its own symbol, so "USDC" in a request is
matched to the address the real one has, never to a contract that calls itself USDC."""

import json
from pathlib import Path
from typing import Literal

NATIVE = "0x" + "00" * 20
NATIVE_NAMES = {1: frozenset({"eth", "ether"}), 143: frozenset({"mon"})}
ALL_NATIVE = frozenset().union(*NATIVE_NAMES.values())
WRAPPED = {1: "weth", 143: "wmon"}
_LISTED = json.loads(Path(__file__).with_name("token_registry.json").read_text())
REGISTRY: dict[int, dict[str, str]] = {int(k): v for k, v in _LISTED.items() if k.isdigit()}
# Names that mean one well-known asset, whether or not its address is listed on every chain.
TICKERS = frozenset(name for listed in REGISTRY.values() for name in listed) | frozenset(
    "usdc usdt dai weth wbtc wsteth steth reth cbeth cbbtc link uni aave mkr ldo usds usde "
    "frax lusd gho pyusd wmon".split()
)

Match = Literal["yes", "no", "unknown"]


def recognised(token: str, chain_id: int) -> bool:
    return token == NATIVE or token in REGISTRY.get(chain_id, {}).values()


def is_wrapped(token: str | None, chain_id: int) -> bool:
    return token is not None and token == REGISTRY.get(chain_id, {}).get(WRAPPED.get(chain_id, ""))


def matches(
    asked: str | None,
    token: str | None,
    symbol: str | None,
    chain_id: int,
    wrapped_too: bool = False,
) -> Match:
    """Whether `token` (None or the zero address for native currency) is the asset `asked`
    names. "unknown" when only the token's own word supports it. With `wrapped_too`, ETH and
    WETH count as the same asset, as they do to a router."""
    name = (asked or "").lower()
    if not name:
        return "unknown"
    native = token is None or token == NATIVE
    if name.startswith("0x"):
        return "yes" if token == name else "no"
    if wrapped_too and (name in NATIVE_NAMES.get(chain_id, ()) or name == WRAPPED.get(chain_id)):
        if native or is_wrapped(token, chain_id):
            return "yes"
    if name in ALL_NATIVE:
        return "yes" if native and name in NATIVE_NAMES.get(chain_id, ()) else "no"
    if name in REGISTRY.get(chain_id, {}):
        return "yes" if token == REGISTRY[chain_id][name] else "no"
    if native:
        return "no" if name in TICKERS else "unknown"
    own = (symbol or "").lower()
    other = own in TICKERS or recognised(token or "", chain_id)
    return "no" if name in TICKERS and other and own != name else "unknown"
