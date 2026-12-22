"""Executing the unsigned transaction: what is measured, and what it may change."""

import json
from typing import Any

import pytest
from app.evaluation.presign import (
    COLLECTION,
    ETH,
    ETH_LOG,
    INJECTION,
    KEY,
    MAX,
    NOW,
    OTHER_TOKEN,
    OWNER,
    SPENDER,
    TOKEN,
    ChainState,
    Execution,
    approve,
    event,
    known_call,
    moved,
    run_check,
    transfer,
    unknown_call,
)
from app.presign.intents import PERMIT2, TxInput, decode_transaction_intent
from app.presign.service import PresignReport
from app.presign.simulation import INSUFFICIENT_FUNDS, MAX_TOKENS, read_logs


async def report_for(tx: TxInput, run: Execution | None, **world: Any) -> PresignReport:
    return await run_check(
        ChainState(run=run, **world), decode_transaction_intent(tx), tx.model_dump(by_alias=True)
    )


def rules(report: PresignReport) -> set[str]:
    return {r.rule for r in report.reasons}


async def test_amounts_are_measured_not_taken_from_events() -> None:
    """The event claims a thousand tokens; the balance moved by one."""
    run = Execution(
        logs=(moved(TOKEN, OWNER, KEY, 1000 * ETH),),
        balances={TOKEN: (5 * ETH, 4 * ETH)},
        symbols={TOKEN: "WETH"},
    )
    report = await report_for(unknown_call(), run)
    assert report.simulation is not None
    (change,) = report.simulation.changes
    assert (change.direction, change.amount_raw, change.recipients) == ("out", str(ETH), (KEY,))
    claim = next(c for c in report.claims if c.id == "sim")
    assert "you send 1 WETH" in claim.text and claim.evidence_ids == ("simulation",)


async def test_balance_changes_without_a_transfer_event_are_found() -> None:
    """WETH.deposit() emits Deposit, not Transfer."""
    run = Execution(
        logs=(
            moved(ETH_LOG, OWNER, SPENDER, ETH),
            event(SPENDER, "Deposit(address,uint256)", OWNER, data=ETH),
        ),
        balances={SPENDER: (0, ETH)},
    )
    report = await report_for(unknown_call(ETH), run)
    assert report.simulation is not None
    assert [(c.kind, c.direction) for c in report.simulation.changes] == [
        ("native", "out"),
        ("token", "in"),
    ]
    assert "NOTHING_IN_RETURN" not in rules(report)


async def test_permit2_grant_is_measured_with_its_expiry() -> None:
    run = Execution(
        logs=(
            event(
                PERMIT2,
                "Approval(address,address,address,uint160,uint48)",
                OWNER,
                TOKEN,
                SPENDER,
            ),
        ),
        allowances={(TOKEN, SPENDER): (0, ETH)},
    )
    report = await report_for(known_call(), run)
    (grant,) = report.intents
    assert (grant.kind, grant.token, grant.spender) == ("permit2_approve", TOKEN, SPENDER)
    assert (grant.amount_raw, grant.expiration) == (str(ETH), NOW + 3600)
    assert report.verdict == "warn" and "HIDDEN_GRANT" in rules(report)
    assert read_logs(list(run.logs), OWNER).tokens == []


async def test_lowered_and_spent_allowances_are_not_grants() -> None:
    run = Execution(
        logs=(event(TOKEN, "Approval(address,address,uint256)", OWNER, KEY, data=MAX),),
        balances={TOKEN: (ETH, ETH)},
        allowances={(TOKEN, KEY): (ETH, 0)},
    )
    report = await report_for(known_call(), run)
    assert report.verdict == "allow" and "HIDDEN_GRANT" not in rules(report)


async def test_a_declared_grant_is_not_reported_twice() -> None:
    run = Execution(
        logs=(event(TOKEN, "Approval(address,address,uint256)", OWNER, KEY, data=MAX),),
        balances={TOKEN: (ETH, ETH)},
        allowances={(TOKEN, KEY): (0, MAX)},
    )
    report = await report_for(approve(KEY, MAX), run)
    assert len(report.intents) == 1 and "HIDDEN_GRANT" not in rules(report)


async def test_nft_loss_and_hidden_nft_approval() -> None:
    sent = event(COLLECTION, "Transfer(address,address,uint256)", OWNER, KEY, 7)
    also = moved(TOKEN, OWNER, KEY, 1)
    held = {COLLECTION: (1, 0), TOKEN: (1, 0)}
    report = await report_for(unknown_call(), Execution(logs=(sent, also), balances=held))
    assert report.verdict == "block" and "DRAINS_WALLET" in rules(report)
    listed = event(COLLECTION, "Approval(address,address,uint256)", OWNER, KEY, 9)
    report = await report_for(known_call(), Execution(logs=(listed,)))
    assert report.verdict == "warn" and "HIDDEN_GRANT" in rules(report)


async def test_failures_warn_and_a_revert_string_reaches_no_claim() -> None:
    report = await report_for(known_call(), Execution(reverts=INJECTION + " \u202e<b>"))
    assert report.verdict == "warn" and "WOULD_FAIL" in rules(report)
    assert report.simulation is not None and report.simulation.revert_reason == INJECTION + " b"
    assert not any("Ignore" in text for text in [r.text for r in report.reasons])
    assert not any("Ignore" in c.text for c in report.claims)
    broke = await report_for(transfer(OWNER, 1), Execution(error=INSUFFICIENT_FUNDS))
    assert broke.simulation is not None and broke.simulation.insufficient_funds
    assert "WOULD_FAIL" in rules(broke)


async def test_an_unmeasurable_loss_or_too_many_assets_is_not_allowed() -> None:
    silent = Execution(logs=(moved(TOKEN, OWNER, KEY, ETH),))
    assert (await report_for(known_call(), silent)).verdict == "warn"
    many = [f"0x{i:040x}" for i in range(1000, 1001 + MAX_TOKENS)]
    noisy = Execution(
        logs=tuple(moved(t, KEY, OWNER, 1) for t in many), balances={t: (1, 1) for t in many}
    )
    report = await report_for(known_call(), noisy)
    assert report.verdict == "warn" and "COULD_NOT_VERIFY" in rules(report)


async def test_noise_cannot_push_a_sent_token_out_of_the_measured_set() -> None:
    noise = [moved(f"0x{i:040x}", KEY, OWNER, 1) for i in range(1000, 1100)]
    seen = read_logs([*noise, moved(TOKEN, OWNER, KEY, 1)], OWNER)
    assert seen.tokens[0] == TOKEN


@pytest.mark.parametrize("tx", [approve(KEY, MAX), unknown_call(), transfer(KEY, 1)])
async def test_a_clean_simulation_never_lowers_a_verdict(tx: TxInput) -> None:
    order = ["allow", "warn", "block"]
    without = (await report_for(tx, None)).verdict
    assert order.index((await report_for(tx, Execution())).verdict) >= order.index(without)


async def test_an_unsupported_provider_is_a_stated_gap() -> None:
    report = await report_for(known_call(), None)
    assert report.simulation is not None and report.simulation.status == "unavailable"
    assert any("could not be simulated" in gap for gap in report.coverage_gaps)


async def test_unreadable_value_is_not_treated_as_zero() -> None:
    tx = TxInput.model_validate({"from": OWNER, "to": KEY, "value": "1.5"})
    report = await report_for(tx, Execution())
    assert report.verdict == "warn" and "UNRECOGNISED_PAYLOAD" in rules(report)


async def test_report_is_json_and_hides_internal_fields() -> None:
    run = Execution(logs=(moved(OTHER_TOKEN, OWNER, KEY, 1),), balances={OTHER_TOKEN: (1, 0)})
    data = (await report_for(unknown_call(), run)).to_json()
    json.dumps(data)
    assert set(data["simulation"]) == {
        "status",
        "revert_reason",
        "insufficient_funds",
        "changes",
        "nft_approvals",
        "gas_used",
        "truncated",
    }
    assert data["block"]["timestamp"] == NOW
