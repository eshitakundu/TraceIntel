"""What listed tokens are worth, from Chainlink's Feed Registry, read at the pinned block.

A price only ever tightens a verdict. Only tokens on the short list are priced, each found by
its address. A missing, stale or odd price means no price: the report says so and no rule
compares values. Ethereum only, since the registry exists nowhere else TraceIntel supports.
"""

import asyncio
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from eth_abi.abi import decode as abi_decode
from eth_abi.exceptions import DecodingError

from app.blockchain.exposure_analyzer import decode_uint
from app.blockchain.rpc_client import RpcClient, RpcError
from app.models.blockchain import Evidence
from app.presign.intents import selector
from app.presign.reads import DECIMALS, arg
from app.presign.tokens import NATIVE, REGISTRY

if TYPE_CHECKING:
    from app.presign.simulation import Simulation

FEED_REGISTRY = "0x47fb2585d2c56fe188d0e6ec628a38b74fceeedf"
LATEST_ROUND = selector("latestRoundData(address,address)")
USD = "0x0000000000000000000000000000000000000348"
ETH, BTC = "0x" + "ee" * 20, "0x" + "bb" * 20
# Every registry feed against USD used here answers with 8 decimals.
FEED_DECIMALS = 8
# The slowest feeds update daily; an older answer means the feed has stopped.
MAX_AGE = 26 * 3600
MAX_PRICED = 8


def feed_base(token: str) -> str | None:
    """What the registry calls a token, or None when it isn't a listed one."""
    listed = REGISTRY[1]
    if token in (NATIVE, listed["weth"]):
        return ETH
    if token == listed["wbtc"]:
        return BTC
    return token if token in listed.values() else None


@dataclass(frozen=True)
class Prices:
    """Token address (the zero address for ETH) -> dollars for one base unit."""

    per_unit: dict[str, float] = field(default_factory=dict)
    # The same for one whole token, to show.
    whole: dict[str, float] = field(default_factory=dict)

    def value(self, amounts: dict[str, int]) -> float | None:
        """The total in dollars, or None unless every token has a price."""
        if not amounts or any(token not in self.per_unit for token in amounts):
            return None
        return sum(units * self.per_unit[token] for token, units in amounts.items())


async def read_prices(
    rpc: RpcClient, tokens: Iterable[str], tag: Any, now: int
) -> tuple[Prices, Evidence]:
    wanted = {t: base for t in dict.fromkeys(tokens) if (base := feed_base(t))}
    raw: dict[str, dict[str, Any]] = {t: {} for t in list(wanted)[:MAX_PRICED]}

    async def read(token: str, name: str, to: str, data: str) -> None:
        try:
            raw[token][name] = await rpc.call("eth_call", [{"to": to, "data": data}, tag])
        except RpcError:
            raw[token][name] = None

    await asyncio.gather(
        *(read(t, "round", FEED_REGISTRY, LATEST_ROUND + arg(wanted[t]) + arg(USD)) for t in raw),
        *(read(t, "decimals", t, DECIMALS) for t in raw if t != NATIVE),
    )
    found: dict[str, float] = {}
    whole: dict[str, float] = {}
    for token, answers in raw.items():
        try:
            _, answer, _, updated, _ = abi_decode(
                ["uint80", "int256", "uint256", "uint256", "uint80"],
                bytes.fromhex(answers["round"][2:]),
            )
            decimals = 18 if token == NATIVE else int(decode_uint(answers["decimals"]))
        except (ValueError, TypeError, DecodingError):
            continue
        if answer > 0 and now - updated <= MAX_AGE and decimals <= 36:
            whole[token] = answer / 10**FEED_DECIMALS
            found[token] = whole[token] / 10**decimals
    evidence = Evidence(
        id="prices",
        source="Chainlink Feed Registry latestRoundData",
        description="Dollar prices of the listed tokens traded, at the pinned block",
        data_json=json.dumps({"registry": FEED_REGISTRY, "block": tag, "answers": raw}),
    )
    return Prices(found, whole), evidence


def exchanged(simulation: "Simulation | None") -> tuple[dict[str, int], dict[str, int]]:
    """Fungible amounts the signer gave and got when simulated; both empty when an NFT moved
    or nothing was measured, since an NFT has no price here."""
    given: dict[str, int] = {}
    got: dict[str, int] = {}
    if simulation is None or simulation.status != "ok":
        return given, got
    for change in simulation.changes:
        if change.kind == "nft":
            return {}, {}
        side = given if change.direction == "out" else got
        token = NATIVE if change.kind == "native" else (change.asset or "")
        side[token] = side.get(token, 0) + int(change.amount_raw)
    return given, got
