"""The signing proxy: nothing reaches the wallet unless it was read, checked and passed."""

import json
from typing import Any

import httpx
import pytest
from app.evaluation.presign import (
    ETH,
    KEY,
    MAX,
    OWNER,
    TOKEN,
    UNISWAP_V3_ROUTER,
    ChainState,
    erc2612_permit,
    permit2_single,
    run_check,
    transfer,
)
from app.evaluation.presign import approve as approve_tx
from app.presign.guard import Guard, Policy, create_guard_app
from app.presign.intents import Decoded
from app.presign.service import PresignReport
from starlette.testclient import TestClient


class Wallet:
    """Records what a signer would have been asked to sign."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(json.loads(request.content))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0xsigned"})


def guarded(wallet: Wallet, check: Any = None, **policy: Any) -> tuple[TestClient, list[Any]]:
    async def run(decoded: Decoded, payload: dict[str, Any]) -> PresignReport:
        return await run_check(ChainState(), decoded, payload)

    entries: list[Any] = []
    guard = Guard(
        client=httpx.AsyncClient(transport=httpx.MockTransport(wallet)),
        wallet_url="http://wallet.invalid",
        policy=Policy(1, **policy),
        check=check or run,
        audit=entries.append,
    )
    return TestClient(create_guard_app(guard), base_url="http://127.0.0.1"), entries


def ask(client: TestClient, method: str, *params: Any, **headers: str) -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": list(params)}
    answer: dict[str, Any] = client.post("/", json=body, headers=headers).json()
    return answer


def raw(tx: Any, **extra: Any) -> dict[str, Any]:
    data = tx.model_dump(by_alias=True)
    return {"from": data["from"], "to": data["to"], "data": data["data"]} | extra


SAFE = raw(approve_tx(UNISWAP_V3_ROUTER, ETH))


def test_an_allowed_transaction_is_forwarded_exactly_as_checked() -> None:
    wallet = Wallet()
    client, entries = guarded(wallet)
    answer = ask(client, "eth_sendTransaction", SAFE)
    assert answer == {"jsonrpc": "2.0", "id": 7, "result": "0xsigned"}
    assert wallet.asked[0]["params"] == [SAFE]
    assert entries[0]["outcome"] == "forwarded" and entries[0]["verdict"] == "allow"


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("eth_sendTransaction", [raw(approve_tx(KEY, MAX))]),
        ("eth_signTransaction", [raw(approve_tx(KEY, MAX))]),
        ("eth_signTypedData_v4", [OWNER, json.dumps(permit2_single(KEY, MAX))]),
        ("eth_signTypedData_v4", [OWNER, permit2_single(KEY, MAX)]),
        ("personal_sign", ["0x" + "ab" * 32, OWNER]),
        ("personal_sign", ["ab" * 32, OWNER]),
        ("personal_sign", [OWNER, "0x" + "ab" * 32]),
        ("eth_sign", [OWNER, "0x" + "ab" * 32]),
        # Warnings are refused when nobody is there to ask.
        ("eth_sendTransaction", [raw(transfer(KEY, 1))]),
    ],
)
def test_blocked_and_warned_payloads_never_reach_the_wallet(method: str, params: list[Any]) -> None:
    wallet = Wallet()
    client, entries = guarded(wallet)
    answer = ask(client, method, *params)
    assert "error" in answer and answer["id"] == 7
    assert wallet.asked == [] and entries[0]["outcome"] == "refused"


@pytest.mark.parametrize(
    "tx",
    [
        SAFE | {"authorizationList": []},  # EIP-7702: delegates the whole account
        SAFE | {"input": "0x"},  # data says one thing, input another
        SAFE | {"chainId": "0xa"},
        SAFE | {"value": "10"},  # ten or sixteen?
        SAFE | {"gasPrice": hex(10**15), "gas": "0xf4240"},  # a 1,000 ETH fee
        SAFE | {"maxFeePerGas": hex(10**15)},
        {k: v for k, v in SAFE.items() if k != "to"},
        {k: v for k, v in SAFE.items() if k != "from"},
        "0x02f8",
    ],
)
def test_a_transaction_that_cannot_be_fully_read_is_refused(tx: Any) -> None:
    wallet = Wallet()
    client, _ = guarded(wallet, on_warn="allow")
    assert "error" in ask(client, "eth_sendTransaction", tx)
    assert wallet.asked == []


@pytest.mark.parametrize(
    "method",
    ["eth_sendRawTransaction", "wallet_sendCalls", "eth_signTypedData", "anvil_setBalance", "x"],
)
def test_unlisted_methods_are_refused_and_reads_are_forwarded(method: str) -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    assert ask(client, method, "0x00")["error"]["code"] == -32601
    assert wallet.asked == []
    assert ask(client, "eth_chainId")["result"] == "0xsigned"


def test_the_operator_may_name_a_payee_but_only_for_payments() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet, recipients=frozenset({KEY}))
    assert "result" in ask(client, "eth_sendTransaction", raw(transfer(KEY, 1)))
    assert "error" in ask(client, "eth_sendTransaction", raw(transfer("0x" + "ba" * 20, 1)))
    assert "error" in ask(client, "eth_sendTransaction", raw(approve_tx(KEY, 1)))
    unknown = {"from": OWNER, "to": TOKEN, "data": "0x4e71d92d"}
    assert "error" in ask(client, "eth_sendTransaction", unknown)
    assert len(wallet.asked) == 1


def test_on_warn_allow_still_blocks_blocks() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet, on_warn="allow")
    assert "result" in ask(client, "eth_sendTransaction", raw(transfer(KEY, 1)))
    assert "error" in ask(client, "eth_sendTransaction", raw(approve_tx(KEY, MAX)))


def test_a_crashed_check_signs_nothing() -> None:
    async def broken(decoded: Decoded, payload: dict[str, Any]) -> PresignReport:
        raise RuntimeError("secret detail")

    wallet = Wallet()
    client, _ = guarded(wallet, broken)
    answer = ask(client, "eth_sendTransaction", SAFE)
    assert wallet.asked == [] and "secret" not in json.dumps(answer)


def test_web_pages_other_hosts_and_repeated_keys_are_refused() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    body = {"jsonrpc": "2.0", "id": 1, "method": "eth_sendTransaction", "params": [SAFE]}
    assert client.post("/", json=body, headers={"origin": "https://evil.test"}).status_code == 403
    assert client.post("/", json=body, headers={"host": "evil.test"}).status_code == 400
    assert client.post("/", content=json.dumps(body)).status_code == 415
    twice = json.dumps(body).replace('"to": ', f'"to": "{KEY}", "to": ')
    headers = {"content-type": "application/json"}
    assert client.post("/", content=twice, headers=headers).status_code == 400
    assert wallet.asked == []


def test_batches_are_checked_one_by_one() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    bad = raw(approve_tx(KEY, MAX))
    batch = [
        {"jsonrpc": "2.0", "id": i, "method": "eth_sendTransaction", "params": [tx]}
        for i, tx in enumerate((SAFE, bad))
    ]
    first, second = client.post("/", json=batch).json()
    assert "result" in first and "error" in second and len(wallet.asked) == 1


def test_an_answer_that_is_not_unicode_does_not_lose_the_others() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    send = {"jsonrpc": "2.0", "id": 1, "method": "eth_sendTransaction", "params": [SAFE]}
    odd = {"jsonrpc": "2.0", "id": "\ud800", "method": "\ud800"}
    headers = {"content-type": "application/json"}
    first, second = client.post("/", content=json.dumps([send, odd]), headers=headers).json()
    assert "result" in first and "error" in second and len(wallet.asked) == 1


def test_a_parameter_that_was_not_checked_is_not_forwarded() -> None:
    wallet = Wallet()
    client, _ = guarded(wallet)
    typed = erc2612_permit(UNISWAP_V3_ROUTER, 5)
    assert "result" in ask(client, "eth_signTypedData_v4", OWNER, typed, {"chainId": 10})
    assert wallet.asked[0]["params"] == [OWNER, typed]
