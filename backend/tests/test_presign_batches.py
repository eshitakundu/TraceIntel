"""Approvals hidden inside batches: multicall, Universal Router commands, EIP-7702 batches."""

from app.presign.intents import (
    ACCOUNT_EXECUTE,
    MAX_DEPTH,
    PERMIT2,
    TxInput,
    decode_transaction_intent,
    selector,
)
from eth_abi.abi import encode

OWNER = "0x" + "0a" * 20
TOKEN = "0x" + "70" * 20
KEY = "0x" + "e0" * 20
ROUTER = "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45"  # Uniswap V3 SwapRouter02
UNIVERSAL_ROUTER = "0x66a9893cc07d91d95644aedd05d03f95e1dba8af"
ROUTER_1_2 = "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad"
POSITION_MANAGER = "0xbd216513d74c8cf14cf4747e6aaa6420ff64ee9e"
MAX = 2**256 - 1


def call(signature: str, types: list[str], values: list[object]) -> str:
    return selector(signature) + encode(types, values).hex()


def approve(spender: str, amount: int) -> str:
    return call("approve(address,uint256)", ["address", "uint256"], [spender, amount])


def multicall(*calls: str) -> str:
    return call("multicall(bytes[])", ["bytes[]"], [[bytes.fromhex(c[2:]) for c in calls]])


def decode(to: str, data: str, sender: str = OWNER):  # type: ignore[no-untyped-def]
    return decode_transaction_intent(
        TxInput.model_validate({"from": sender, "to": to, "data": data})
    )


SELF_PERMIT = call(
    "selfPermit(address,uint256,uint256,uint8,bytes32,bytes32)",
    ["address", "uint256", "uint256", "uint8", "bytes32", "bytes32"],
    [TOKEN, 5 * 10**18, 1_800_000_000, 27, b"\x01" * 32, b"\x02" * 32],
)
UNKNOWN_CALL = "0xdeadbeef" + "00" * 32
MSG_SENDER = "0x" + "00" * 19 + "01"
# V3_SWAP_EXACT_IN(recipient, amountIn, amountOutMin, path, payerIsUser) paying the caller.
V3_SWAP = encode(
    ["address", "uint256", "uint256", "bytes", "bool"], [MSG_SENDER, 10**18, 0, b"", True]
)
SWEEP_TO_CALLER = encode(["address", "address", "uint256"], [TOKEN, MSG_SENDER, 0])
# V4_SWAP(actions, params): SWAP_EXACT_IN_SINGLE, SETTLE_ALL, TAKE_ALL, all to the caller.
V4_SWAP = encode(["bytes", "bytes[]"], [bytes([0x06, 0x0C, 0x0F]), [b"", b"", b""]])


def test_approval_hidden_in_a_token_multicall_is_found() -> None:
    decoded = decode(TOKEN, multicall(approve(KEY, MAX)))
    assert decoded.status == "recognised" and not decoded.partial
    (intent,) = decoded.intents
    assert (intent.kind, intent.token, intent.spender, intent.owner) == (
        "erc20_approve",
        TOKEN,
        KEY,
        OWNER,
    )
    assert intent.unlimited


def test_router_self_permit_grants_the_router() -> None:
    decoded = decode(ROUTER, multicall(SELF_PERMIT))
    (intent,) = decoded.intents
    assert intent.kind == "erc20_permit" and intent.spender == ROUTER and intent.token == TOKEN
    assert intent.amount_raw == str(5 * 10**18) and not intent.unlimited


def test_dai_style_self_permit_is_unlimited() -> None:
    data = call(
        "selfPermitAllowed(address,uint256,uint256,uint8,bytes32,bytes32)",
        ["address", "uint256", "uint256", "uint8", "bytes32", "bytes32"],
        [TOKEN, 0, 0, 27, b"\x01" * 32, b"\x02" * 32],
    )
    (intent,) = decode(ROUTER, data).intents
    assert intent.unlimited and intent.expiration is None


def test_unknown_inner_call_marks_the_batch_partial() -> None:
    decoded = decode(ROUTER, multicall(SELF_PERMIT, UNKNOWN_CALL))
    assert decoded.status == "recognised" and decoded.partial
    assert "1 of 2 inner calls could not be decoded" in decoded.note
    only_unknown = decode(ROUTER, multicall(UNKNOWN_CALL))
    assert only_unknown.status == "unrecognised"


def test_empty_malformed_and_deep_batches_are_not_cleared() -> None:
    assert decode(TOKEN, multicall()).status == "unrecognised"
    assert decode(TOKEN, selector("multicall(bytes[])") + "00" * 64).status == "unrecognised"
    nested = approve(KEY, 1)
    for _ in range(MAX_DEPTH + 1):
        nested = multicall(nested)
    assert decode(TOKEN, nested).status == "unrecognised"


def universal_router(commands: bytes, inputs: list[bytes]) -> str:
    return call(
        "execute(bytes,bytes[],uint256)", ["bytes", "bytes[]", "uint256"], [commands, inputs, 2**40]
    )


def permit2_permit(spender: str, amount: int) -> bytes:
    return encode(
        ["((address,uint160,uint48,uint48),address,uint256)", "bytes"],
        [((TOKEN, amount, 1_800_000_000, 0), spender, 1_800_000_000), b"\x00" * 65],
    )


def test_universal_router_permit_and_swap() -> None:
    data = universal_router(
        bytes([0x0A, 0x00]), [permit2_permit(UNIVERSAL_ROUTER, 10**18), V3_SWAP]
    )
    decoded = decode(UNIVERSAL_ROUTER, data)
    assert decoded.status == "recognised" and not decoded.partial
    (intent,) = decoded.intents
    assert (intent.kind, intent.target, intent.spender) == (
        "permit2_permit",
        PERMIT2,
        UNIVERSAL_ROUTER,
    )


def test_universal_router_swap_only_grants_nothing() -> None:
    decoded = decode(
        UNIVERSAL_ROUTER, universal_router(bytes([0x00, 0x04]), [V3_SWAP, SWEEP_TO_CALLER])
    )
    assert decoded.status == "no_approval" and not decoded.outflows


def test_universal_router_unknown_command_and_lookalike_router() -> None:
    # 0x11 grants a V3 position NFT by permit: not inspected, so not cleared.
    assert decode(UNIVERSAL_ROUTER, universal_router(bytes([0x11]), [b""])).status == "unrecognised"
    # 0x40 is a third-party command; the 0x3f mask of old routers would misread it as 0x00.
    assert decode(UNIVERSAL_ROUTER, universal_router(bytes([0x40]), [b""])).status == "unrecognised"
    lookalike = universal_router(bytes([0x0A]), [permit2_permit(KEY, 2**160 - 1)])
    assert decode(KEY, lookalike).status == "unrecognised"


def test_router_v4_commands_depend_on_the_router_version() -> None:
    # 0x10 is V4_SWAP on Universal Router 2.x but an NFT marketplace command on 1.x.
    assert (
        decode(UNIVERSAL_ROUTER, universal_router(bytes([0x10]), [V4_SWAP])).status == "no_approval"
    )
    assert decode(ROUTER_1_2, universal_router(bytes([0x10]), [V4_SWAP])).status == "unrecognised"


def test_sub_plan_permits_are_found() -> None:
    sub = encode(["bytes", "bytes[]"], [bytes([0x0A]), [permit2_permit(KEY, 10**18)]])
    decoded = decode(UNIVERSAL_ROUTER, universal_router(bytes([0x21, 0x10]), [sub, V4_SWAP]))
    assert decoded.status == "recognised" and not decoded.partial
    assert decoded.intents[0].spender == KEY


def test_router_swaps_and_position_manager_permit() -> None:
    swap = call(
        "exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))",
        ["(address,address,uint24,address,uint256,uint256,uint160)"],
        [(TOKEN, KEY, 500, OWNER, 10**18, 0, 0)],
    )
    assert decode(ROUTER, multicall(SELF_PERMIT, swap)).partial is False
    forwarded = call(
        "permit(address,((address,uint160,uint48,uint48),address,uint256),bytes)",
        ["address", "((address,uint160,uint48,uint48),address,uint256)", "bytes"],
        [OWNER, ((TOKEN, 2**160 - 1, 1_800_000_000, 0), KEY, 1_800_000_000), b""],
    )
    (intent,) = decode(POSITION_MANAGER, multicall(forwarded)).intents
    assert intent.kind == "permit2_permit" and intent.spender == KEY and intent.unlimited


def account_batch(*calls: tuple[str, str]) -> str:
    mode = bytes([0x01]) + bytes(31)
    execution = encode(
        ["(address,uint256,bytes)[]"], [[(to, 0, bytes.fromhex(d[2:])) for to, d in calls]]
    )
    return ACCOUNT_EXECUTE + encode(["bytes32", "bytes"], [mode, execution]).hex()


def test_eip7702_batch_to_self_is_decoded() -> None:
    decoded = decode(OWNER, account_batch((TOKEN, approve(KEY, MAX)), (KEY, "0x")))
    assert decoded.status == "recognised" and not decoded.partial
    assert decoded.intents[0].spender == KEY and decoded.intents[0].owner == OWNER


def test_account_execute_on_another_account_is_not_cleared() -> None:
    assert decode(KEY, account_batch((TOKEN, approve(KEY, MAX)))).status == "unrecognised"


def test_safe_and_multicall3_batches_are_never_cleared_by_name() -> None:
    exec_tx = call(
        "execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)",
        [
            "address",
            "uint256",
            "bytes",
            "uint8",
            "uint256",
            "uint256",
            "uint256",
            "address",
            "address",
            "bytes",
        ],
        [TOKEN, 0, bytes.fromhex(approve(KEY, MAX)[2:]), 0, 0, 0, 0, KEY, KEY, b""],
    )
    assert decode(KEY, exec_tx).status == "unrecognised"
    aggregate = call("aggregate3((address,bool,bytes)[])", ["(address,bool,bytes)[]"], [[]])
    assert decode(KEY, aggregate).status == "unrecognised"


def test_batch_of_batches_is_not_read_as_a_plain_batch() -> None:
    """ERC-7821 mode 78210002 wraps each batch in bytes. Padded like this, the plain layout
    reads it as one harmless empty call while the account would approve KEY."""
    calls = encode(
        ["(address,uint256,bytes)[]"], [[(TOKEN, 0, bytes.fromhex(approve(KEY, MAX)[2:]))]]
    )
    inner = (0x60).to_bytes(32) * 2 + bytes(32) + calls[32:]
    execution = encode(["bytes[]"], [[inner]])

    def batch(mode: str, payload: bytes) -> str:
        return (
            ACCOUNT_EXECUTE
            + encode(["bytes32", "bytes"], [bytes.fromhex(mode).ljust(32, b"\0"), payload]).hex()
        )

    assert decode(OWNER, batch("01000000000078210002", execution)).status == "unrecognised"
    (intent,) = decode(OWNER, batch("01000000000078210001", calls)).intents
    assert intent.spender == KEY and intent.unlimited


def test_calls_that_share_their_bytes_are_refused_not_unfolded() -> None:
    """32 pointers to one plan of 32 pointers to one plan... 4 KB took 18 seconds to decode."""

    def shared(blob: bytes) -> bytes:
        size = len(blob).to_bytes(32) + blob + bytes(-len(blob) % 32)
        return (32).to_bytes(32) + (32 * 32).to_bytes(32) * 32 + size

    def plan(command: int, blob: bytes) -> bytes:
        commands = (32).to_bytes(32) + bytes([command] * 32)
        return (64).to_bytes(32) + (128).to_bytes(32) + commands + shared(blob)

    inner = plan(0x21, plan(0x21, plan(0x00, V3_SWAP)))
    data = selector("execute(bytes,bytes[])") + inner.hex()
    decoded = decode(UNIVERSAL_ROUTER, data)
    assert decoded.status == "unrecognised" and "malformed" in decoded.note
