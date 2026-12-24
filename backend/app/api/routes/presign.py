"""The pre-sign check over HTTP, for the web page. Same check as the MCP server, rules only.

A public page must not spend model budget on every visitor, so the user's request is read
with the rule-based reader here; the MCP server, run by its operator, may use a model.
"""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.api.protection import trusted_proxy
from app.api.routes.analysis import client_bucket
from app.blockchain.chains import chains
from app.blockchain.rpc_client import RpcClient
from app.presign.intents import (
    TxInput,
    decode_message,
    decode_transaction_intent,
    decode_typed_data,
)
from app.presign.service import check
from app.services.analysis_service import AnalysisService

router = APIRouter(tags=["presign"])
# The check pins a block and retries throttled reads; past this a warn is more honest.
WEB_TIMEOUT = 25


class PresignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain: Literal["ethereum", "monad"] = "ethereum"
    kind: Literal["transaction", "typed_data", "message"]
    tx: TxInput | None = None
    owner: str | None = Field(default=None, max_length=42)
    typed_data: dict[str, Any] | None = None
    message: str | None = Field(default=None, max_length=8192)
    user_request: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _payload_for_kind(self) -> "PresignRequest":
        needed = {
            "transaction": self.tx is not None,
            "typed_data": self.typed_data is not None and self.owner is not None,
            "message": self.message is not None,
        }[self.kind]
        if not needed:
            raise ValueError(
                {
                    "transaction": "A transaction needs tx: {from, to, data, value}.",
                    "typed_data": "Typed data needs owner and typed_data.",
                    "message": "A message check needs message.",
                }[self.kind]
            )
        return self


async def reserve(request: Request, app: AnalysisService, scope: str) -> None:
    ip = request.client.host if request.client else "unknown"
    if trusted_proxy(request, app.settings):
        ip = request.headers.get("x-traceintel-client-ip", ip)
    hour = datetime.now(UTC).strftime("%Y-%m-%dT%H")
    key = f"{scope}:{hashlib.sha256(client_bucket(ip).encode()).hexdigest()}:{hour}"
    if not await app.repository.reserve_budget(key, app.settings.requests_per_hour * 3):
        raise HTTPException(429, "Hourly request limit reached.", headers={"Retry-After": "3600"})


@router.post("/presign", response_model=dict[str, Any])
async def presign(payload: PresignRequest, request: Request) -> Response:
    app: AnalysisService = request.app.state.analysis
    await reserve(request, app, "presign-ip")
    rules_only = app.settings.model_copy(
        update={"openrouter_api_key": SecretStr(""), "nvidia_api_key": SecretStr("")}
    )
    chain = chains(rules_only)[payload.chain]
    try:
        if payload.kind == "transaction":
            assert payload.tx is not None
            decoded = decode_transaction_intent(payload.tx)
            body: dict[str, Any] = payload.tx.model_dump(by_alias=True)
        elif payload.kind == "typed_data":
            assert payload.typed_data is not None and payload.owner is not None
            decoded = decode_typed_data(payload.typed_data, payload.owner)
            body = payload.typed_data
        else:
            assert payload.message is not None
            decoded = decode_message(payload.message)
            body = {"message": payload.message}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    rpc = RpcClient(app.client, chain.rpc_url.get_secret_value())
    try:
        async with asyncio.timeout(WEB_TIMEOUT):
            report = await check(
                chain, rpc, decoded, body, settings=rules_only, request=payload.user_request
            )
    except TimeoutError as exc:
        raise HTTPException(503, "The chain could not be read in time. Retry.") from exc
    # Plain ASCII: the payload can hold half a surrogate pair, which has no UTF-8 form.
    return Response(json.dumps(report.to_json()), media_type="application/json")
