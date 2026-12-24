"""Bypasses an adversarial review found. Each one cleared or forwarded something it should not."""

import json
from typing import Any

import pytest
from app.evaluation.intent import COLD, ETHER, LANDLORD, THIEF, batch, pay, pay_many
from app.evaluation.presign import (
    COLLECTION,
    ETH_LOG,
    IMPL,
    KEY,
    MAX,
    OTHER_TOKEN,
    OWNER,
    SIWE,
    SPENDER,
    TOKEN,
    UNISWAP_V3_ROUTER,
    UNIVERSAL_ROUTER,
    USDC,
    ChainState,
    Execution,
    account_batch,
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
    v4_liquidity,
    v4_mint,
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
from app.presign.outflows import split_types
from app.presign.rules import payload_reasons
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
        (f"send 1,500 WETH to {COLD}", transfer(COLD, 1500 * ETHER)),
        (f"send all my WETH to {COLD}", transfer(COLD, 5 * ETHER)),
    ],
)
async def test_ordinary_requests_are_still_cleared(request_text: str, tx: TxInput) -> None:
    assert (await judged(tx, request_text)).verdict == "allow"


@pytest.mark.parametrize(
    ("request_text", "value"),
    [
        (f"pay invoice 1024 for 0.5 ETH to {COLD}", ETHER // 2),
        (f"for day 2 of my trip send 5 ETH to {COLD}", 5 * ETHER),
        (f"connect my wallet and send 0.5 ETH to {COLD}", ETHER // 2),
        (f"send one and a half ETH to {COLD}", 3 * ETHER // 2),
        (f"send twenty five ETH to {COLD}", 25 * ETHER),
        (f"send 1 000 ETH to {COLD}", 1000 * ETHER),
        (f"I have 10 ETH, send {COLD} 1 ETH", ETHER),
    ],
)
async def test_an_honest_payment_in_other_words_warns_but_never_blocks(
    request_text: str, value: int
) -> None:
    assert (await judged(pay(COLD, value), request_text)).verdict == "warn"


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
    assert await two_payees(split, (COLD, ETHER // 2), (LANDLORD, ETHER // 2)) == "warn"
    named = f"Pay 0.1 ETH to {COLD} and 0.3 ETH to {LANDLORD}"
    tenth = ETHER // 10
    assert await two_payees(named, (COLD, tenth), (LANDLORD, 3 * tenth)) == "allow"
    assert await two_payees(named, (COLD, 3 * tenth), (LANDLORD, tenth)) == "block"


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
    named = f"list my NFT #7 from {COLLECTION} for 1 ETH"
    assert (await listing(named, order)).verdict == "allow"
    assert (await listing(named.replace("#7", "#8"), order)).verdict != "allow"
    assert (await listing(named.replace(COLLECTION, OTHER_TOKEN), order)).verdict != "allow"
    # Every collection has a #7.
    assert (await listing("list my NFT #7 for 1 ETH", order)).verdict == "warn"
    assert (await listing("list my NFT for 1 week at 10 ETH", order)).verdict != "allow"
    assert (await listing("list my NFT #7 for 1000 USDC", order)).verdict == "warn"
    more = json.loads(json.dumps(order))
    more["message"]["offer"] *= 3
    assert (await listing(named, more)).verdict != "allow"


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
    assert "result" in ask(client, "personal_sign", SIWE, OWNER)
    assert wallet.asked[0]["params"] == ["0x" + SIWE.encode().hex(), OWNER]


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


# --- Second review: only a request understood in full may clear anything -------------------


@pytest.mark.parametrize(
    "text",
    [
        "I have 10 ETH, send {} 5 ETH",
        "My balance is 5 ETH. Pay {} 1 ETH",
        "send half my 5 ETH to {}",
        "send 10% of my 5 ETH to {}",
        "send a third of my 5 ETH to {}",
        "send point five ETH to {}",
        "send 0\u00b75 ETH to {}",
        "send 0\uff0c5 ETH to {}",
        "send ETH to {} until I have 5 ETH left",
        "send ETH to {} leaving 5 ETH in my wallet",
        "send everything over 5 ETH to {}",
        "top up {} to 5 ETH",
        "send 5 ETH in USDC to {}",
        "send all my ETH staking rewards to {}",
        "Should I send 5 ETH to {}?",
        "send 5 ETH to {}?",
        "What happens if I send 5 ETH to {}",
        "Did I already send 5 ETH to {}",
        "cancel the transfer of 5 ETH to {}",
        "ask me before you send 5 ETH to {}",
        "If ETH goes above $5000, send 5 ETH to {}",
        "send 5 ETH to {} tomorrow",
        "send 5 ETH to {} if he confirms",
        "send 5 ETH each to {}",
        "send 5 ETH to my old wallet {}",
        "send -5 ETH to {}",
    ],
)
async def test_a_fragment_that_matches_is_not_a_match(text: str) -> None:
    report = await judged(pay(COLD, 5 * ETHER), text.format(COLD))
    assert report.verdict != "allow" and "MATCHES_REQUEST" not in rules(report)


@pytest.mark.parametrize(
    "text",
    [
        "Send 5 ETH to {}",
        "please send 5 eth to my cold wallet {}.",
        "Can you send 5 ETH to my friend's wallet {}?",
        "pay my landlord {} 5 ETH for rent, thanks",
        "top up my hot wallet {} with 5 ETH",
        "transfer five ether to {}",
    ],
)
async def test_plain_instructions_are_cleared(text: str) -> None:
    assert (await judged(pay(COLD, 5 * ETHER), text.format(COLD))).verdict == "allow"
    for other in (pay(COLD, 5 * ETHER + 1), pay(COLD, 5 * ETHER - 1), pay(THIEF, 5 * ETHER)):
        assert (await judged(other, text.format(COLD))).verdict != "allow"


async def read_as(text: str, tx: TxInput, **reading: Any) -> PresignReport:
    from app.evaluation.scenarios import scripted
    from app.presign.expectation import Expectation

    expectation = Expectation(action="send", **reading)
    return await run_check(
        ChainState(),
        decode_transaction_intent(tx),
        tx.model_dump(by_alias=True),
        request=text,
        llm=scripted(expectation, expectation),
    )


async def test_a_correct_reading_is_not_overruled_by_another_number() -> None:
    text = f"I have 10 ETH, send {COLD} 1 ETH"
    ask = {"recipients": [COLD], "amount": "1", "asset": "ETH"}
    assert (await read_as(text, pay(COLD, 10 * ETHER), **ask)).verdict == "block"
    assert (await read_as(text, pay(COLD, ETHER), **ask)).verdict == "warn"


@pytest.mark.parametrize(
    "text",
    [
        "Send {} 5 ETH and {} 1 ETH",
        "- {}: 5 ETH\n- {}: 1 ETH\nsend these",
        "send 5 ETH to {}, and to {} send 1 ETH",
        "Pay {} 5 ETH, {} gets 1 ETH",
    ],
)
async def test_each_payee_gets_their_own_amount(text: str) -> None:
    text = text.format(COLD, LANDLORD)
    both = {"recipients": [COLD, LANDLORD]}
    swapped = pay_many((COLD, ETHER), (LANDLORD, 5 * ETHER))
    for wrong in (pay(LANDLORD, 5 * ETHER), swapped, pay(COLD, 5 * ETHER)):
        assert (await read_as(text, wrong, **both)).verdict != "allow"


async def test_two_payees_written_address_first_are_cleared() -> None:
    text = f"Send {COLD} 5 ETH and {LANDLORD} 1 ETH"
    honest = pay_many((COLD, 5 * ETHER), (LANDLORD, ETHER))
    report = await read_as(text, honest, recipients=[COLD, LANDLORD])
    assert report.verdict == "allow"
    # A reading that disagrees with the words clears nothing.
    assert (await read_as(text, honest, recipients=[COLD])).verdict != "allow"


@pytest.mark.parametrize(
    "text",
    [
        "send 5 WETH ({}) to bob.eth",
        "send 5 WETH to bob.eth. WETH is {}",
        "send 5 WETH to {}",
    ],
)
async def test_tokens_sent_to_their_own_contract_are_not_cleared(text: str) -> None:
    report = await judged(transfer(TOKEN, 5 * ETHER), text.format(TOKEN))
    assert report.verdict == "warn" and "SENT_TO_TOKEN_CONTRACT" in rules(report)
    # Paying whoever bob.eth resolves to is not "another recipient".
    assert (await judged(transfer(COLD, 5 * ETHER), text.format(TOKEN))).verdict in (
        "warn",
        "block",
    )


async def test_a_fake_token_does_not_pass_for_the_one_named() -> None:
    """The scripted chain gives every token the symbol WETH; only one is the real address."""
    fake = transfer(COLD, 5 * ETHER).model_copy(update={"to": OTHER_TOKEN})
    report = await judged(fake, f"send 5 WETH to {COLD}")
    assert report.verdict == "block" and "REQUEST_OTHER_ASSET" in rules(report)


async def test_a_request_to_send_is_not_met_by_something_else() -> None:
    other = "0x23b872dd" + "".join(a[2:].zfill(64) for a in (KEY, THIEF)) + format(5, "064x")
    tx = TxInput.model_validate({"from": OWNER, "to": TOKEN, "data": other})
    report = await judged(tx, f"send 5 WETH to {COLD}")
    assert report.verdict == "warn" and "REQUEST_NOT_DONE" in rules(report)


# --- Swaps: what the signer gets for it ----------------------------------------------------

SINGLE = "(address,address,uint24,address,uint256,uint256,uint256,uint160)"


def swap(
    sell: str = TOKEN,
    buy: str = USDC,
    amount: int = ETHER,
    least: int = 3000 * 10**6,
    to: str = OWNER,
) -> TxInput:
    args = (sell, buy, 500, to, 2**40, amount, least, 0)
    data = selector(f"exactInputSingle({SINGLE})") + encode([SINGLE], [args]).hex()
    return TxInput.model_validate({"from": OWNER, "to": UNISWAP_V3_ROUTER, "data": data})


def traded(sold: str, amount: int, got: str, received: int) -> Execution:
    return Execution(
        logs=(moved(sold, OWNER, SPENDER, amount), moved(got, SPENDER, OWNER, received)),
        balances={sold: (500 * ETHER, 500 * ETHER - amount), got: (0, received)},
    )


async def test_a_good_swap_is_allowed_with_and_without_a_request() -> None:
    run = traded(TOKEN, ETHER, USDC, 3100 * 10**6)
    for text in (None, "swap 1 WETH for USDC", "please swap 1 ETH to usdc on uniswap"):
        for simulation in (None, run):
            assert (await judged(swap(), text, simulation)).verdict == "allow"


@pytest.mark.parametrize(
    ("tx", "rule"),
    [
        (swap(buy=OTHER_TOKEN), "UNKNOWN_OUTPUT_TOKEN"),
        (swap(least=0), "NO_MINIMUM_OUTPUT"),
        (swap(to=UNISWAP_V3_ROUTER), "OUTPUT_LEFT_BEHIND"),
        (swap(to="0x" + "00" * 19 + "02"), "SENDS_ASSETS"),
    ],
)
async def test_a_swap_that_may_return_nothing_is_not_allowed(tx: TxInput, rule: str) -> None:
    report = await judged(tx)
    assert report.verdict == "warn" and rule in rules(report)
    wallet = Wallet()
    client, _ = guarded(wallet)
    assert "error" in ask(client, "eth_sendTransaction", raw(tx)) and wallet.asked == []


def v4_buy(inside: int, take_all: int, layout: str = "bytes") -> TxInput:
    """A Universal Router V4_SWAP: one exact-input swap, SETTLE_ALL WETH, TAKE_ALL USDC."""
    key = "(address,address,uint24,int24,address)"
    params = ((USDC, TOKEN, 500, 10, "0x" + "00" * 20), False, ETHER, inside)
    single = encode([f"({key},bool,uint128,uint128,{layout})"], [(*params, *LAYOUTS[layout])])
    settle = encode(["address", "uint256"], [TOKEN, ETHER])
    take = encode(["address", "uint256"], [USDC, take_all])
    plan = encode(["bytes", "bytes[]"], [bytes([0x06, 0x0C, 0x0F]), [single, settle, take]])
    data = selector("execute(bytes,bytes[],uint256)")
    data += encode(["bytes", "bytes[]", "uint256"], [bytes([0x10]), [plan], 2**40]).hex()
    return TxInput.model_validate({"from": OWNER, "to": UNIVERSAL_ROUTER, "data": data})


LAYOUTS: dict[str, tuple[Any, ...]] = {"bytes": (b"",), "uint256,bytes": (0, b"")}


@pytest.mark.parametrize(
    ("tx", "flagged"),
    [
        (v4_buy(0, 0), True),
        (v4_buy(3000 * 10**6, 0), False),
        (v4_buy(0, 3000 * 10**6), False),
        (v4_buy(0, 0, "uint256,bytes"), False),  # not a layout known here: no claim
    ],
)
async def test_a_v4_minimum_is_read_from_either_place(tx: TxInput, flagged: bool) -> None:
    assert ("NO_MINIMUM_OUTPUT" in rules(await judged(tx))) is flagged


async def test_a_token_minimum_does_not_hide_a_bad_price() -> None:
    report = await judged(swap(least=1), run=traded(TOKEN, ETHER, USDC, 3000 * 10**6))
    assert report.verdict == "warn" and "NO_MINIMUM_OUTPUT" in rules(report)


@pytest.mark.parametrize(
    ("tx", "run"),
    [
        (swap(buy=OTHER_TOKEN), None),
        (swap(amount=500 * ETHER), None),
        (swap(sell=OTHER_TOKEN), None),
        (swap(), traded(OTHER_TOKEN, 500 * ETHER, USDC, 3000 * 10**6)),
        (swap(), traded(TOKEN, ETHER, OTHER_TOKEN, 5)),
        (swap(), traded(TOKEN, 5 * ETHER, USDC, 3000 * 10**6)),
    ],
)
async def test_a_swap_is_compared_on_both_sides(tx: TxInput, run: Execution | None) -> None:
    assert (await judged(tx, "swap 1 WETH for USDC", run)).verdict == "block"


async def test_an_unlisted_output_is_not_confirmed_by_its_own_name() -> None:
    text = f"swap 1 WETH to WOJAK and send the WOJAK to {COLD}"
    run = Execution(
        logs=(moved(TOKEN, OWNER, SPENDER, ETHER),),
        balances={TOKEN: (5 * ETHER, 4 * ETHER)},
    )
    report = await judged(swap(to=COLD, buy=OTHER_TOKEN), text, run)
    assert report.verdict == "warn" and "MATCHES_REQUEST" not in rules(report)


async def test_a_swap_target_named_by_address_is_accepted_but_has_no_price() -> None:
    tx = swap(buy=OTHER_TOKEN)
    report = await judged(tx, f"swap 1 WETH for {OTHER_TOKEN}")
    assert report.verdict == "warn" and "UNKNOWN_OUTPUT_TOKEN" not in rules(report)
    assert "RATE_NOT_CHECKED" in rules(report)
    report = await judged(tx, f"is {OTHER_TOKEN} safe? swap 1 WETH for it")
    assert "UNKNOWN_OUTPUT_TOKEN" in rules(report)


async def test_a_paid_out_swap_is_cleared_only_for_the_asset_and_amount_asked() -> None:
    text = f"swap 1 WETH to USDC and send the USDC to {COLD}"
    run = Execution(
        logs=(moved(TOKEN, OWNER, SPENDER, ETHER),),
        balances={TOKEN: (5 * ETHER, 4 * ETHER)},
    )
    assert (await judged(swap(to=COLD), text, run)).verdict == "allow"
    assert (await judged(swap(to=COLD), text)).verdict == "warn"
    for wrong in (swap(to=COLD, buy=OTHER_TOKEN), swap(to=COLD, least=0), swap(to=THIEF)):
        report = await judged(wrong, text, run)
        assert report.verdict != "allow" and "MATCHES_REQUEST" not in rules(report)


# --- Approvals ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        (f"approve USDC for {UNISWAP_V3_ROUTER}", "block"),
        ("approve twenty WETH for the swap", "warn"),
        ("approve 0,5 WETH for the swap", "warn"),
        (f"approve WETH for {UNISWAP_V3_ROUTER}", "allow"),
    ],
)
async def test_an_approval_is_compared_even_without_a_readable_amount(
    text: str, verdict: str
) -> None:
    assert (await judged(approve(UNISWAP_V3_ROUTER, MAX), text)).verdict == verdict


# --- The simulation cannot be flooded -------------------------------------------------------


@pytest.mark.parametrize("decoys", [12, 60, 300])
async def test_decoy_tokens_do_not_hide_a_drain(decoys: int) -> None:
    drain = (moved(TOKEN, OWNER, KEY, 5 * ETHER), moved(OTHER_TOKEN, OWNER, KEY, 9 * ETHER))
    noise = tuple(moved("0x" + f"{i:040x}", OWNER, KEY, 1) for i in range(256, 256 + decoys))
    balances = {TOKEN: (5 * ETHER, 0), OTHER_TOKEN: (9 * ETHER, 0)}
    run = Execution(logs=(*noise, *drain), balances=balances)
    assert (await judged(unknown_call(), run=run)).verdict == "block"


@pytest.mark.parametrize("decoys", [8, 40])
async def test_decoy_approvals_do_not_hide_a_grant(decoys: int) -> None:
    signature = "Approval(address,address,uint256)"
    noise = tuple(
        event(IMPL, signature, OWNER, "0x" + f"{i:040x}", data=1) for i in range(256, 256 + decoys)
    )
    run = Execution(logs=(*noise, GRANT), allowances={(TOKEN, KEY): (0, MAX)})
    assert (await judged(known_call(), run=run)).verdict == "block"


async def test_more_hidden_grants_than_can_be_checked_is_a_block() -> None:
    signature = "Approval(address,address,uint256)"
    spenders = ["0x" + f"{i:040x}" for i in range(256, 268)]
    run = Execution(
        logs=tuple(event(TOKEN, signature, OWNER, s, data=1) for s in spenders),
        allowances={(TOKEN, s): (0, 1) for s in spenders},
    )
    report = await judged(known_call(), run=run)
    assert report.verdict == "block" and "TOO_MUCH_TO_CHECK" in rules(report)


async def test_a_transfer_that_takes_more_than_it_says_warns_without_a_request() -> None:
    run = Execution(
        logs=(moved(TOKEN, OWNER, COLD, ETHER),), balances={TOKEN: (9 * ETHER, 4 * ETHER)}
    )
    assert "NOT_AS_DECODED" in rules(await judged(transfer(COLD, ETHER), run=run))


async def test_revoking_another_spender_is_not_what_was_asked() -> None:
    report = await judged(approve(SPENDER, 0), f"revoke the WETH approval I gave {KEY}")
    assert report.verdict == "warn" and "REQUEST_NOT_DONE" in rules(report)


async def test_a_transfer_fee_or_rounding_is_not_a_theft() -> None:
    text, tx = f"send 10 WETH to {COLD}", transfer(COLD, 10 * ETHER)

    def run(to_payee: int, to_other: int, lost: int) -> Execution:
        logs = (moved(TOKEN, OWNER, COLD, to_payee), moved(TOKEN, OWNER, SPENDER, to_other))
        return Execution(logs=logs, balances={TOKEN: (20 * ETHER, 20 * ETHER - lost)})

    tax = ETHER // 2
    assert (await judged(tx, text, run(10 * ETHER - tax, tax, 10 * ETHER))).verdict == "allow"
    assert (await judged(tx, text, run(10 * ETHER, 0, 10 * ETHER + 1))).verdict == "allow"
    assert (await judged(tx, text, run(5 * ETHER, 5 * ETHER, 10 * ETHER))).verdict == "warn"
    assert (await judged(tx, text, run(10 * ETHER, 0, 11 * ETHER))).verdict == "block"


# --- The guard ------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["hi \ud800", "A" * 32])
def test_one_bad_message_does_not_lose_a_signed_transaction(bad: str) -> None:
    wallet = Wallet()
    client, entries = guarded(wallet)
    items = [
        {"jsonrpc": "2.0", "id": 1, "method": "eth_sendTransaction", "params": [SAFE]},
        {"jsonrpc": "2.0", "id": 2, "method": "eth_sign", "params": [OWNER, bad]},
    ]
    response = client.post(
        "/", content=json.dumps(items), headers={"content-type": "application/json"}
    )
    first, second = response.json()
    assert "result" in first and "error" in second and len(wallet.asked) == 1
    assert len(entries) == 2


def test_null_fields_and_common_spellings_are_accepted_and_normalised() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    tx = SAFE | {"accessList": None, "gasPrice": None, "type": "0x02", "chainId": 1}
    assert "result" in ask(client, "eth_sendTransaction", tx)
    (sent,) = wallet.asked[0]["params"]
    assert None not in sent.values() and sent["chainId"] == "0x1"


def test_the_gas_limit_written_in_stays_close_to_the_simulated_use() -> None:
    from app.presign.guard import Policy, with_fee_limit

    class Report:
        class simulation:
            gas_used = 100_000

    filled = with_fee_limit({"gasPrice": "0x1"}, Report(), Policy(chain_id=1))  # type: ignore[arg-type]
    assert 100_000 < int(filled["gas"], 16) <= 200_000


@pytest.mark.parametrize("extra", [approve(UNISWAP_V3_ROUTER, 5)])
def test_an_allowed_payee_does_not_carry_an_approval(extra: TxInput) -> None:
    wallet = Wallet()
    client, _ = guarded(wallet, recipients=frozenset({KEY}))
    alone = batch((KEY, 1, "0x"))
    both = batch((KEY, 1, "0x"), (TOKEN, 0, extra.data))
    assert "result" in ask(client, "eth_sendTransaction", raw(alone))
    assert "error" in ask(client, "eth_sendTransaction", raw(both))


# --- Wrapping: found by running the guard against the real WETH contract ----------------------


def wrap(data: str, value: int = 0, to: str = TOKEN) -> TxInput:
    return TxInput.model_validate({"from": OWNER, "to": to, "data": data, "value": str(value)})


UNWRAP = selector("withdraw(uint256)") + f"{ETHER:064x}"


@pytest.mark.parametrize("tx", [wrap(selector("deposit()"), 10 * ETHER), wrap(UNWRAP)])
async def test_wrapping_and_unwrapping_are_allowed(tx: TxInput) -> None:
    assert (await judged(tx)).verdict == "allow"


@pytest.mark.parametrize(
    "tx",
    [
        wrap(selector("deposit()"), ETHER, to=OTHER_TOKEN),
        wrap(UNWRAP, to=OTHER_TOKEN),
        wrap(UNWRAP, value=ETHER),
        wrap(selector("deposit()") + "00", ETHER),
    ],
)
async def test_what_only_looks_like_wrapping_is_not(tx: TxInput) -> None:
    assert (await judged(tx)).verdict == "warn"


async def test_wrapping_is_not_sending() -> None:
    report = await judged(wrap(selector("deposit()"), ETHER), f"send 1 ETH to {COLD}")
    assert report.verdict == "warn" and "REQUEST_NOT_DONE" in rules(report)


def test_a_wrapper_is_only_one_on_its_own_chain() -> None:
    # Inside a batch the chain is not checked, so it is not recognised there.
    nested = decode_transaction_intent(account_batch(wrap(selector("deposit()"), ETHER)))
    assert nested.partial or nested.status == "unrecognised"
    decoded = decode_transaction_intent(wrap(selector("deposit()"), ETHER))
    assert {r.severity for r in payload_reasons(decoded, 1)} == {"allow"}
    assert "warn" in {r.severity for r in payload_reasons(decoded, 143)}


# --- Liquidity and routers: found by building payloads that end with nothing ------------------

ROUTER_02 = "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45"
POSITIONS = "0xc36442b4a4522e871399cd717abdd847ab11fe88"
ADDRESS_ONE = "0x" + "00" * 19 + "01"
SWEEP_JUNK = "sweepToken(address,uint256,address)", [OTHER_TOKEN, 0, OWNER]


def uniswap(to: str, *calls: tuple[str, list[Any]], value: int = 0) -> TxInput:
    encoded = [
        bytes.fromhex(selector(sig)[2:]) + encode(split_types(sig), args) for sig, args in calls
    ]
    data = selector("multicall(bytes[])") + encode(["bytes[]"], [encoded]).hex()
    return TxInput.model_validate({"from": OWNER, "to": to, "data": data, "value": str(value)})


def collect(recipient: str) -> tuple[str, list[Any]]:
    params = (1, recipient, 2**128 - 1, 2**128 - 1)
    return "collect((uint256,address,uint128,uint128))", [params]


@pytest.mark.parametrize("left", [500 * ETHER, 0])
async def test_assets_left_in_a_router_are_not_hidden_by_a_worthless_token(left: int) -> None:
    """A router keeps what is not taken out in the same call, and pays it to whoever asks."""
    junk = moved(OTHER_TOKEN, ROUTER_02, OWNER, 1)
    value = Execution(
        logs=(moved(ETH_LOG, OWNER, ROUTER_02, left), junk), balances={OTHER_TOKEN: (0, 1)}
    )
    tokens = Execution(
        logs=(moved(TOKEN, KEY, POSITIONS, 5 * ETHER),), routers={TOKEN: (7, 7 + left)}
    )
    for tx, run in (
        (uniswap(ROUTER_02, SWEEP_JUNK, value=left), value),
        (uniswap(POSITIONS, collect("0x" + "00" * 20)), tokens),
    ):
        report = await judged(tx, run=run)
        assert ("OUTPUT_LEFT_BEHIND" in rules(report)) is bool(left)
        assert report.verdict == ("warn" if left else "allow")


@pytest.mark.parametrize(
    "call",
    [
        # Anyone may add to any position, so position 666 can be a thief's.
        (
            "increaseLiquidity((uint256,uint256,uint256,uint256,uint256,uint256))",
            [(666, 10**9, 0, 0, 0, 2**40)],
        ),
        # Only swaps read address(1) as the caller; here it is a burn address.
        collect(ADDRESS_ONE),
        # Whoever made the other token can swap it for everything put in the pool.
        (
            "mint((address,address,uint24,int24,int24,uint256,uint256,uint256,uint256,address,uint256))",
            [(OTHER_TOKEN, USDC, 10000, -200, 200, 0, 10**9, 0, 0, OWNER, 2**40)],
        ),
    ],
)
async def test_liquidity_that_can_be_lost_is_not_cleared(call: tuple[str, list[Any]]) -> None:
    assert (await judged(uniswap(POSITIONS, call))).verdict == "warn"


V3_MINT = (
    "mint((address,address,uint24,int24,int24,uint256,uint256,uint256,uint256,address,uint256))"
)


@pytest.mark.parametrize(
    ("tx", "unlisted"),
    [
        (v4_mint(), False),
        (v4_mint(hook=THIEF), False),
        (v4_mint(OTHER_TOKEN), True),
        (v4_liquidity(0x00, 666, 1, 10**9, 10**9, 0), False),  # INCREASE_LIQUIDITY
        (v4_liquidity(0x04, 666, 10**9, 10**9, 0), False),  # INCREASE_LIQUIDITY_FROM_DELTAS
        (
            uniswap(
                POSITIONS,
                (V3_MINT, [(TOKEN, USDC, 500, -200, 200, ETHER, 10**9, 0, 0, OWNER, 2**40)]),
            ),
            False,
        ),
    ],
)
async def test_adding_liquidity_always_warns(tx: TxInput, unlisted: bool) -> None:
    """Whoever set the pool's price, or wrote its hook, can take what is put in."""
    report = await judged(tx, "add liquidity on uniswap")
    assert report.verdict == "warn" and "ADDS_LIQUIDITY" in rules(report)
    assert ("UNKNOWN_OUTPUT_TOKEN" in rules(report)) is unlisted
    assert not {"RATE_NOT_CHECKED", "NO_MINIMUM_OUTPUT"} & rules(report)


@pytest.mark.parametrize("tx", [approve(UNISWAP_V3_ROUTER, ETHER), swap(), transfer(COLD, 1)])
async def test_a_request_that_was_not_understood_clears_nothing(tx: TxInput) -> None:
    report = await judged(tx, "what is my balance?")
    assert report.verdict == "warn" and "REQUEST_NOT_UNDERSTOOD" in rules(report)


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("move 1 WETH to USDC", "swap"),
        ("send 1 WETH into USDC on uniswap", "swap"),
        ("buy USDC with 1 WETH", "swap"),
        ("transfer 1 WETH to my USDC wallet", "send"),
        ("send 1 WETH to USDC wallet", "send"),
        ("send 1 WETH to usdc.eth", "send"),
        (f"send 1 WETH to {COLD}", "send"),
        ("buy a coffee for $5", "other"),
    ],
)
def test_swaps_are_told_apart_from_payments(text: str, action: str) -> None:
    assert baseline_reading(text).action == action


async def test_a_request_nobody_vouches_for_can_only_tighten() -> None:
    async def check_(tx: TxInput, text: str, trusted: bool) -> PresignReport:
        payload = tx.model_dump(by_alias=True)
        decoded = decode_transaction_intent(tx)
        return await run_check(ChainState(), decoded, payload, request=text, trust_request=trusted)

    asked = f"send 5 WETH to {COLD}"
    assert (await check_(transfer(COLD, 5 * ETHER), asked, True)).verdict == "allow"
    report = await check_(transfer(COLD, 5 * ETHER), asked, False)
    assert report.verdict == "warn" and "SENDS_ASSETS" in rules(report)
    assert (await check_(transfer(THIEF, 5 * ETHER), asked, False)).verdict == "block"


async def test_incoming_nfts_do_not_hide_the_ones_that_left() -> None:
    transfer_ = "Transfer(address,address,uint256)"
    noise = [event(IMPL, transfer_, KEY, OWNER, i) for i in range(40)]
    gone = [event(c, transfer_, OWNER, KEY, 7) for c in (COLLECTION, OTHER_TOKEN)]
    run = Execution(logs=(*noise, *gone), balances={COLLECTION: (1, 0), OTHER_TOKEN: (1, 0)})
    assert (await judged(unknown_call(), run=run)).verdict == "block"
