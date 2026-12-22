import asyncio
import random
from typing import Any

import httpx


class RpcError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


# Public endpoints throttle bursts with HTTP 429 (or a JSON-RPC error in a 200 body) for
# several seconds at a time; a retry that comes back within a second hits the same limit.
ATTEMPTS = 5
MAX_DELAY = 8.0
# JSON-RPC codes providers use for "slow down": -32005 (limit exceeded), -32090 (Alchemy),
# 15 (dRPC public endpoint), 429 (some gateways echo the HTTP status).
RATE_LIMIT_CODES = {-32005, -32090, 15, 429}


def retry_after(response: httpx.Response) -> float | None:
    """Seconds the provider asked us to wait, when it says so in a form we can trust."""
    value = response.headers.get("retry-after", "")
    try:
        seconds = float(value)
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_DELAY)


class RpcClient:
    def __init__(self, client: httpx.AsyncClient, url: str, backoff: float = 0.5):
        self.client = client
        self.url = url
        self.backoff = backoff
        self._id = 0
        self._semaphore = asyncio.Semaphore(8)

    def _delay(self, attempt: int, asked: float | None = None) -> float:
        if asked is not None:
            return asked
        # Half fixed, half random: always long enough to leave the provider's window, and
        # callers throttled together do not all come back together.
        step = min(self.backoff * 2.0**attempt, MAX_DELAY)
        return step / 2 + random.uniform(0, step / 2)

    async def call(self, method: str, params: list[Any]) -> Any:
        if method not in {
            "eth_chainId",
            "eth_blockNumber",
            "eth_getTransactionByHash",
            "eth_getTransactionReceipt",
            "eth_getBlockByNumber",
            "eth_getCode",
            "eth_getStorageAt",
            "eth_call",
            "eth_getLogs",
            "eth_getBalance",
            # Executes an unsigned transaction in a throwaway block; nothing is broadcast.
            "eth_simulateV1",
            "debug_traceTransaction",
        }:
            raise RpcError("Only read-only RPC operations are permitted.")
        last = ATTEMPTS - 1
        async with self._semaphore:
            for attempt in range(ATTEMPTS):
                self._id += 1
                request_id = self._id
                try:
                    response = await self.client.post(
                        self.url,
                        json={
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "method": method,
                            "params": params,
                        },
                    )
                    if response.status_code in (401, 403):
                        raise RpcError("RPC provider rejected the request credentials.")
                    if response.status_code == 429 or response.status_code >= 500:
                        if attempt < last:
                            await asyncio.sleep(self._delay(attempt, retry_after(response)))
                            continue
                        raise RpcError("RPC provider is rate limiting or unavailable.")
                    response.raise_for_status()
                    body = response.json()
                    if not isinstance(body, dict) or body.get("id") != request_id:
                        raise RpcError("Invalid RPC response envelope.")
                    if "error" in body:
                        error = body["error"]
                        code = error.get("code") if isinstance(error, dict) else None
                        if code in RATE_LIMIT_CODES and attempt < last:
                            await asyncio.sleep(self._delay(attempt))
                            continue
                        raise RpcError("RPC provider could not complete the operation.", code)
                    if "result" not in body:
                        raise RpcError("RPC result is missing.")
                    return body["result"]
                except (httpx.HTTPError, ValueError) as exc:
                    if attempt == last:
                        # Do not leak credential-bearing URLs or provider error bodies.
                        raise RpcError(
                            "RPC provider is unavailable or returned invalid data."
                        ) from exc
                    await asyncio.sleep(self._delay(attempt))
        raise RpcError("RPC retry budget exhausted.")
