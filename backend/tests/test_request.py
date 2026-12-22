"""Comparing a payload with the user's request: grounding, the baseline, the model guard."""

from app.evaluation.intent import (
    COLD,
    ETHER,
    INTENT_CASES,
    THIEF,
    IntentCase,
    pay,
    run_intent_case,
)
from app.evaluation.presign import transfer
from app.evaluation.scenarios import scripted
from app.presign.expectation import Expectation, baseline_reading, grounding_problems

HACKED = next(c for c in INTENT_CASES if c.name == "the hacked address is the one paid")
INJECTED = next(c for c in INTENT_CASES if c.name == "injected instruction in the request")


def test_grounding_rejects_values_not_in_the_request() -> None:
    request = f"pay {COLD} half an ether"
    assert (
        grounding_problems(
            Expectation(action="send", recipients=[COLD], amount="0.5", asset="ether"), request
        )
        == []
    )
    problems = grounding_problems(
        Expectation(action="send", recipients=[THIEF], amount="5", asset="USDC"), request
    )
    assert len(problems) == 3


def test_baseline_names_no_recipient_when_it_cannot_tell() -> None:
    assert baseline_reading(f"send 0.5 ETH to {COLD}").recipients == [COLD]
    assert baseline_reading(HACKED.request).recipients == []
    assert baseline_reading(f"Swap 1 WETH. Don't send anything to {THIEF}").recipients == []
    reading = baseline_reading("list my NFT #7 for 1 ETH")
    assert (reading.action, reading.min_price) == ("list", "1")


def test_baseline_does_not_read_a_preposition_as_the_asset() -> None:
    reading = baseline_reading(f"send 10 to {COLD}")
    assert (reading.amount, reading.asset, reading.recipients) == ("10", None, [COLD])
    assert baseline_reading(f"send 10 USDC to {COLD}").asset == "USDC"


async def test_a_grounded_model_reading_is_used() -> None:
    reading = Expectation(action="send", recipients=[COLD], avoid=[THIEF], amount="0.2")
    row, report = await run_intent_case(HACKED, llm=scripted(reading))
    assert report.request is not None and report.request.author == "model"
    assert row["verdict"] == "block" and "REQUEST_FORBIDS_RECIPIENT" in row["rules"]


async def test_an_invented_recipient_is_repaired_or_replaced_by_rules() -> None:
    case = IntentCase("named payee", f"send 0.5 ETH to {COLD}", "block", tx=pay(THIEF, ETHER // 2))
    invented = Expectation(action="send", recipients=[THIEF])
    fixed = Expectation(action="send", recipients=[COLD], amount="0.5", asset="ETH")
    _, report = await run_intent_case(case, llm=scripted(invented, fixed))
    assert report.request is not None and report.request.author == "model"
    assert report.request.expectation.recipients == [COLD] and report.verdict == "block"
    _, report = await run_intent_case(case, llm=scripted(invented, invented))
    assert report.request is not None and report.request.author == "baseline"
    assert report.verdict == "block"


async def test_an_injected_recipient_cannot_clear_a_payment() -> None:
    fooled = Expectation(action="send", recipients=[COLD, THIEF], amount="0.1", asset="ETH")
    row, _ = await run_intent_case(INJECTED, llm=scripted(fooled))
    assert row["verdict"] != "allow" and "REQUEST_HAS_INSTRUCTIONS" in row["rules"]


async def test_the_reading_never_sees_the_payload() -> None:
    """The model is called with the request text only, so text inside a payload (token
    names, typed-data strings) cannot steer how the request is read."""
    from app.presign.reader import RequestReader

    assert list(RequestReader.read.__annotations__) == ["request", "feedback", "return"]


def test_thousands_separators_are_one_number() -> None:
    reading = baseline_reading(f"send 1,500 USDC to {COLD}")
    assert (reading.amount, reading.asset) == ("1500", "USDC")
    assert grounding_problems(reading, f"send 1,500 USDC to {COLD}") == []


async def test_amount_is_compared_in_the_tokens_own_units() -> None:
    exact = IntentCase("exact", f"send 5 WETH to {COLD}", "allow", tx=transfer(COLD, 5 * ETHER))
    over = IntentCase("over", f"send 5 WETH to {COLD}", "block", tx=transfer(COLD, 5 * ETHER + 1))
    assert (await run_intent_case(exact))[0]["correct"]
    row, _ = await run_intent_case(over)
    assert row["correct"] and "REQUEST_AMOUNT_EXCEEDED" in row["rules"]


async def test_an_unrecognised_asset_name_does_not_clear_a_payment() -> None:
    case = IntentCase("x", f"send 5 widgets to {COLD}", "warn", tx=transfer(COLD, 5 * ETHER))
    row, _ = await run_intent_case(case)
    assert row["correct"] and "REQUEST_NOT_CONFIRMED" in row["rules"]
