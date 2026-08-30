import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.main import app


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
    return response.json()["cookie"]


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


def test_staging_adapter_is_hidden_outside_test_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_adapter(
        monkeypatch,
        tmp_path / "paywallproof.sqlite",
        environment="production",
    )

    response = TestClient(app).get("/staging/describe", headers=adapter_headers())

    assert response.status_code == 404
    assert response.json() == {"error": "NOT_FOUND"}
    assert response.headers["cache-control"] == "no-store"
