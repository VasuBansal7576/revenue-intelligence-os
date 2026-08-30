from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import secrets
import sqlite3
import time
from typing import Iterator, Literal
from uuid import uuid4

from app.paywallproof.errors import PaywallProofError


SESSION_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
BillingStatus = Literal["none", "active", "canceled"]
BillingMode = Literal["none", "local_replay"]


def billing_status(value: object) -> BillingStatus:
    if value == "none":
        return "none"
    if value == "active":
        return "active"
    if value == "canceled":
        return "canceled"
    raise PaywallProofError("TARGET_UNAVAILABLE", 503)


def billing_mode(value: object) -> BillingMode:
    if value == "none":
        return "none"
    if value == "local_replay":
        return "local_replay"
    raise PaywallProofError("TARGET_UNAVAILABLE", 503)


@dataclass(frozen=True, slots=True)
class UserRecord:
    principal_id: str
    run_id: str
    tenant_id: str
    fixture_marker: str
    customer_id: str | None
    status: BillingStatus
    subscription_id: str | None
    price_id: str | None
    initial_payment_confirmed: bool
    cancel_at_period_end: bool
    period_end: int | None
    billing_mode: BillingMode
    last_event_created: int


@dataclass(frozen=True, slots=True)
class BillingProjection:
    customer_id: str
    subscription_id: str
    price_id: str
    status: Literal["active", "canceled"]
    initial_payment_confirmed: bool
    cancel_at_period_end: bool
    period_end: int


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class PaywallProofStore:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(
            self.database_path,
            timeout=5,
            isolation_level=None,
        )
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA journal_mode = WAL")
        database.execute("PRAGMA foreign_keys = ON")
        database.execute("PRAGMA busy_timeout = 5000")
        database.executescript(
            """
            CREATE TABLE IF NOT EXISTS paywallproof_users (
              id TEXT PRIMARY KEY,
              run_id TEXT NOT NULL,
              tenant_id TEXT NOT NULL,
              fixture_marker TEXT NOT NULL,
              customer_id TEXT UNIQUE,
              status TEXT NOT NULL DEFAULT 'none',
              subscription_id TEXT,
              price_id TEXT,
              initial_payment_confirmed INTEGER NOT NULL DEFAULT 0,
              cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
              period_end INTEGER,
              billing_mode TEXT NOT NULL DEFAULT 'none',
              last_event_created INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS paywallproof_operations (
              operation_id TEXT PRIMARY KEY,
              run_id TEXT NOT NULL,
              fixture_marker TEXT NOT NULL,
              principal_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paywallproof_sessions (
              token_hash TEXT PRIMARY KEY,
              principal_id TEXT NOT NULL REFERENCES paywallproof_users(id) ON DELETE CASCADE,
              expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paywallproof_events (
              event_id TEXT PRIMARY KEY,
              payload_hash TEXT NOT NULL,
              mode TEXT NOT NULL,
              run_id TEXT NOT NULL,
              principal_id TEXT NOT NULL,
              created INTEGER NOT NULL,
              received_at INTEGER NOT NULL
            );
            """
        )
        return database

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as database:
            database.execute("BEGIN IMMEDIATE")
            try:
                yield database
            except Exception:
                database.rollback()
                raise
            else:
                database.commit()

    @staticmethod
    def _user(row: sqlite3.Row | None) -> UserRecord | None:
        if row is None:
            return None
        return UserRecord(
            principal_id=row["id"],
            run_id=row["run_id"],
            tenant_id=row["tenant_id"],
            fixture_marker=row["fixture_marker"],
            customer_id=row["customer_id"],
            status=billing_status(row["status"]),
            subscription_id=row["subscription_id"],
            price_id=row["price_id"],
            initial_payment_confirmed=bool(row["initial_payment_confirmed"]),
            cancel_at_period_end=bool(row["cancel_at_period_end"]),
            period_end=row["period_end"],
            billing_mode=billing_mode(row["billing_mode"]),
            last_event_created=row["last_event_created"],
        )

    @classmethod
    def _find_user(cls, database: sqlite3.Connection, principal_id: str) -> UserRecord | None:
        return cls._user(
            database.execute(
                "SELECT * FROM paywallproof_users WHERE id = ?",
                (principal_id,),
            ).fetchone()
        )

    @classmethod
    def _owned_user(
        cls,
        database: sqlite3.Connection,
        principal_id: str,
        run_id: str,
    ) -> UserRecord:
        user = cls._find_user(database, principal_id)
        if user is None:
            raise PaywallProofError("USER_NOT_FOUND", 404)
        if user.run_id != run_id:
            raise PaywallProofError("RUN_OWNERSHIP_MISMATCH", 403)
        return user

    def create_user(
        self,
        *,
        run_id: str,
        operation_id: str,
        fixture_marker: str,
        tenant_id: str,
    ) -> dict[str, str]:
        with self._transaction() as database:
            previous = database.execute(
                "SELECT * FROM paywallproof_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if previous is not None:
                if previous["run_id"] != run_id or previous["fixture_marker"] != fixture_marker:
                    raise PaywallProofError("OPERATION_CONFLICT", 409)
                if self._find_user(database, previous["principal_id"]) is None:
                    raise PaywallProofError("FIXTURE_ALREADY_REMOVED", 410)
                return {
                    "principalId": previous["principal_id"],
                    "runId": previous["run_id"],
                    "fixtureMarker": previous["fixture_marker"],
                }
            principal_id = f"usr_{uuid4()}"
            database.execute(
                "INSERT INTO paywallproof_users (id, run_id, tenant_id, fixture_marker) VALUES (?, ?, ?, ?)",
                (principal_id, run_id, tenant_id, fixture_marker),
            )
            database.execute(
                "INSERT INTO paywallproof_operations (operation_id, run_id, fixture_marker, principal_id) VALUES (?, ?, ?, ?)",
                (operation_id, run_id, fixture_marker, principal_id),
            )
            return {
                "principalId": principal_id,
                "runId": run_id,
                "fixtureMarker": fixture_marker,
            }

    def link_customer(
        self,
        *,
        principal_id: str,
        run_id: str,
        customer_id: str,
    ) -> None:
        with self._transaction() as database:
            user = self._owned_user(database, principal_id, run_id)
            if user.customer_id is not None and user.customer_id != customer_id:
                raise PaywallProofError("CUSTOMER_ALREADY_LINKED", 409)
            other = database.execute(
                "SELECT id FROM paywallproof_users WHERE customer_id = ? AND id != ?",
                (customer_id, principal_id),
            ).fetchone()
            if other is not None:
                raise PaywallProofError("CUSTOMER_ALREADY_OWNED", 409)
            database.execute(
                "UPDATE paywallproof_users SET customer_id = ? WHERE id = ?",
                (customer_id, principal_id),
            )

    def create_session(self, *, principal_id: str, run_id: str) -> dict[str, str]:
        with self._transaction() as database:
            self._owned_user(database, principal_id, run_id)
            now = int(time.time() * 1000)
            expires_at = now + 15 * 60 * 1000
            token = secrets.token_urlsafe(32)
            database.execute(
                "DELETE FROM paywallproof_sessions WHERE expires_at <= ?",
                (now,),
            )
            database.execute(
                "INSERT INTO paywallproof_sessions (token_hash, principal_id, expires_at) VALUES (?, ?, ?)",
                (token_hash(token), principal_id, expires_at),
            )
            expires_iso = time.strftime(
                "%Y-%m-%dT%H:%M:%S",
                time.gmtime(expires_at / 1000),
            )
            return {
                "cookie": f"pp_session={token}",
                "expiresAt": f"{expires_iso}.{expires_at % 1000:03d}Z",
            }

    def session_user(self, token: str | None) -> UserRecord | None:
        if token is None or SESSION_TOKEN.fullmatch(token) is None:
            return None
        with closing(self._connect()) as database:
            row = database.execute(
                """
                SELECT users.*
                FROM paywallproof_users AS users
                JOIN paywallproof_sessions AS sessions ON sessions.principal_id = users.id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash(token), int(time.time() * 1000)),
            ).fetchone()
            return self._user(row)

    def billing_snapshot(self, *, principal_id: str, run_id: str) -> UserRecord:
        with closing(self._connect()) as database:
            return self._owned_user(database, principal_id, run_id)

    def remove_user(self, *, principal_id: str, run_id: str) -> None:
        with self._transaction() as database:
            user = self._find_user(database, principal_id)
            if user is None:
                receipt = database.execute(
                    "SELECT run_id FROM paywallproof_operations WHERE principal_id = ?",
                    (principal_id,),
                ).fetchone()
                if receipt is None:
                    raise PaywallProofError("USER_NOT_FOUND", 404)
                if receipt["run_id"] != run_id:
                    raise PaywallProofError("RUN_OWNERSHIP_MISMATCH", 403)
                return
            if user.run_id != run_id:
                raise PaywallProofError("RUN_OWNERSHIP_MISMATCH", 403)
            database.execute(
                "DELETE FROM paywallproof_users WHERE id = ?",
                (principal_id,),
            )

    def apply_replay_event(
        self,
        *,
        event_id: str,
        raw_body: bytes,
        created: int,
        customer_id: str,
        project_billing: Callable[[UserRecord], BillingProjection],
    ) -> Literal["processed", "duplicate", "stale"]:
        payload_hash = hashlib.sha256(raw_body).hexdigest()
        with self._transaction() as database:
            previous = database.execute(
                "SELECT payload_hash, mode FROM paywallproof_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if previous is not None:
                if previous["payload_hash"] != payload_hash or previous["mode"] != "local_replay":
                    raise PaywallProofError("EVENT_ID_CONFLICT", 409)
                return "duplicate"
            current = self._user(
                database.execute(
                    "SELECT * FROM paywallproof_users WHERE customer_id = ?",
                    (customer_id,),
                ).fetchone()
            )
            if current is None:
                raise PaywallProofError("CUSTOMER_NOT_OWNED", 403)
            billing = project_billing(current)
            if current.customer_id != billing.customer_id:
                raise PaywallProofError("CUSTOMER_MAPPING_CHANGED", 409)
            if current.billing_mode not in ("none", "local_replay"):
                raise PaywallProofError("BILLING_MODE_CONFLICT", 409)
            if current.subscription_id is not None and current.subscription_id != billing.subscription_id:
                raise PaywallProofError("MULTIPLE_SUBSCRIPTIONS_UNSUPPORTED", 422)
            database.execute(
                """
                INSERT INTO paywallproof_events
                  (event_id, payload_hash, mode, run_id, principal_id, created, received_at)
                VALUES (?, ?, 'local_replay', ?, ?, ?, ?)
                """,
                (
                    event_id,
                    payload_hash,
                    current.run_id,
                    current.principal_id,
                    created,
                    int(time.time() * 1000),
                ),
            )
            if created < current.last_event_created:
                return "stale"
            payment_confirmed = billing.initial_payment_confirmed or (
                current.subscription_id == billing.subscription_id
                and current.initial_payment_confirmed
            )
            database.execute(
                """
                UPDATE paywallproof_users
                SET status = ?, subscription_id = ?, price_id = ?,
                    initial_payment_confirmed = ?, cancel_at_period_end = ?,
                    period_end = ?, billing_mode = 'local_replay', last_event_created = ?
                WHERE id = ?
                """,
                (
                    billing.status,
                    billing.subscription_id,
                    billing.price_id,
                    int(payment_confirmed),
                    int(billing.cancel_at_period_end),
                    billing.period_end,
                    created,
                    current.principal_id,
                ),
            )
            return "processed"
