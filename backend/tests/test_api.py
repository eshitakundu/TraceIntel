import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from app.blockchain.event_decoder import APPROVAL
from app.config import Settings
from app.main import create_app
from app.models.blockchain import RawTransaction
from app.models.report import AnalysisRequest, Report
from app.services.analysis_service import AnalysisService
from app.storage.sql_repository import SqlReportRepository
from app.storage.tables import Base
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

RECORDED = Path("evals/cases/ethereum-recorded.json").read_text()


def test_validation_and_report_lifecycle() -> None:
    raw = RawTransaction.model_validate_json(Path("evals/cases/ethereum-recorded.json").read_text())
    values = {
        "eth_chainId": "0x1",
        "eth_getTransactionByHash": json.loads(raw.transaction_json),
        "eth_getTransactionReceipt": json.loads(raw.receipt_json),
        "eth_getBlockByNumber": json.loads(raw.block_json),
        "eth_getCode": "0x",
        "eth_call": "0x",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json={"id": body["id"], "result": values[body["method"]]})

    app = create_app(Settings(openrouter_api_key="", openrouter_model=""))
    with TestClient(app) as client:
        app.state.analysis.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        assert (
            client.post(
                "/api/v1/analyses", json={"chain": "ethereum", "transaction_hash": "bad"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/analyses", json={"chain": "unsupported", "transaction_hash": raw.tx_hash}
            ).status_code
            == 422
        )
        response = client.post(
            "/api/v1/analyses", json={"chain": "ethereum", "transaction_hash": raw.tx_hash}
        )
        assert response.status_code == 202
        job = response.json()
        for _ in range(100):
            job = client.get(f"/api/v1/analyses/{job['id']}").json()
            if job["status"] in ("complete", "failed"):
                break
            time.sleep(0.02)
        assert job["status"] == "complete", job
        report = client.get(f"/api/v1/reports/{job['report_id']}").json()
        assert report["transaction_hash"] == raw.tx_hash
        # Without a model, the rule-based baseline still briefs the owner, and says so.
        interpretation = report["interpretation"]
        assert interpretation["status"] == "available"
        assert interpretation["author"] == "baseline"
        assert interpretation["model"] is None
        assert interpretation["reason"].startswith("No model configured")
        assert interpretation["llm_calls"] == 0
        assert interpretation["result"]["summary"]
        evidence_ids = {e["id"] for e in report["decoded"]["evidence"]}
        assert all(
            set(signal["evidence_ids"]) <= evidence_ids for signal in report["risk"]["signals"]
        )
        repeated = client.post(
            "/api/v1/analyses", json={"chain": "ethereum", "transaction_hash": raw.tx_hash}
        ).json()
        assert repeated["id"] == job["id"]
        downloaded = client.get(f"/api/v1/reports/{job['id']}/download")
        assert downloaded.json() == report
        assert "attachment" in downloaded.headers["content-disposition"]
        values["eth_getBlockByNumber"]["hash"] = "0x" + "c" * 64
        refreshed = client.post(
            "/api/v1/analyses", json={"chain": "ethereum", "transaction_hash": raw.tx_hash}
        ).json()
        assert refreshed["id"] != job["id"]
        assert client.get(f"/api/v1/reports/{job['id']}").status_code == 200


async def analyze(tmp_path: Path, raw: RawTransaction, settings: Settings) -> Report:
    values = {
        "eth_chainId": "0x1",
        "eth_getTransactionByHash": json.loads(raw.transaction_json),
        "eth_getTransactionReceipt": json.loads(raw.receipt_json),
        "eth_getBlockByNumber": json.loads(raw.block_json),
        "eth_getCode": "0x6000",
        "eth_getStorageAt": "0x" + "0" * 64,
        "eth_call": "0x",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json={"id": body["id"], "result": values[body["method"]]})

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/service.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = AnalysisService(SqlReportRepository(engine), settings, client)
        job = await service.submit(AnalysisRequest(chain="ethereum", transaction_hash=raw.tx_hash))
        await asyncio.gather(*service.tasks)
        report = await service.repository.get_report(job.id)
    await engine.dispose()
    assert report is not None
    return report


@pytest.mark.asyncio
async def test_a_key_without_a_model_is_not_reported_as_a_spent_budget(tmp_path: Path) -> None:
    raw = RawTransaction.model_validate_json(RECORDED)
    report = await analyze(tmp_path, raw, Settings(openrouter_api_key="k", openrouter_model=""))
    assert (report.interpretation.reason or "").startswith("No model configured")


@pytest.mark.asyncio
async def test_senders_spender_is_inspected_before_other_owners_spenders(tmp_path: Path) -> None:
    raw = RawTransaction.model_validate_json(RECORDED)
    sender = json.loads(raw.transaction_json)["from"]
    spender = "0x" + "5e" * 20
    grants = [("0x" + "99" * 20, f"0x{i:040x}") for i in range(0x1000, 0x1010)]
    receipt = json.loads(raw.receipt_json)
    receipt["logs"] = [
        {
            "address": "0x" + "33" * 20,
            "topics": [APPROVAL, *("0x" + a[2:].zfill(64) for a in grant)],
            "data": "0x" + "f" * 64,
            "logIndex": hex(index),
        }
        for index, grant in enumerate([*grants, (sender, spender)])
    ]
    raw = raw.model_copy(update={"receipt_json": json.dumps(receipt)})
    report = await analyze(tmp_path, raw, Settings(openrouter_api_key="", openrouter_model=""))
    assert spender in {c.address for c in report.contracts}
    assert "CONTRACT_SPENDER" in {s.code for s in report.risk.signals}
