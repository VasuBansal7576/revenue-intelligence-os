from typing import Any

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.paywallproof.config import (
    PaywallProofSettings,
    constant_time_ascii_equal,
    get_paywallproof_settings,
)
from app.paywallproof.errors import PaywallProofError


def no_store_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def json_response(content: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=no_store_headers(),
    )


def staging_runtime_settings() -> PaywallProofSettings:
    settings = get_paywallproof_settings()
    if not settings.available:
        raise PaywallProofError("NOT_FOUND", 404)
    if not settings.configured():
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    application = get_settings()
    if not application.demo_mode or not application.tenant_id:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    for value in (
        settings.adapter_token,
        settings.replay_secret,
        settings.price_id,
        settings.build_id,
    ):
        if value is None or not value or value.strip() != value:
            raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return settings


def authorized_staging_settings(authorization: str | None) -> PaywallProofSettings:
    settings = staging_runtime_settings()
    expected = f"Bearer {settings.adapter_token}"
    if authorization is None or not constant_time_ascii_equal(authorization, expected):
        raise PaywallProofError("ADAPTER_AUTH_REQUIRED", 401)
    return settings


def is_staging_path(path: str) -> bool:
    return path == "/staging" or path.startswith("/staging/")


class StagingBoundaryMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_staging_path(scope["path"]):
            await self.app(scope, receive, send)
            return

        try:
            authorized_staging_settings(Headers(scope=scope).get("authorization"))
        except PaywallProofError as error:
            response = json_response({"error": error.code}, error.status_code)
            await response(scope, receive, send)
            return

        replacement_sent = False

        async def boundary_send(message: Message) -> None:
            nonlocal replacement_sent
            if replacement_sent:
                return
            if message["type"] == "http.response.start" and message["status"] == 405:
                replacement_sent = True
                response = json_response({"error": "NOT_FOUND"}, 404)
                await response(scope, receive, send)
                return
            await send(message)

        await self.app(scope, receive, boundary_send)
