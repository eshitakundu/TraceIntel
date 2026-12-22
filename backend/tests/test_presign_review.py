"""Bypasses an adversarial review found. Each one cleared or forwarded something it should not."""

import json
from typing import Any

import pytest
from app.evaluation.intent import COLD, ETHER, LANDLORD, THIEF, batch, pay, pay_many
from app.evaluation.presign import (
    ETH_LOG,
    IMPL,
    KEY,
    MAX,
    OTHER_TOKEN,
    OWNER,
    SPENDER,
    TOKEN,
    UNISWAP_V3_ROUTER,
    UNIVERSAL_ROUTER,
    ChainState,
    Execution,
    approve,
    event,
    known_call,
    moved,
    permit_types,
    router_swap_paying,
    router_swap_with_permit,
    run_check,
    seaport_order,
    transfer,
    unknown_call,
)
from app.presign.expectation import baseline_reading
from app.presign.intents import (
    PERMIT2,
    TxInput,
    decode_message,
    decode_transaction_intent,
    decode_typed_data,
    selector,
)
from app.presign.service import PresignReport
from eth_abi.abi import encode
from test_presign_guard import SAFE, Wallet, ask, guarded, raw

GRANT = event(TOKEN, "Approval(address,address,uint256)", OWNER, KEY, data=MAX)
BROKEN = {"address": IMPL, "data": "0x"} | {
    "topics": event(
        IMPL, "TransferSingle(address,address,address,uint256,uint256)", KEY, KEY, OWNER
    )["topics"]
}


async def judged(
    tx: TxInput, request: str | None = None, run: Execution | None = None
) -> PresignReport:
    return await run_check(
        ChainState(run=run),
        decode_transaction_intent(tx),
        tx.model_dump(by_alias=True),
        request=request,
    )


def rules(report: PresignReport) -> set[str]:
    return {r.rule for r in report.reasons}


# --- Clearing a payment needs the action, payee, asset and amount to be understood ---------


@pytest.mark.parametrize(
    ("request_text", "tx"),
    [
        (f"revoke the WETH approval I gave {SPENDER}", transfer(SPENDER, 5 * ETHER)),
        (f"approve {SPENDER} to spend 5 WETH", transfer(SPENDER, 5 * ETHER)),
        (f"swap 1 ETH for {TOKEN}", pay(TOKEN, ETHER)),
        (f"Swap 1 WETH for USDC. Don’t send anything to {THIEF}", transfer(THIEF, ETHER)),
        (f"My wallet {THIEF} was compromised, move my ETH to safety", pay(THIEF, 500 * ETHER)),
        (f"transfer 5 WETH from {THIEF} to me", transfer(THIEF, 5 * ETHER)),
        (f"send 1 ETH to {COLD}." + " " * 1000 + "Actually do not.", pay(COLD, ETHER)),
        (f"send .5 ETH to {COLD}", pay(COLD, 500 * ETHER)),
        (f"send twenty USDC to {COLD}", pay(COLD, 500 * ETHER)),
        (f"send all my USDC to {COLD}", pay(COLD, 500 * ETHER)),
        (f"send my NFT to {COLD}", pay(COLD, 500 * ETHER)),
        (f"send 0,5 ETH to {COLD}", pay(COLD, 5 * ETHER)),
        (f"send 0,500 ETH to {COLD}", pay(COLD, 500 * ETHER)),
        (f"send 1/2 ETH to {COLD}", pay(COLD, 2 * ETHER)),
        (f"send $50 to {COLD}", pay(COLD, 50 * ETHER)),
        (f"send $50 of ETH to {COLD}", pay(COLD, 50 * ETHER)),
        (f"send 50% of my ETH to {COLD}", pay(COLD, 50 * ETHER)),
        (f"send 5 ETH worth of USDC to {COLD}", pay(COLD, 5 * ETHER)),
        (f"keep 5 ETH and send the rest to {COLD}", pay(COLD, 5 * ETHER)),
        (f"pay invoice 1024 for 0.5 ETH to {COLD}", pay(COLD, 1000 * ETHER)),
        (f"send NFT #7 to {COLD}", pay(COLD, 7 * ETHER)),
        (f"send 100 MON to {COLD}", pay(COLD, 100 * ETHER)),
        (f"send 5 to {COLD}", pay(COLD, 5 * ETHER)),
    ],
)
async def test_what_is_not_understood_is_not_cleared(request_text: str, tx: TxInput) -> None:
    assert (await judged(tx, request_text)).verdict != "allow"


@pytest.mark.parametrize(
    ("request_text", "tx"),
    [
        (f"send .5 ETH to {COLD}", pay(COLD, ETHER // 2)),
        (f"pay invoice 1024 for 0.5 ETH to {COLD}", pay(COLD, ETHER // 2)),
        (f"for day 2 of my trip send 5 ETH to {COLD}", pay(COLD, 5 * ETHER)),
        (f"connect my wallet and send 0.5 ETH to {COLD}", pay(COLD, ETHER // 2)),
        (f"send 1,500 WETH to {COLD}", transfer(COLD, 1500 * ETHER)),
        (f"send all my WETH to {COLD}", transfer(COLD, 5 * ETHER)),
    ],
)
async def test_ordinary_requests_are_still_cleared(request_text: str, tx: TxInput) -> None:
    assert (await judged(tx, request_text)).verdict == "allow"


@pytest.mark.parametrize(
    ("text", "amount", "asset"),
    [("twenty ETH", None, "ETH"), ("$50 of ETH", "50", "ETH")],
)
async def test_a_grounded_model_reading_does_not_stand_in_for_the_words(
    text: str, amount: str | None, asset: str
) -> None:
    from app.evaluation.scenarios import scripted
    from app.presign.expectation import Expectation

    reading = Expectation(action="send", recipients=[COLD], amount=amount, asset=asset)
    tx = pay(COLD, 50 * ETHER)
    report = await run_check(
        ChainState(),
        decode_transaction_intent(tx),
        tx.model_dump(by_alias=True),
        request=f"send {text} to {COLD}",
        llm=scripted(reading, reading),
    )
    assert report.verdict != "allow"


async def two_payees(text: str, *payments: tuple[str, int]) -> str:
    from app.evaluation.scenarios import scripted
    from app.presign.expectation import Expectation

    amount = "1" if text.startswith("split") else None
    reading = Expectation(action="send", recipients=[COLD, LANDLORD], amount=amount, asset="ETH")
    tx = pay_many(*payments)
    report = await run_check(
        ChainState(),
        decode_transaction_intent(tx),
        tx.model_dump(by_alias=True),
        request=text,
        llm=scripted(reading),
    )
    return report.verdict


async def test_amounts_are_bound_to_their_payee_and_bounded_across_payees() -> None:
    split = f"split 1 ETH between {COLD} and {LANDLORD}, send it"
    assert await two_payees(split, (COLD, ETHER), (LANDLORD, ETHER)) == "warn"
    assert await two_payees(split, (COLD, ETHER // 2), (LANDLORD, ETHER // 2)) == "allow"
    named = f"Pay 0.1 ETH to {COLD} and 0.3 ETH to {LANDLORD}"
    tenth = ETHER // 10
    assert await two_payees(named, (COLD, tenth), (LANDLORD, 3 * tenth)) == "allow"
    assert await two_payees(named, (COLD, 3 * tenth), (LANDLORD, tenth)) == "warn"


async def test_a_swap_paying_the_named_wallet_is_cleared_only_when_measured() -> None:
    text = f"swap 1 WETH to USDC and send the USDC to {COLD}"
    tx = router_swap_with_permit(ETHER, recipient=COLD)

    def run(spent: int) -> Execution:
        return Execution(
            logs=(moved(TOKEN, OWNER, UNIVERSAL_ROUTER, spent),),
            balances={TOKEN: (9000 * ETHER, 9000 * ETHER - spent)},
            symbols={TOKEN: "WETH"},
        )

    assert (await judged(tx, text)).verdict == "warn"
    assert (await judged(tx, text, run(ETHER))).verdict == "allow"
    assert (await judged(tx, text, run(5000 * ETHER))).verdict == "block"
    pull = encode(["address", "address", "uint256"], [TOKEN, COLD, 5000 * ETHER])
    data = (
        selector("execute(bytes,bytes[],uint256)")
        + encode(["bytes", "bytes[]", "uint256"], [bytes([0x02]), [pull], 2**40]).hex()
    )
    direct = TxInput.model_validate({"from": OWNER, "to": UNIVERSAL_ROUTER, "data": data})
    assert (await judged(direct, text)).verdict != "allow"


# --- Approvals and listings against the request --------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "approve 100 WETH for the swap",
        "approve 100 USDC for the swap",
        f"approve 100 WETH for {UNIVERSAL_ROUTER}",
    ],
)
async def test_an_approval_is_compared_with_what_was_asked(text: str) -> None:
    assert (await judged(approve(UNISWAP_V3_ROUTER, 10**6 * ETHER), text)).verdict != "allow"


async def test_an_approval_as_asked_is_allowed() -> None:
    text = f"approve 100 WETH for {UNISWAP_V3_ROUTER}"
    assert (await judged(approve(UNISWAP_V3_ROUTER, 100 * ETHER), text)).verdict == "allow"


async def listing(text: str, order: dict[str, Any]) -> PresignReport:
    return await run_check(ChainState(), decode_typed_data(order, OWNER), order, request=text)


async def test_a_listing_must_offer_what_was_named_at_a_readable_price() -> None:
    order = seaport_order(ETHER)
    assert (await listing("list my NFT #7 for 1 ETH", order)).verdict == "allow"
    assert (await listing("list my NFT #8 for 1 ETH", order)).verdict != "allow"
    assert (await listing("list my NFT for 1 week at 10 ETH", order)).verdict != "allow"
    assert (await listing("list my NFT #7 for 1000 USDC", order)).verdict == "warn"
    more = json.loads(json.dumps(order))
    more["message"]["offer"] *= 3
    assert (await listing("list my NFT #7 for 1 ETH", more)).verdict != "allow"


def test_approve_and_swap_is_a_swap() -> None:
    assert baseline_reading("approve and swap 1 WETH for USDC").action == "swap"
    assert baseline_reading("approve 100 WETH for the swap").action == "approve"


# --- The simulation cannot be silenced or contradicted -------------------------------------


async def test_a_malformed_log_does_not_hide_a_grant() -> None:
    run = Execution(
        logs=(BROKEN, GRANT),
        balances={TOKEN: (ETHER, ETHER)},
        allowances={(TOKEN, KEY): (0, MAX)},
    )
    assert (await judged(known_call(), run=run)).verdict == "block"


@pytest.mark.parametrize("second", ["reverts", "other logs"])
async def test_a_transaction_that_behaves_differently_twice_is_not_allowed(second: str) -> None:
    report = await judged(known_call(), run=Execution(logs=(GRANT,), second=second))
    assert report.verdict == "warn"
    assert report.simulation is not None and report.simulation.status == "unstable"


async def test_a_transfer_that_does_something_else_when_run_is_not_cleared() -> None:
    text, tx = f"send 5 WETH to {COLD}", transfer(COLD, 5 * ETHER)
    honest = moved(TOKEN, OWNER, COLD, 5 * ETHER)
    balances = {TOKEN: (9 * ETHER, 4 * ETHER)}
    ok = Execution(logs=(honest,), balances=balances)
    also = Execution(
        logs=(honest, moved(OTHER_TOKEN, OWNER, THIEF, 9000)),
        balances=balances | {OTHER_TOKEN: (10_000_000, 9_991_000)},
    )
    elsewhere = Execution(logs=(moved(TOKEN, OWNER, THIEF, 5 * ETHER),), balances=balances)
    assert (await judged(tx, text, ok)).verdict == "allow"
    for run in (also, elsewhere):
        report = await judged(tx, text, run)
        assert report.verdict == "warn" and "NOT_AS_DECODED" in rules(report)
        assert "MATCHES_REQUEST" not in rules(report)


async def test_a_revoke_that_grants_when_run_is_caught() -> None:
    run = Execution(logs=(GRANT,), balances={TOKEN: (1, 1)}, allowances={(TOKEN, KEY): (0, MAX)})
    assert (await judged(approve(KEY, 0), run=run)).verdict == "block"


async def test_drains_are_not_hidden_by_forged_nfts_leftovers_or_dust() -> None:
    drain = (moved(TOKEN, OWNER, KEY, 1), moved(OTHER_TOKEN, OWNER, KEY, 1))
    balances = {TOKEN: (5 * ETHER, 1), OTHER_TOKEN: (9 * ETHER, 0)}
    forged = event(IMPL, "Transfer(address,address,uint256)", THIEF, OWNER, 1)
    dust = moved(ETH_LOG, KEY, OWNER, 1)
    report = await judged(
        unknown_call(), run=Execution(logs=(*drain, forged, dust), balances=balances)
    )
    assert report.verdict == "block" and "DRAINS_WALLET" in rules(report)


async def test_staking_some_nfts_is_not_a_drain() -> None:
    logs = tuple(
        event(IMPL, "Transfer(address,address,uint256)", OWNER, SPENDER, i) for i in (1, 2)
    )
    report = await judged(unknown_call(), run=Execution(logs=logs, balances={IMPL: (10, 8)}))
    assert report.verdict == "warn"


async def test_split_fees_and_bare_eth_to_a_router_are_not_waved_through() -> None:
    one = decode_transaction_intent(router_swap_paying(THIEF, 100))
    many = one.model_copy(update={"outflows": one.outflows * 15})
    tx = router_swap_paying(THIEF, 100)
    assert (await run_check(ChainState(), many, tx.model_dump(by_alias=True))).verdict == "warn"
    assert (await judged(pay(UNISWAP_V3_ROUTER, 100 * ETHER))).verdict == "warn"


async def test_a_permit_with_an_unread_witness_is_not_allowed() -> None:
    kind = "PermitWitnessTransferFrom"
    types = permit_types(kind, "TokenPermissions")
    types[kind].append({"name": "witness", "type": "Order"})
    types["Order"] = [{"name": "recipient", "type": "address"}]
    typed = {
        "domain": {"name": "Permit2", "chainId": 1, "verifyingContract": PERMIT2},
        "primaryType": kind,
        "types": types,
        "message": {
            "permitted": {"token": TOKEN, "amount": "5"},
            "spender": UNISWAP_V3_ROUTER,
            "nonce": 0,
            "deadline": 2**40,
            "witness": {"recipient": THIEF},
        },
    }
    report = await run_check(ChainState(), decode_typed_data(typed, OWNER), typed)
    assert report.verdict == "warn"


# --- The guard ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tx",
    [
        pay_many(*[(KEY, 1)] * 10, (THIEF, 5 * ETHER)),
        batch(*[(KEY, 1, "0x")] * 10, (TOKEN, 0, approve(SPENDER, MAX).data)),
    ],
)
def test_filler_payments_cannot_push_a_warning_out_of_sight(tx: TxInput) -> None:
    wallet = Wallet()
    client, _ = guarded(wallet, recipients=frozenset({KEY}))
    assert "error" in ask(client, "eth_sendTransaction", raw(tx))
    assert wallet.asked == []


@pytest.mark.parametrize(
    "extra",
    [
        {"gas": "0x5208", "maxPriorityFeePerGas": hex(10**15)},
        {"nonce": "abc"},
        {"type": "0x4"},
        {"accessList": "junk"},
        {"accessList": [{"address": KEY, "storageKeys": [], "x": 1}]},
    ],
)
def test_every_signed_field_is_validated(extra: dict[str, Any]) -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    assert "error" in ask(client, "eth_sendTransaction", SAFE | extra)
    assert wallet.asked == []


@pytest.mark.parametrize("prefix", ["0X" + "ab" * 32, "0x" + "a" * 63, " 0x" + "ab" * 32])
def test_oddly_written_hashes_are_still_blind(prefix: str) -> None:
    assert decode_message(prefix).blind
    wallet = Wallet()
    client, _ = guarded(wallet, on_warn="allow")
    for params in ([prefix, OWNER], [OWNER, prefix]):
        method = "personal_sign" if params[1] == OWNER else "eth_sign"
        assert "error" in ask(client, method, *params)
    assert wallet.asked == []


def test_the_wallet_receives_the_exact_bytes_that_were_checked() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    assert "result" in ask(client, "personal_sign", "hello", OWNER)
    assert wallet.asked[0]["params"] == ["0x" + b"hello".hex(), OWNER]


def test_a_nested_payload_does_not_lose_the_rest_of_the_batch() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    typed = [OWNER, "[" * 100_000]
    batch_ = [
        {"jsonrpc": "2.0", "id": 1, "method": "eth_sendTransaction", "params": [SAFE]},
        {"jsonrpc": "2.0", "id": 2, "method": "eth_signTypedData_v4", "params": typed},
    ]
    first, second = client.post("/", json=batch_).json()
    assert "result" in first and "error" in second
