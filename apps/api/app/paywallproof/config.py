from dataclasses import dataclass
from os import getenv
from pathlib import Path
import secrets


def constant_time_ascii_equal(left: str, right: str) -> bool:
    if not left.isascii() or not right.isascii():
        return False
    return secrets.compare_digest(left.encode("ascii"), right.encode("ascii"))


@dataclass(frozen=True, slots=True)
class PaywallProofSettings:
    staging_enabled: bool
    environment: str
    node_environment: str
    adapter_token: str | None
    replay_secret: str | None
    price_id: str | None
    build_id: str | None
    database_path: Path | None

    @property
    def available(self) -> bool:
        return (
            self.staging_enabled
            and self.environment == "test"
            and self.node_environment != "production"
        )

    def configured(self) -> bool:
        if not all(
            (self.adapter_token, self.replay_secret, self.price_id, self.build_id, self.database_path)
        ):
            return False
        if self.adapter_token is None or self.replay_secret is None:
            return False
        return (
            len(self.adapter_token) >= 16
            and len(self.replay_secret) >= 16
            and self.adapter_token.isascii()
            and self.replay_secret.isascii()
            and not constant_time_ascii_equal(self.adapter_token, self.replay_secret)
        )


def get_paywallproof_settings() -> PaywallProofSettings:
    database_path = getenv("PAYWALLPROOF_DATABASE_PATH")
    return PaywallProofSettings(
        staging_enabled=getenv("PAYWALLPROOF_STAGING_ENABLED") == "1",
        environment=getenv("PAYWALLPROOF_ENVIRONMENT", "development"),
        node_environment=getenv("NODE_ENV", "development"),
        adapter_token=getenv("PAYWALLPROOF_ADAPTER_TOKEN"),
        replay_secret=getenv("PAYWALLPROOF_REPLAY_SECRET"),
        price_id=getenv("PAYWALLPROOF_PRICE_ID"),
        build_id=getenv("PAYWALLPROOF_BUILD_ID"),
        database_path=Path(database_path) if database_path else None,
    )
