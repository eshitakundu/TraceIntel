"""Trades at a bad rate, by Chainlink prices. ETH is $3,100 and USDC $1 on the scripted chain."""

from dataclasses import replace

import pytest
from app.evaluation.presign import (
    ETH_LOG,
    OTHER_TOKEN,
    OWNER,
    SPENDER,
    TOKEN,
    USDC,
    ChainState,
    Execution,
    event,
    moved,
    run_check,
    unknown_call,
)
from app.presign.intents import Decoded, TxInput, decode_transaction_intent
from app.presign.prices import BTC, ETH, Prices, feed_base
from app.presign.rules import price_reasons
from app.presign.service import PresignReport
from app.presign.swaps import Swap
from app.presign.tokens import NATIVE, REGISTRY
from test_presign_review import swap, traded

ETHER, DOLLAR = 10**18, 10**6
WORLD = ChainState()


async def judged(tx: TxInput, world: ChainState, request: str | None = None) -> PresignReport:
    payload = tx.model_dump(by_alias=True)
    return await run_check(world, decode_transaction_intent(tx), payload, request=request)


def fired(report: PresignReport) -> dict[str, str]:
    return {r.rule: r.severity for r in report.reasons}


@pytest.mark.parametrize(
    ("received", "severity"),
    [(3100, None), (2800, None), (2780, "warn"), (1560, "warn"), (1540, "block"), (1, "block")],
)
async def test_what_comes_back_is_compared_with_what_was_given(
    received: int, severity: str | None
) -> None:
    run = traded(TOKEN, ETHER, USDC, received * DOLLAR)
    report = await judged(swap(least=received * DOLLAR), replace(WORLD, run=run))
    assert fired(report).get("BAD_RATE") == severity
    assert report.verdict == (severity or ("allow" if received >= 2480 else "warn"))
    claims = {c.id: c for c in report.claims}
    assert "$3,100.00" in claims["prices"].text and claims["prices"].evidence_ids == ("prices",)


@pytest.mark.parametrize(
    ("least", "flagged"), [(2500, False), (2470, True), (1, True)]
)  # 80% of $3,100 is $2,480
async def test_a_low_minimum_is_caught_without_a_simulation(least: int, flagged: bool) -> None:
    report = await judged(swap(least=least * DOLLAR), WORLD)
    assert ("LOW_MINIMUM_OUTPUT" in fired(report)) is flagged
    assert report.verdict == ("warn" if flagged else "allow")


async def test_a_plain_request_does_not_clear_a_bad_rate() -> None:
    run = traded(TOKEN, ETHER, USDC, 1000 * DOLLAR)
    report = await judged(swap(least=900 * DOLLAR), replace(WORLD, run=run), "swap 1 WETH for USDC")
    assert report.verdict == "block" and fired(report)["BAD_RATE"] == "block"


@pytest.mark.parametrize(
    "world",
    [
        replace(WORLD, price_age=27 * 3600),
        replace(WORLD, prices={ETH: 3100.0}),
        replace(WORLD, prices={ETH: 3100.0, USDC: 0.0}),
        replace(WORLD, prices={ETH: 3100.0, USDC: -1.0}),
    ],
)
async def test_without_every_price_nothing_is_claimed(world: ChainState) -> None:
    run = traded(TOKEN, ETHER, USDC, DOLLAR)
    report = await judged(swap(least=DOLLAR), replace(world, run=run))
    assert not {"BAD_RATE", "LOW_MINIMUM_OUTPUT"} & set(fired(report))
    assert report.verdict == "warn" and "RATE_NOT_CHECKED" in fired(report)
    assert any(gap.startswith("No price for") for gap in report.coverage_gaps)


async def test_an_unread_contract_that_gives_back_little_warns() -> None:
    """Not a swap that was read, so what it is for is unknown and it isn't blocked for this."""
    run = Execution(
        logs=(moved(TOKEN, OWNER, SPENDER, ETHER), moved(USDC, SPENDER, OWNER, DOLLAR)),
        balances={TOKEN: (9 * ETHER, 8 * ETHER), USDC: (0, DOLLAR)},
    )
    assert fired(await judged(unknown_call(), replace(WORLD, run=run)))["BAD_RATE"] == "warn"


async def test_a_native_payment_is_priced_as_ether() -> None:
    run = Execution(
        logs=(moved(ETH_LOG, OWNER, SPENDER, ETHER), moved(USDC, SPENDER, OWNER, DOLLAR)),
        balances={USDC: (0, DOLLAR)},
    )
    report = await judged(unknown_call(value=ETHER), replace(WORLD, run=run))
    assert "BAD_RATE" in fired(report)


async def test_only_listed_tokens_are_priced() -> None:
    assert feed_base(OTHER_TOKEN) is None
    assert feed_base(NATIVE) == feed_base(TOKEN) == ETH
    assert feed_base(REGISTRY[1]["wbtc"]) == BTC
    # A token that calls itself USDC at another address has no price.
    run = traded(TOKEN, ETHER, OTHER_TOKEN, 3100 * DOLLAR)
    report = await judged(swap(buy=OTHER_TOKEN), replace(WORLD, run=run))
    assert "BAD_RATE" not in fired(report)


async def test_an_nft_or_an_output_paid_elsewhere_is_not_a_bad_rate() -> None:
    bought = event(OTHER_TOKEN, "Transfer(address,address,uint256)", SPENDER, OWNER, 7)
    change = moved(USDC, SPENDER, OWNER, DOLLAR)
    spent = moved(TOKEN, OWNER, SPENDER, ETHER)
    balances = {TOKEN: (9 * ETHER, 8 * ETHER), USDC: (0, DOLLAR), OTHER_TOKEN: (0, 1)}
    run = Execution(logs=(spent, change, bought), balances=balances)
    report = await judged(unknown_call(), replace(WORLD, run=run))
    assert report.simulation is not None and any(c.kind == "nft" for c in report.simulation.gains)
    assert "BAD_RATE" not in fired(report)
    run = Execution(logs=(spent, change), balances=balances)
    report = await judged(swap(to="0x" + "c0" * 20), replace(WORLD, run=run))
    assert "SENDS_ASSETS" in fired(report) and "BAD_RATE" not in fired(report)


def test_an_unread_minimum_is_not_taken_for_a_low_one() -> None:
    def leg(buy: str, least: str | None) -> Swap:
        return Swap(
            via="x", token_in=TOKEN, token_out=buy, amount_in=str(ETHER), min_out=least,
            to_router=False,
        )  # fmt: skip

    prices = Prices({TOKEN: 3100 / ETHER, USDC: 1 / DOLLAR, NATIVE: 3100 / ETHER})
    legs = (leg(USDC, str(100 * DOLLAR)), leg(NATIVE, None))
    decoded = Decoded(source="transaction", status="no_approval", swaps=legs)
    assert [r.rule for r in price_reasons(decoded, 1, None, prices)] == ["RATE_NOT_CHECKED"]
    decoded = decoded.model_copy(update={"swaps": legs[:1]})
    assert [r.rule for r in price_reasons(decoded, 1, None, prices)] == ["LOW_MINIMUM_OUTPUT"]


async def test_a_simulated_rate_is_enough_when_the_minimum_is_not_priced() -> None:
    run = traded(TOKEN, ETHER, USDC, 3100 * DOLLAR)
    assert (await judged(swap(least=3000 * DOLLAR), replace(WORLD, run=run))).verdict == "allow"
    # No simulation and no feed: nothing shows the rate.
    report = await judged(swap(), replace(WORLD, prices={}))
    assert report.verdict == "warn" and "RATE_NOT_CHECKED" in fired(report)


async def test_prices_are_shown_by_the_lists_names() -> None:
    report = await judged(swap(), WORLD)
    claim = next(c.text for c in report.claims if c.id == "prices")
    assert claim == "Chainlink's on-chain feeds price USDC at $1.00, WETH at $3,100.00."
