from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import re
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse, Response

from app.config import get_settings
from app.paywallproof.boundary import (
    authorized_staging_settings,
    json_response,
)
from app.paywallproof.config import (
    PaywallProofSettings,
    constant_time_ascii_equal,
    get_paywallproof_settings,
)
from app.paywallproof.errors import PaywallProofError
from app.paywallproof.store import BillingProjection, PaywallProofStore, UserRecord
from app.revenue.export_service import pipeline_export_snapshot


def unpadded(value: str) -> str:
    if value.strip() != value:
        raise ValueError("identifier must be unpadded")
    return value


Identifier = Annotated[
    str,
    Field(min_length=1, max_length=255),
    AfterValidator(unpadded),
]


def false_literal(value: object) -> Literal[False]:
    if value is not False:
        raise ValueError("value must be false")
    return False


FalseLiteral = Annotated[Literal[False], BeforeValidator(false_literal)]
FIXTURE_LIMIT = 2_048
REQUEST_LIMIT = 262_144
CUSTOMER_ID = re.compile(
    r"^(?:"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|cus_[A-Za-z0-9_]+"
    r")$"
)
logger = logging.getLogger(__name__)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CreateUserRequest(StrictModel):
    runId: Identifier
    operationId: Identifier
    fixtureMarker: Annotated[str, Field(min_length=1, max_length=FIXTURE_LIMIT)]


class LinkCustomerRequest(StrictModel):
    runId: Identifier
    customerId: Identifier


class RunRequest(StrictModel):
    runId: Identifier


class ReplayPrice(StrictModel):
    id: Identifier
    livemode: FalseLiteral


class ReplayItem(StrictModel):
    price: ReplayPrice
    current_period_end: Annotated[int, Field(ge=0)]


class ReplayItems(StrictModel):
    data: Annotated[list[ReplayItem], Field(min_length=1, max_length=1)]
    has_more: FalseLiteral | None = None


class ReplaySubscriptionDetails(StrictModel):
    subscription: Identifier


class ReplayParent(StrictModel):
    subscription_details: ReplaySubscriptionDetails | None


class ReplayInvoice(StrictModel):
    id: Identifier | None = None
    object: Literal["invoice"] | None = None
    livemode: FalseLiteral
    status: str | None
    customer: Identifier | None = None
    billing_reason: str | None = None
    subscription: Identifier | None = None
    parent: ReplayParent | None = None


class ReplayMetadata(StrictModel):
    runId: Identifier


class ReplaySubscription(StrictModel):
    id: Identifier
    object: Literal["subscription"]
    livemode: FalseLiteral
    customer: Identifier
    metadata: ReplayMetadata
    status: Literal["active", "canceled"]
    cancel_at_period_end: bool
    items: ReplayItems
    latest_invoice: ReplayInvoice | None = None


class ReplayData(StrictModel):
    object: ReplaySubscription


class ReplayEvent(StrictModel):
    id: Identifier
    object: Literal["event"] | None = None
    type: Literal[
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    ]
    livemode: FalseLiteral
    created: Annotated[int, Field(ge=0)]
    data: ReplayData


class PaywallProofRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        route_handler = super().get_route_handler()

        async def contract_handler(request: Request) -> Response:
            try:
                return await route_handler(request)
            except PaywallProofError:
                raise
            except RequestValidationError:
                raise PaywallProofError("INVALID_REQUEST", 400) from None
            except Exception:
                logger.exception(
                    "Unexpected PaywallProof route failure",
                    extra={"method": request.method, "route": self.path},
                )
                raise PaywallProofError("TARGET_UNAVAILABLE", 503) from None

        return contract_handler


router = APIRouter(tags=["paywallproof-staging"], route_class=PaywallProofRoute)


async def error_response(_: Request, error: PaywallProofError) -> JSONResponse:
    return json_response({"error": error.code}, error.status_code)


def staging_settings(
    request: Request,
) -> PaywallProofSettings:
    return authorized_staging_settings(request.headers.get("authorization"))


def adapter_store(settings: PaywallProofSettings) -> PaywallProofStore:
    if settings.database_path is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return PaywallProofStore(settings.database_path)


def configured_tenant_id() -> str:
    tenant_id = get_settings().tenant_id
    if not tenant_id:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return tenant_id


async def limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            raise PaywallProofError("INVALID_REQUEST", 400) from None
        if declared_length < 0:
            raise PaywallProofError("INVALID_REQUEST", 400)
        if declared_length > REQUEST_LIMIT:
            raise PaywallProofError("REQUEST_TOO_LARGE", 413)
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > REQUEST_LIMIT:
            raise PaywallProofError("REQUEST_TOO_LARGE", 413)
        chunks.append(chunk)
    return b"".join(chunks)


async def parse_body(request: Request, model: type[StrictModel]) -> StrictModel:
    body = await limited_body(request)
    try:
        payload = json.loads(body)
        return model.model_validate(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        raise PaywallProofError("INVALID_REQUEST", 400) from None


def parse_identifier(value: str | None) -> str:
    if value is None or not (1 <= len(value) <= 255) or value.strip() != value:
        raise PaywallProofError("INVALID_REQUEST", 400)
    return value


def entitled(user: UserRecord, price_id: str) -> bool:
    return (
        user.status == "active"
        and user.price_id == price_id
        and user.initial_payment_confirmed
    )


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    record: UserRecord
    price_id: str


def ordinary_runtime_settings() -> PaywallProofSettings:
    settings = get_paywallproof_settings()
    application = get_settings()
    if not application.demo_mode or not application.tenant_id:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    if settings.database_path is None or settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    if not settings.price_id or settings.price_id.strip() != settings.price_id:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return settings


def authenticated_user(
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(ordinary_runtime_settings)],
) -> AuthenticatedUser:
    user = adapter_store(settings).session_user(request.cookies.get("pp_session"))
    if user is None:
        raise PaywallProofError("AUTHENTICATION_REQUIRED", 401)
    if user.tenant_id != configured_tenant_id():
        raise PaywallProofError("AUTHENTICATION_REQUIRED", 401)
    if settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return AuthenticatedUser(record=user, price_id=settings.price_id)


def verify_replay_signature(raw_body: bytes, signature: str, secret: str) -> None:
    if len(signature) > 2_048:
        raise PaywallProofError("INVALID_WEBHOOK_SIGNATURE", 400)
    parts = signature.split(",")
    timestamps = [part[2:] for part in parts if part.startswith("t=")]
    signatures = [part[3:] for part in parts if part.startswith("v1=")]
    if len(timestamps) != 1 or not timestamps[0].isdigit():
        raise PaywallProofError("INVALID_WEBHOOK_SIGNATURE", 400)
    timestamp = int(timestamps[0])
    if abs(int(time.time()) - timestamp) > 300:
        raise PaywallProofError("INVALID_WEBHOOK_SIGNATURE", 400)
    expected = hmac.new(
        secret.encode(),
        str(timestamp).encode() + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not any(
        len(candidate) == 64 and constant_time_ascii_equal(candidate, expected)
        for candidate in signatures
    ):
        raise PaywallProofError("INVALID_WEBHOOK_SIGNATURE", 400)


def billing_projection(
    event: ReplayEvent,
    user: UserRecord,
    configured_price_id: str,
) -> BillingProjection:
    subscription = event.data.object
    if subscription.metadata.runId != user.run_id:
        raise PaywallProofError("RUN_OWNERSHIP_MISMATCH", 403)
    if subscription.customer != user.customer_id:
        raise PaywallProofError("RUN_OWNERSHIP_MISMATCH", 403)
    if event.type == "customer.subscription.deleted":
        if subscription.status != "canceled":
            raise PaywallProofError("EVENT_STATUS_MISMATCH", 422)
    elif subscription.status != "active":
        raise PaywallProofError("EVENT_STATUS_MISMATCH", 422)
    item = subscription.items.data[0]
    if item.price.id != configured_price_id:
        raise PaywallProofError("PRICE_MISMATCH", 422)
    invoice = subscription.latest_invoice
    if invoice is not None:
        if invoice.customer is not None and invoice.customer != subscription.customer:
            raise PaywallProofError("INVOICE_CUSTOMER_MISMATCH", 403)
        linked_subscription = (
            invoice.parent.subscription_details.subscription
            if invoice.parent is not None and invoice.parent.subscription_details is not None
            else invoice.subscription
        )
        if linked_subscription is not None and linked_subscription != subscription.id:
            raise PaywallProofError("INVOICE_SUBSCRIPTION_MISMATCH", 403)
    initial_payment_confirmed = bool(
        invoice is not None
        and invoice.status == "paid"
        and invoice.billing_reason in (None, "subscription_create")
    )
    return BillingProjection(
        customer_id=subscription.customer,
        subscription_id=subscription.id,
        price_id=item.price.id,
        status=subscription.status,
        initial_payment_confirmed=initial_payment_confirmed,
        cancel_at_period_end=subscription.cancel_at_period_end,
        period_end=item.current_period_end,
    )


@router.get("/staging/describe")
async def describe(
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    return json_response(
        {
            "adapterVersion": "1",
            "environment": "test",
            "buildId": settings.build_id,
            "billingTimeModel": "provider_status",
            "feature": {
                "id": "pipeline_export",
                "method": "GET",
                "path": "/api/export",
                "denialStatuses": [403],
                "browserPath": "/admin",
                "actionTestId": "pipeline-export-button",
                "resultTestId": "pipeline-export-result",
            },
        }
    )


@router.post("/staging/users")
async def create_user(
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    payload = CreateUserRequest.model_validate(await parse_body(request, CreateUserRequest))
    receipt = adapter_store(settings).create_user(
        run_id=payload.runId,
        operation_id=payload.operationId,
        fixture_marker=payload.fixtureMarker,
        tenant_id=configured_tenant_id(),
    )
    return json_response(receipt, 201)


@router.post("/staging/users/{principal_id}/customer")
async def link_customer(
    principal_id: str,
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    payload = LinkCustomerRequest.model_validate(await parse_body(request, LinkCustomerRequest))
    if CUSTOMER_ID.fullmatch(payload.customerId) is None:
        raise PaywallProofError("INVALID_REQUEST", 400)
    adapter_store(settings).link_customer(
        principal_id=parse_identifier(principal_id),
        run_id=payload.runId,
        customer_id=payload.customerId,
    )
    return json_response(
        {
            "principalId": principal_id,
            "runId": payload.runId,
            "customerId": payload.customerId,
        }
    )


@router.post("/staging/users/{principal_id}/session")
async def create_session(
    principal_id: str,
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    payload = RunRequest.model_validate(await parse_body(request, RunRequest))
    return json_response(
        adapter_store(settings).create_session(
            principal_id=parse_identifier(principal_id),
            run_id=payload.runId,
        )
    )


@router.get("/staging/users/{principal_id}/billing")
async def billing_snapshot(
    principal_id: str,
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    run_id = parse_identifier(request.query_params.get("runId"))
    user = adapter_store(settings).billing_snapshot(
        principal_id=parse_identifier(principal_id),
        run_id=run_id,
    )
    return json_response(
        {
            "principalId": user.principal_id,
            "runId": user.run_id,
            "customerId": user.customer_id,
            "status": user.status,
            "subscriptionId": user.subscription_id,
            "priceId": user.price_id,
            "initialPaymentConfirmed": user.initial_payment_confirmed,
            "cancelAtPeriodEnd": user.cancel_at_period_end,
            "periodEnd": user.period_end,
            "buildId": settings.build_id,
        }
    )


@router.delete("/staging/users/{principal_id}")
async def remove_user(
    principal_id: str,
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    run_id = parse_identifier(request.query_params.get("runId"))
    adapter_store(settings).remove_user(
        principal_id=parse_identifier(principal_id),
        run_id=run_id,
    )
    return json_response(
        {"removed": True, "principalId": principal_id, "runId": run_id}
    )


@router.post("/staging/replay")
async def replay(
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    raw_body = await limited_body(request)
    signature = request.headers.get("paywallproof-replay-signature", "")
    if settings.replay_secret is None or settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    verify_replay_signature(raw_body, signature, settings.replay_secret)
    try:
        event = ReplayEvent.model_validate_json(raw_body)
    except ValidationError:
        raise PaywallProofError("INVALID_REQUEST", 400) from None
    store = adapter_store(settings)
    outcome = store.apply_replay_event(
        event_id=event.id,
        raw_body=raw_body,
        created=event.created,
        customer_id=event.data.object.customer,
        project_billing=lambda user: billing_projection(event, user, settings.price_id),
    )
    return json_response(
        {
            "received": True,
            "processed": outcome == "processed",
            "duplicate": outcome == "duplicate",
            "stale": outcome == "stale",
            "mode": "local_replay",
        }
    )


@router.get("/api/me")
async def current_user(
    session: Annotated[AuthenticatedUser, Depends(authenticated_user)],
) -> JSONResponse:
    user = session.record
    can_export = entitled(user, session.price_id)
    return json_response(
        {
            "principalId": user.principal_id,
            "plan": "Pro" if can_export else "Free",
            "canExport": can_export,
            "subscriptionStatus": user.status,
            "cancelAtPeriodEnd": user.cancel_at_period_end,
            "periodEnd": user.period_end,
            "executionMode": user.billing_mode,
        }
    )


@router.get("/api/export")
async def pipeline_export(
    session: Annotated[AuthenticatedUser, Depends(authenticated_user)],
) -> JSONResponse:
    user = session.record
    if not entitled(user, session.price_id):
        raise PaywallProofError("ACCESS_DENIED", 403)
    try:
        snapshot = pipeline_export_snapshot(user.tenant_id)
    except RuntimeError:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503) from None
    return json_response(
        {
            "fixtureMarker": user.fixture_marker,
            "executionMode": user.billing_mode,
            **snapshot,
        }
    )


STAGING_METHODS = [
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
    "HEAD",
    "TRACE",
    "CONNECT",
]


@router.api_route(
    "/staging",
    methods=STAGING_METHODS,
    include_in_schema=False,
)
async def staging_root(
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    del settings
    return json_response({"error": "NOT_FOUND"}, 404)


@router.api_route(
    "/staging/{unmatched_path:path}",
    methods=STAGING_METHODS,
    include_in_schema=False,
)
async def unknown_staging_route(
    unmatched_path: str,
    settings: Annotated[PaywallProofSettings, Depends(staging_settings)],
) -> JSONResponse:
    del unmatched_path, settings
    return json_response({"error": "NOT_FOUND"}, 404)


@router.api_route(
    "/api/me",
    methods=["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
@router.api_route(
    "/api/export",
    methods=["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    include_in_schema=False,
)
async def unsupported_feature_method() -> JSONResponse:
    return json_response({"error": "METHOD_NOT_ALLOWED"}, 405)
