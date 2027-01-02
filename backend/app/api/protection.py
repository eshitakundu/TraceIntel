import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from app.config import Settings
from app.services.analysis_service import AnalysisService

# Request body limits for public POST routes. Pre-sign payloads carry calldata or typed data.
LIMITS = {"/api/v1/analyses": 4096, "/api/v1/presign": 65_536}


def trusted_proxy(request: Request, settings: Settings) -> bool:
    expected = settings.proxy_token.get_secret_value()
    received = request.headers.get("x-traceintel-proxy-token", "")
    return bool(expected) and hmac.compare_digest(expected.encode(), received.encode())


class RequestProtection(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        limit = LIMITS.get(request.url.path)
        if request.method == "POST" and limit is not None:
            settings: Settings = request.app.state.settings
            if settings.environment == "production" and not trusted_proxy(request, settings):
                return JSONResponse(
                    {"detail": "Use the public TraceIntel API origin."}, status_code=403
                )
            try:
                length = int(request.headers.get("content-length", "-1"))
            except ValueError:
                length = -1
            if length < 0 or length > limit:
                return JSONResponse(
                    {"detail": f"A JSON body of at most {limit} bytes is required."},
                    status_code=413,
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def client_bucket(ip: str) -> str:
    """Rate-limit identity. One IPv6 subscriber typically controls a whole /64."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


async def reserve(request: Request, app: AnalysisService, scope: str, limit: int) -> None:
    """Count one request against this visitor's hourly limit, or refuse it."""
    ip = request.client.host if request.client else "unknown"
    if trusted_proxy(request, app.settings):
        ip = request.headers.get("x-traceintel-client-ip", ip)
    hour = datetime.now(UTC).strftime("%Y-%m-%dT%H")
    key = f"{scope}:{hashlib.sha256(client_bucket(ip).encode()).hexdigest()}:{hour}"
    if not await app.repository.reserve_budget(key, limit):
        raise HTTPException(429, "Hourly request limit reached.", headers={"Retry-After": "3600"})
