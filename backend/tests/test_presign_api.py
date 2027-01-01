"""The pre-sign check over HTTP, against the scripted chain the evaluation uses."""

import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from app.config import Settings
from app.evaluation.presign import (
    KEY,
    OWNER,
    SIWE,
    ChainState,
    approve,
    erc2612_permit,
    scripted_chain,
    transfer,
)
from app.main import create_app
from fastapi.testclient import TestClient

FRIEND = "0x" + "c0" * 20


def post(body: dict[str, Any], world: ChainState | None = None) -> httpx.Response:
    app = create_app(Settings(openrouter_api_key="", openrouter_model=""))
    with TestClient(app) as client:
        app.state.analysis.client = httpx.AsyncClient(
            transport=scripted_chain(world or ChainState())
        )
        headers = {"content-type": "application/json"}
        return client.post("/api/v1/presign", content=json.dumps(body), headers=headers)


def tx_body(tx: Any) -> dict[str, Any]:
    return tx.model_dump(by_alias=True)


def test_unlimited_approval_to_a_private_key_is_blocked() -> None:
    response = post({"kind": "transaction", "tx": tx_body(approve(KEY, 2**256 - 1))})
    assert response.status_code == 200
    report = response.json()
    assert report["verdict"] == "block"
    assert "SPENDER_IS_KEY" in {r["rule"] for r in report["reasons"]}
    assert report["note"] == "Read-only check. Nothing was signed or sent."


def test_payment_to_another_address_than_requested_is_blocked() -> None:
    body = {
        "kind": "transaction",
        "tx": tx_body(transfer(KEY, 10)),
        "user_request": f"send 10 units to {FRIEND}",
    }
    report = post(body).json()
    assert report["verdict"] == "block"
    assert "REQUEST_OTHER_RECIPIENT" in {r["rule"] for r in report["reasons"]}
    # The public endpoint never calls a model to read the request.
    assert report["request"]["author"] == "baseline"


def test_only_a_standard_login_message_is_allowed() -> None:
    blind = post({"kind": "message", "message": "0x" + "ab" * 32}).json()
    assert blind["verdict"] == "block"
    text = post({"kind": "message", "message": "Sign in to example.org"}).json()
    assert text["verdict"] == "warn"
    assert post({"kind": "message", "message": SIWE}).json()["verdict"] == "allow"


def test_missing_payload_and_oversized_body_are_rejected() -> None:
    assert post({"kind": "transaction"}).status_code == 422
    assert post({"kind": "typed_data", "typed_data": {}}).status_code == 422
    huge = {"kind": "message", "message": "a" * 70_000, "owner": OWNER}
    assert post(huge).status_code == 413


def test_text_with_half_a_character_still_gets_a_report() -> None:
    typed = erc2612_permit(KEY, 5) | {"note": "\ud800"}
    response = post({"kind": "typed_data", "owner": OWNER, "typed_data": typed})
    assert response.status_code == 200 and response.json()["verdict"] == "block"


def test_each_endpoint_keeps_its_own_hourly_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    visitor = str(uuid4())  # the tests share a database, and so its counters
    monkeypatch.setattr("app.api.routes.analysis.client_bucket", lambda ip: visitor)
    app = create_app(Settings(openrouter_api_key="", openrouter_model="", requests_per_hour=1))
    with TestClient(app) as client:
        app.state.analysis.client = httpx.AsyncClient(transport=scripted_chain(ChainState()))
        message = {"kind": "message", "message": SIWE}
        codes = [client.post("/api/v1/presign", json=message).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        analysis = {"chain": "ethereum", "transaction_hash": "0x" + "11" * 32}
        assert client.post("/api/v1/analyses", json=analysis).status_code == 202
        refused = client.post("/api/v1/analyses", json=analysis)
        assert refused.status_code == 429 and refused.headers["retry-after"] == "3600"
