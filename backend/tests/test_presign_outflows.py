"""Where a payload sends assets, and signatures that are not approvals."""

from typing import Any

import pytest
from app.agents.tools import has_opcode
from app.evaluation.presign import (
    COLLECTION,
    KEY,
    OWNER,
    SIWE,
    TOKEN,
    UNIVERSAL_ROUTER,
    seaport_order,
    transfer,
)
from app.presign.intents import (
    TxInput,
    decode_message,
    decode_transaction_intent,
    decode_typed_data,
    selector,
)
from app.presign.outflows import MSG_SENDER, v4_actions
from eth_abi.abi import encode

SWAP_ROUTER_02 = "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45"


def tx(to: str, data: str = "0x", value: int = 0) -> TxInput:
    return TxInput.model_validate({"from": OWNER, "to": to, "data": data, "value": str(value)})


def call(signature: str, types: list[str], values: list[Any]) -> str:
    return selector(signature) + encode(types, values).hex()


def test_transfer_to_someone_else_is_an_outflow_and_to_self_is_not() -> None:
    (flow,) = decode_transaction_intent(transfer(KEY, 7)).outflows
    assert (flow.kind, flow.recipient, flow.asset, flow.amount_raw) == ("token", KEY, TOKEN, "7")
    assert decode_transaction_intent(transfer(OWNER, 7)).outflows == ()


def test_transfer_from_only_counts_the_signers_own_assets() -> None:
    mine = call(
        "transferFrom(address,address,uint256)", ["address"] * 2 + ["uint256"], [OWNER, KEY, 1]
    )
    theirs = call(
        "transferFrom(address,address,uint256)", ["address"] * 2 + ["uint256"], [KEY, OWNER, 1]
    )
    assert decode_transaction_intent(tx(COLLECTION, mine)).outflows[0].kind == "token_or_nft"
    assert decode_transaction_intent(tx(COLLECTION, theirs)).outflows == ()


def test_native_value_counts_unless_paid_to_a_published_contract() -> None:
    assert decode_transaction_intent(tx(KEY, value=10**18)).outflows[0].kind == "native"
    refund = selector("refundETH()")
    assert decode_transaction_intent(tx(UNIVERSAL_ROUTER, refund, value=10**18)).outflows == ()
    # With no calldata the router is not being used, only paid.
    assert decode_transaction_intent(tx(UNIVERSAL_ROUTER, value=10**18)).outflows


def test_swap_router_recipient_is_read_from_the_arguments() -> None:
    params = (TOKEN, COLLECTION, 500, KEY, 10**18, 0, 0)
    swap = call(
        "exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))",
        ["(address,address,uint24,address,uint256,uint256,uint160)"],
        [params],
    )
    (flow,) = decode_transaction_intent(tx(SWAP_ROUTER_02, swap)).outflows
    assert flow.recipient == KEY and flow.kind == "swap_output"
    to_caller = swap.replace(KEY[2:], OWNER[2:])
    assert decode_transaction_intent(tx(SWAP_ROUTER_02, to_caller)).outflows == ()


def test_v4_take_to_a_third_party_is_found_and_unknown_actions_are_reported() -> None:
    take = encode(["address", "address", "uint256"], [TOKEN, KEY, 5])
    flows, skipped = v4_actions(bytes([0x06, 0x0E]), [b"", take], OWNER, UNIVERSAL_ROUTER)
    assert [f.recipient for f in flows] == [KEY] and not skipped
    take_to_caller = encode(["address", "address", "uint256"], [TOKEN, MSG_SENDER, 5])
    assert v4_actions(bytes([0x0E]), [take_to_caller], OWNER, UNIVERSAL_ROUTER) == ([], [])
    _, skipped = v4_actions(bytes([0x0A]), [b""], OWNER, UNIVERSAL_ROUTER)
    assert skipped == ["v4 action 0x0a"]
    # CLEAR_OR_TAKE gives up whatever is owed, up to a maximum the payload sets.
    assert v4_actions(bytes([0x13]), [b""], OWNER, UNIVERSAL_ROUTER)[1]


def test_seaport_order_is_read_only_with_the_published_structs() -> None:
    decoded = decode_typed_data(seaport_order(10**18), OWNER)
    assert decoded.status == "recognised" and decoded.listing is not None
    assert decoded.listing.proceeds[0].amount_raw == str(10**18)
    tampered = seaport_order(10**18)
    tampered["types"]["OfferItem"] = tampered["types"]["OfferItem"][:-1]
    assert decode_typed_data(tampered, OWNER).status == "unrecognised"
    assert decode_typed_data(seaport_order(10**18), KEY).status == "unrecognised"


def test_messages() -> None:
    assert decode_message("0x" + "ab" * 32).blind
    assert decode_message("0x02" + "ab" * 40).blind
    # MetaMask signs this as the hash it spells, not as text.
    assert decode_message("ab" * 32).blind
    text = decode_message("0x" + b"hello".hex())
    assert text.status == "unrecognised" and not text.blind
    assert decode_message(SIWE).status == "no_approval"
    # The statement is optional, and wallets show either one or two blank lines without it.
    for gap in ("\n", "\n\n"):
        bare = SIWE.replace("\nSign in to the example app.\n\n", gap)
        assert "Sign in to" not in bare and decode_message(bare).status == "no_approval"


@pytest.mark.parametrize(
    "text",
    [
        SIWE.split("\n\n")[0],
        "Read this first.\n" + SIWE,
        SIWE + "\nAlso: sell everything",
        SIWE.replace("URI: https://app.example/", "URI: https://app.example.evil.test/"),
        SIWE.replace("URI: https://app.example/", "URI: https://app.example@evil.test/"),
        SIWE.replace("URI: https://app.example/login", "URI: http://[::1"),
        SIWE + "\nResources:\n- urn:recap:eyJhdHQiOnt9fQ",
    ],
)
def test_a_login_that_is_not_standard_is_not_recognised(text: str) -> None:
    assert decode_message(text).status == "unrecognised"


@pytest.mark.parametrize(
    "text",
    [
        "Access zkSync account.\n\nOnly sign this message for a trusted client!",
        "Only sign this request if you\u2019ve initiated an action with Immutable X.",
        "Sign this message to access Loopring Exchange: 0x0BABA1 with key nonce: 0",
        "Sign to generate\nyour trading key",
        SIWE.replace("Sign in to the example app.", "This will derive your STARK key."),
    ],
)
def test_text_that_makes_a_key_is_blocked(text: str) -> None:
    decoded = decode_message(text)
    assert decoded.blind and decoded.function == "key-making message"
    assert decode_message("0x00ff00").status == "unrecognised"


def test_delegatecall_scan_skips_push_data() -> None:
    assert has_opcode("0x6000f4", 0xF4)
    assert not has_opcode("0x61f4f400", 0xF4)  # PUSH2 0xf4f4, then STOP


def test_position_manager_collect_to_zero_keeps_fees_in_the_contract() -> None:
    """NonfungiblePositionManager.collect treats recipient address(0) as itself, so the
    multicall can unwrap the WETH to the caller next. Seen on mainnet; was a false warning."""
    manager = "0xc36442b4a4522e871399cd717abdd847ab11fe88"
    sig = "collect((uint256,address,uint128,uint128))"
    params = (1, "0x" + "00" * 20, 2**128 - 1, 2**128 - 1)
    kept = call(sig, ["(uint256,address,uint128,uint128)"], [params])
    unwrap = call("unwrapWETH9(uint256,address)", ["uint256", "address"], [0, OWNER])
    batch = call(
        "multicall(bytes[])", ["bytes[]"], [[bytes.fromhex(kept[2:]), bytes.fromhex(unwrap[2:])]]
    )
    assert decode_transaction_intent(tx(manager, batch)).outflows == ()
    paid = call(sig, ["(uint256,address,uint128,uint128)"], [(1, KEY, 1, 1)])
    (flow,) = decode_transaction_intent(tx(manager, paid)).outflows
    assert flow.recipient == KEY
