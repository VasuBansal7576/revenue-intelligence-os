import hashlib
import hmac
import json
import re
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse

from app.config import get_settings
from app.paywallproof.config import PaywallProofSettings, get_paywallproof_settings
from app.paywallproof.errors import PaywallProofError
from app.paywallproof.store import BillingProjection, PaywallProofStore, UserRecord
from app.revenue.export_service import pipeline_export_snapshot


Identifier = Annotated[str, Field(min_length=1, max_length=255)]
FIXTURE_LIMIT = 2_048
REQUEST_LIMIT = 262_144
CUSTOMER_ID = re.compile(r"^(?:[0-9a-fA-F-]{36}|cus_[A-Za-z0-9_]+)$")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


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
    livemode: Literal[False]


class ReplayItem(StrictModel):
    price: ReplayPrice
    current_period_end: Annotated[int, Field(ge=0)]


class ReplayItems(StrictModel):
    data: Annotated[list[ReplayItem], Field(min_length=1, max_length=1)]
    has_more: Literal[False] | None = None


class ReplaySubscriptionDetails(StrictModel):
    subscription: Identifier


class ReplayParent(StrictModel):
    subscription_details: ReplaySubscriptionDetails | None


class ReplayInvoice(StrictModel):
    id: Identifier | None = None
    object: Literal["invoice"] | None = None
    livemode: Literal[False]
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
    livemode: Literal[False]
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
    livemode: Literal[False]
    created: Annotated[int, Field(ge=0)]
    data: ReplayData


router = APIRouter(tags=["paywallproof-staging"])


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


async def error_response(_: Request, error: PaywallProofError) -> JSONResponse:
    return json_response({"error": error.code}, error.status_code)


def runtime_settings() -> PaywallProofSettings:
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


def staging_settings(
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(runtime_settings)],
) -> PaywallProofSettings:
    authorization = request.headers.get("authorization")
    expected = f"Bearer {settings.adapter_token}"
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise PaywallProofError("ADAPTER_AUTH_REQUIRED", 401)
    return settings


def adapter_store(settings: PaywallProofSettings) -> PaywallProofStore:
    if settings.database_path is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return PaywallProofStore(settings.database_path)


def configured_tenant_id() -> str:
    tenant_id = get_settings().tenant_id
    if not tenant_id:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    return tenant_id


async def parse_body(request: Request, model: type[StrictModel]) -> StrictModel:
    body = await request.body()
    if len(body) > REQUEST_LIMIT:
        raise PaywallProofError("REQUEST_TOO_LARGE", 413)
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
        len(candidate) == 64 and hmac.compare_digest(candidate, expected)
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
    raw_body = await request.body()
    if len(raw_body) > REQUEST_LIMIT:
        raise PaywallProofError("REQUEST_TOO_LARGE", 413)
    signature = request.headers.get("paywallproof-replay-signature", "")
    if settings.replay_secret is None or settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    verify_replay_signature(raw_body, signature, settings.replay_secret)
    try:
        event = ReplayEvent.model_validate_json(raw_body)
    except ValidationError:
        raise PaywallProofError("INVALID_REQUEST", 400) from None
    store = adapter_store(settings)
    user = store.customer_user(event.data.object.customer)
    billing = billing_projection(event, user, settings.price_id)
    outcome = store.apply_event(
        event_id=event.id,
        raw_body=raw_body,
        created=event.created,
        user=user,
        billing=billing,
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
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(runtime_settings)],
) -> JSONResponse:
    user = adapter_store(settings).session_user(request.cookies.get("rio_session"))
    if user is None:
        raise PaywallProofError("AUTHENTICATION_REQUIRED", 401)
    if settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    can_export = entitled(user, settings.price_id)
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
    request: Request,
    settings: Annotated[PaywallProofSettings, Depends(runtime_settings)],
) -> JSONResponse:
    user = adapter_store(settings).session_user(request.cookies.get("rio_session"))
    if user is None:
        raise PaywallProofError("AUTHENTICATION_REQUIRED", 401)
    if settings.price_id is None:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503)
    if not entitled(user, settings.price_id):
        raise PaywallProofError("ACCESS_DENIED", 403)
    try:
        snapshot = pipeline_export_snapshot(user.tenant_id)
    except RuntimeError:
        raise PaywallProofError("TARGET_UNAVAILABLE", 503) from None
    return json_response({"fixtureMarker": user.fixture_marker, **snapshot})
