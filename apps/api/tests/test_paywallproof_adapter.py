import asyncio
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
from starlette.requests import Request

from app.main import app
from app.paywallproof.config import get_paywallproof_settings
from app.paywallproof.errors import PaywallProofError
from app.paywallproof.router import REQUEST_LIMIT, limited_body


ADAPTER_TOKEN = "adapter-test-token"
REPLAY_SECRET = "local-replay-test-secret"
PRICE_ID = "price_revenue_pipeline_monthly"
BUILD_ID = "c3b2dc2f680c6bf4d62274dbebdafc76ef55d090"
FEATURE_PATH = "/api/export"


def configure_adapter(
    monkeypatch: pytest.MonkeyPatch,
    database_path: Path,
    *,
    environment: str = "test",
) -> None:
    monkeypatch.setenv("CDI_DEMO_MODE", "1")
    monkeypatch.setenv("NODE_ENV", "test")
    monkeypatch.setenv("CDI_TENANT_ID", "tenant_test")
    monkeypatch.setenv("CDI_AUTH_TOKEN", "tenant-test-token")
    monkeypatch.setenv("PAYWALLPROOF_STAGING_ENABLED", "1")
    monkeypatch.setenv("PAYWALLPROOF_ENVIRONMENT", environment)
    monkeypatch.setenv("PAYWALLPROOF_ADAPTER_TOKEN", ADAPTER_TOKEN)
    monkeypatch.setenv("PAYWALLPROOF_REPLAY_SECRET", REPLAY_SECRET)
    monkeypatch.setenv("PAYWALLPROOF_PRICE_ID", PRICE_ID)
    monkeypatch.setenv("PAYWALLPROOF_BUILD_ID", BUILD_ID)
    monkeypatch.setenv("PAYWALLPROOF_DATABASE_PATH", str(database_path))


def adapter_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADAPTER_TOKEN}"}


def staging(
    client: TestClient,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
) -> Any:
    return client.request(method, path, headers=adapter_headers(), json=payload)


def session_header(cookie: str) -> dict[str, str]:
    return {"Cookie": cookie}


def subscription_event(
    *,
    event_id: str,
    run_id: str,
    customer_id: str,
    subscription_id: str,
    created: int,
    status: str,
    cancel_at_period_end: bool,
) -> dict[str, Any]:
    event_type = (
        "customer.subscription.deleted"
        if status == "canceled"
        else "customer.subscription.updated"
        if cancel_at_period_end
        else "customer.subscription.created"
    )
    return {
        "id": event_id,
        "object": "event",
        "type": event_type,
        "livemode": False,
        "created": created,
        "data": {
            "object": {
                "id": subscription_id,
                "object": "subscription",
                "livemode": False,
                "customer": customer_id,
                "metadata": {"runId": run_id},
                "status": status,
                "cancel_at_period_end": cancel_at_period_end,
                "items": {
                    "data": [
                        {
                            "price": {"id": PRICE_ID, "livemode": False},
                            "current_period_end": created + 2_592_000,
                        }
                    ],
                    "has_more": False,
                },
                "latest_invoice": {
                    "id": f"in_{run_id}",
                    "object": "invoice",
                    "livemode": False,
                    "status": "paid",
                    "customer": customer_id,
                    "billing_reason": "subscription_create",
                    "parent": {
                        "subscription_details": {"subscription": subscription_id}
                    },
                },
            }
        },
    }


def replay(client: TestClient, event: dict[str, Any]) -> Any:
    payload = json.dumps(event, separators=(",", ":"))
    timestamp = int(time.time())
    digest = hmac.new(
        REPLAY_SECRET.encode(),
        f"{timestamp}.{payload}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/staging/replay",
        content=payload,
        headers={
            **adapter_headers(),
            "Content-Type": "application/json",
            "PaywallProof-Replay-Signature": f"t={timestamp},v1={digest}",
        },
    )


def create_user(client: TestClient, run_id: str, role: str) -> dict[str, Any]:
    response = staging(
        client,
        "POST",
        "/staging/users",
        payload={
            "runId": run_id,
            "operationId": f"create-{run_id}-{role}",
            "fixtureMarker": f"private-{run_id}-{role}",
        },
    )
    assert response.status_code == 201
    return response.json()


def create_session(client: TestClient, run_id: str, principal_id: str) -> str:
    response = staging(
        client,
        "POST",
        f"/staging/users/{principal_id}/session",
        payload={"runId": run_id},
    )
    assert response.status_code == 200
    cookie = response.json()["cookie"]
    assert cookie.startswith("pp_session=")
    return cookie


def test_adapter_doctor_contract_is_read_only_and_feature_specific(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)

    missing_auth = client.get("/staging/describe")
    assert missing_auth.status_code == 401
    assert missing_auth.json() == {"error": "ADAPTER_AUTH_REQUIRED"}
    assert missing_auth.headers["cache-control"] == "no-store"
    wrong_auth = client.get(
        "/staging/describe",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert wrong_auth.status_code == 401
    assert wrong_auth.json() == {"error": "ADAPTER_AUTH_REQUIRED"}
    non_ascii_auth = client.get(
        "/staging/describe",
        headers=[(b"Authorization", b"Bearer \xff")],
    )
    assert non_ascii_auth.status_code == 401
    assert non_ascii_auth.json() == {"error": "ADAPTER_AUTH_REQUIRED"}

    description = staging(client, "GET", "/staging/describe")
    assert description.status_code == 200
    assert description.headers["cache-control"] == "no-store"
    assert description.json() == {
        "adapterVersion": "1",
        "environment": "test",
        "buildId": BUILD_ID,
        "billingTimeModel": "provider_status",
        "feature": {
            "id": "pipeline_export",
            "method": "GET",
            "path": FEATURE_PATH,
            "denialStatuses": [403],
            "browserPath": "/admin",
            "actionTestId": "pipeline-export-button",
            "resultTestId": "pipeline-export-result",
        },
    }

    adapter_credential_on_feature = client.get(FEATURE_PATH, headers=adapter_headers())
    assert adapter_credential_on_feature.status_code == 401
    assert adapter_credential_on_feature.json() == {"error": "AUTHENTICATION_REQUIRED"}
    assert adapter_credential_on_feature.headers["cache-control"] == "no-store"
    assert ADAPTER_TOKEN not in adapter_credential_on_feature.text

    extra_field = staging(
        client,
        "POST",
        "/staging/users",
        payload={
            "runId": "run-strict",
            "operationId": "create-strict",
            "fixtureMarker": "strict-marker",
            "unexpected": True,
        },
    )
    assert extra_field.status_code == 400
    assert extra_field.json() == {"error": "INVALID_REQUEST"}

    padded_identifier = staging(
        client,
        "POST",
        "/staging/users",
        payload={
            "runId": " run-padded",
            "operationId": "create-padded",
            "fixtureMarker": "strict-marker",
        },
    )
    assert padded_identifier.status_code == 400
    assert padded_identifier.json() == {"error": "INVALID_REQUEST"}

    unknown_without_auth = client.get("/staging/not-a-route")
    assert unknown_without_auth.status_code == 401
    assert unknown_without_auth.json() == {"error": "ADAPTER_AUTH_REQUIRED"}
    unknown = client.get("/staging/not-a-route", headers=adapter_headers())
    assert unknown.status_code == 404
    assert unknown.json() == {"error": "NOT_FOUND"}
    assert unknown.headers["cache-control"] == "no-store"
    wrong_method = client.post(FEATURE_PATH)
    assert wrong_method.status_code == 405
    assert wrong_method.json() == {"error": "METHOD_NOT_ALLOWED"}
    assert wrong_method.headers["cache-control"] == "no-store"

    monkeypatch.setenv("PAYWALLPROOF_REPLAY_SECRET", ADAPTER_TOKEN)
    collapsed_credentials = client.get("/staging/describe", headers=adapter_headers())
    assert collapsed_credentials.status_code == 503
    assert collapsed_credentials.json() == {"error": "TARGET_UNAVAILABLE"}


def test_non_ascii_adapter_credentials_fail_configuration_without_raising(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    monkeypatch.setenv("PAYWALLPROOF_ADAPTER_TOKEN", "adapter-t\u00e9st-token")

    assert get_paywallproof_settings().configured() is False


@pytest.mark.parametrize("method", ("PROPFIND", "MKCOL"))
def test_staging_extension_methods_cannot_bypass_authentication(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)

    for path in ("/staging", "/staging/describe", "/staging/not-a-route"):
        unauthenticated = client.request(method, path)
        authenticated = client.request(
            method,
            path,
            headers=adapter_headers(),
        )

        assert unauthenticated.status_code == 401, path
        assert unauthenticated.json() == {"error": "ADAPTER_AUTH_REQUIRED"}
        assert unauthenticated.headers["cache-control"] == "no-store"
        assert authenticated.status_code == 404, path
        assert authenticated.json() == {"error": "NOT_FOUND"}
        assert authenticated.headers["cache-control"] == "no-store"


def test_replay_payload_rejects_scalar_coercion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)
    original = subscription_event(
        event_id="evt_strict_payload",
        run_id="run-strict-payload",
        customer_id="cus_strict_payload",
        subscription_id="sub_strict_payload",
        created=2_000_000_000,
        status="active",
        cancel_at_period_end=False,
    )
    mutations: tuple[tuple[tuple[str, ...], object], ...] = (
        (("created",), "2000000000"),
        (("livemode",), 0),
        (("data", "object", "cancel_at_period_end"), "false"),
        (("data", "object", "items", "data", "0", "current_period_end"), "2002592000"),
        (("data", "object", "items", "data", "0", "price", "livemode"), 0),
    )

    for path, value in mutations:
        payload = json.loads(json.dumps(original))
        parent: Any = payload
        for part in path[:-1]:
            parent = parent[int(part)] if part.isdigit() else parent[part]
        parent[path[-1]] = value

        response = replay(client, payload)

        assert response.status_code == 400, path
        assert response.json() == {"error": "INVALID_REQUEST"}


def test_local_replay_drives_the_real_pipeline_export_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)
    run_id = "run-revenue-integration"
    free = create_user(client, run_id, "free")
    paid = create_user(client, run_id, "paid")

    repeated = staging(
        client,
        "POST",
        "/staging/users",
        payload={
            "runId": run_id,
            "operationId": f"create-{run_id}-paid",
            "fixtureMarker": f"private-{run_id}-paid",
        },
    )
    assert repeated.status_code == 201
    assert repeated.json() == paid

    free_cookie = create_session(client, run_id, free["principalId"])
    paid_cookie = create_session(client, run_id, paid["principalId"])
    assert client.get(FEATURE_PATH, headers=session_header(free_cookie)).json() == {
        "error": "ACCESS_DENIED"
    }

    customer_id = "cus_replay_revenue_integration"
    linked = staging(
        client,
        "POST",
        f"/staging/users/{paid['principalId']}/customer",
        payload={"runId": run_id, "customerId": customer_id},
    )
    assert linked.status_code == 200

    malformed_native_customer = staging(
        client,
        "POST",
        f"/staging/users/{free['principalId']}/customer",
        payload={"runId": run_id, "customerId": "------------------invalid-----------------"},
    )
    assert malformed_native_customer.status_code == 400
    assert malformed_native_customer.json() == {"error": "INVALID_REQUEST"}

    active = subscription_event(
        event_id="evt_revenue_active",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_revenue_integration",
        created=2_000_000_000,
        status="active",
        cancel_at_period_end=False,
    )
    activated = replay(client, active)
    assert activated.status_code == 200
    assert activated.json() == {
        "received": True,
        "processed": True,
        "duplicate": False,
        "stale": False,
        "mode": "local_replay",
    }

    exported = client.get(FEATURE_PATH, headers=session_header(paid_cookie))
    assert exported.status_code == 200
    assert exported.headers["cache-control"] == "no-store"
    assert exported.json()["fixtureMarker"] == paid["fixtureMarker"]
    assert exported.json()["executionMode"] == "local_replay"
    assert exported.json()["export"] == {
        "id": "export_pipeline_snapshot",
        "exportType": "pipeline_snapshot",
        "status": "ready",
        "recordCount": 2,
    }
    identity = client.get("/api/me", headers=session_header(paid_cookie))
    assert identity.status_code == 200
    assert identity.json()["canExport"] is True
    assert identity.json()["executionMode"] == "local_replay"
    monkeypatch.setenv("CDI_TENANT_ID", "tenant_other")
    wrong_tenant = client.get(FEATURE_PATH, headers=session_header(paid_cookie))
    assert wrong_tenant.status_code == 401
    assert wrong_tenant.json() == {"error": "AUTHENTICATION_REQUIRED"}
    monkeypatch.setenv("CDI_TENANT_ID", "tenant_test")
    scheduled = subscription_event(
        event_id="evt_revenue_scheduled",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_revenue_integration",
        created=2_000_000_100,
        status="active",
        cancel_at_period_end=True,
    )
    assert replay(client, scheduled).status_code == 200
    assert client.get(FEATURE_PATH, headers=session_header(paid_cookie)).status_code == 200

    canceled = subscription_event(
        event_id="evt_revenue_canceled",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_revenue_integration",
        created=2_002_592_101,
        status="canceled",
        cancel_at_period_end=True,
    )
    assert replay(client, canceled).status_code == 200
    denied = client.get(FEATURE_PATH, headers=session_header(paid_cookie))
    assert denied.status_code == 403
    assert denied.json() == {"error": "ACCESS_DENIED"}

    snapshot = staging(
        client,
        "GET",
        f"/staging/users/{paid['principalId']}/billing?runId={run_id}",
    )
    assert snapshot.status_code == 200
    assert snapshot.json() == {
        "principalId": paid["principalId"],
        "runId": run_id,
        "customerId": customer_id,
        "status": "canceled",
        "subscriptionId": "sub_revenue_integration",
        "priceId": PRICE_ID,
        "initialPaymentConfirmed": True,
        "cancelAtPeriodEnd": True,
        "periodEnd": 2_005_184_101,
        "buildId": BUILD_ID,
    }

    for user in (free, paid):
        removed = staging(
            client,
            "DELETE",
            f"/staging/users/{user['principalId']}?runId={run_id}",
        )
        assert removed.status_code == 200
        assert removed.json()["removed"] is True
        repeated_removal = staging(
            client,
            "DELETE",
            f"/staging/users/{user['principalId']}?runId={run_id}",
        )
        assert repeated_removal.status_code == 200

    duplicate_after_cleanup = replay(client, canceled)
    assert duplicate_after_cleanup.status_code == 200
    assert duplicate_after_cleanup.json() == {
        "received": True,
        "processed": False,
        "duplicate": True,
        "stale": False,
        "mode": "local_replay",
    }
    conflicting = json.loads(json.dumps(canceled))
    conflicting["created"] += 1
    conflict_after_cleanup = replay(client, conflicting)
    assert conflict_after_cleanup.status_code == 409
    assert conflict_after_cleanup.json() == {"error": "EVENT_ID_CONFLICT"}


def test_replay_is_signed_idempotent_and_ordered(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)
    run_id = "run-replay-order"
    paid = create_user(client, run_id, "paid")
    customer_id = "cus_replay_order"
    staging(
        client,
        "POST",
        f"/staging/users/{paid['principalId']}/customer",
        payload={"runId": run_id, "customerId": customer_id},
    )
    canceled = subscription_event(
        event_id="evt_latest",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_order",
        created=300,
        status="canceled",
        cancel_at_period_end=True,
    )
    first = replay(client, canceled)
    duplicate = replay(client, canceled)
    assert first.json()["processed"] is True
    assert duplicate.json()["duplicate"] is True

    stale = subscription_event(
        event_id="evt_stale",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_order",
        created=200,
        status="active",
        cancel_at_period_end=False,
    )
    stale_result = replay(client, stale)
    assert stale_result.status_code == 200
    assert stale_result.json()["stale"] is True

    forged = client.post(
        "/staging/replay",
        content=json.dumps(stale),
        headers={
            **adapter_headers(),
            "Content-Type": "application/json",
            "PaywallProof-Replay-Signature": "t=1,v1=" + ("0" * 64),
        },
    )
    assert forged.status_code == 400
    assert forged.json() == {"error": "INVALID_WEBHOOK_SIGNATURE"}

    malformed_signature = client.post(
        "/staging/replay",
        content=json.dumps(stale),
        headers=[
            (b"Authorization", f"Bearer {ADAPTER_TOKEN}".encode("ascii")),
            (b"Content-Type", b"application/json"),
            (
                b"PaywallProof-Replay-Signature",
                f"t={int(time.time())},v1=".encode("ascii") + (b"\xff" * 64),
            ),
        ],
    )
    assert malformed_signature.status_code == 400
    assert malformed_signature.json() == {"error": "INVALID_WEBHOOK_SIGNATURE"}


def test_fixture_mutations_are_bound_to_the_owning_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(monkeypatch, tmp_path / "paywallproof.sqlite")
    client = TestClient(app)
    user = create_user(client, "run-owner", "paid")

    for method, path, payload in (
        (
            "POST",
            f"/staging/users/{user['principalId']}/customer",
            {"runId": "run-other", "customerId": "cus_replay_other"},
        ),
        (
            "POST",
            f"/staging/users/{user['principalId']}/session",
            {"runId": "run-other"},
        ),
    ):
        response = staging(client, method, path, payload=payload)
        assert response.status_code == 403
        assert response.json() == {"error": "RUN_OWNERSHIP_MISMATCH"}

    snapshot = staging(
        client,
        "GET",
        f"/staging/users/{user['principalId']}/billing?runId=run-owner",
    )
    assert snapshot.status_code == 200
    assert snapshot.json()["customerId"] is None
    assert snapshot.json()["status"] == "none"


@pytest.mark.parametrize(
    ("guard_name", "guard_value"),
    (
        ("PAYWALLPROOF_STAGING_ENABLED", "0"),
        ("PAYWALLPROOF_ENVIRONMENT", "production"),
        ("NODE_ENV", "production"),
    ),
)
def test_staging_adapter_is_hidden_outside_test_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    guard_name: str,
    guard_value: str,
) -> None:
    database_path = tmp_path / "paywallproof.sqlite"
    configure_adapter(monkeypatch, database_path)
    client = TestClient(app)
    run_id = "run-production-guard"
    paid = create_user(client, run_id, "paid")
    paid_cookie = create_session(client, run_id, paid["principalId"])
    customer_id = "cus_replay_production_guard"
    staging(
        client,
        "POST",
        f"/staging/users/{paid['principalId']}/customer",
        payload={"runId": run_id, "customerId": customer_id},
    )
    active = subscription_event(
        event_id="evt_production_guard",
        run_id=run_id,
        customer_id=customer_id,
        subscription_id="sub_production_guard",
        created=2_000_000_000,
        status="active",
        cancel_at_period_end=False,
    )
    assert replay(client, active).status_code == 200
    monkeypatch.setenv(guard_name, guard_value)

    for path in ("/staging", "/staging/", "/staging/describe", "/staging/not-a-route"):
        for method in (
            "GET",
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
            "OPTIONS",
            "HEAD",
            "TRACE",
            "CONNECT",
            "PROPFIND",
            "MKCOL",
        ):
            response = client.request(
                method,
                path,
                headers=adapter_headers(),
                follow_redirects=False,
            )

            assert response.status_code == 404, (guard_name, method, path)
            assert response.headers["cache-control"] == "no-store"
            assert "location" not in response.headers
    exported = client.get(FEATURE_PATH, headers=session_header(paid_cookie))
    assert exported.status_code == 200
    assert exported.json()["executionMode"] == "local_replay"


def test_request_body_limit_stops_streaming_before_unread_bytes() -> None:
    messages = iter(
        [
            {
                "type": "http.request",
                "body": b"a" * REQUEST_LIMIT,
                "more_body": True,
            },
            {"type": "http.request", "body": b"b", "more_body": True},
            {"type": "http.request", "body": b"unread", "more_body": False},
        ]
    )
    reads = 0

    async def receive() -> dict[str, Any]:
        nonlocal reads
        reads += 1
        return next(messages)

    request = Request({"type": "http", "method": "POST", "path": "/staging/replay", "headers": []}, receive)

    with pytest.raises(PaywallProofError, match="REQUEST_TOO_LARGE"):
        asyncio.run(limited_body(request))
    assert reads == 2
