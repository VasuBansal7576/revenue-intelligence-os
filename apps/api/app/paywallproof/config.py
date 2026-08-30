from dataclasses import dataclass
from os import getenv
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PaywallProofSettings:
    staging_enabled: bool
    environment: str
    adapter_token: str | None
    replay_secret: str | None
    price_id: str | None
    build_id: str | None
    database_path: Path | None

    @property
    def available(self) -> bool:
        return self.staging_enabled and self.environment == "test"

    def configured(self) -> bool:
        return all(
            (
                self.adapter_token,
                self.replay_secret,
                self.price_id,
                self.build_id,
                self.database_path,
            )
        )


def get_paywallproof_settings() -> PaywallProofSettings:
    database_path = getenv("PAYWALLPROOF_DATABASE_PATH")
    return PaywallProofSettings(
        staging_enabled=getenv("PAYWALLPROOF_STAGING_ENABLED") == "1",
        environment=getenv("PAYWALLPROOF_ENVIRONMENT", "development"),
        adapter_token=getenv("PAYWALLPROOF_ADAPTER_TOKEN"),
        replay_secret=getenv("PAYWALLPROOF_REPLAY_SECRET"),
        price_id=getenv("PAYWALLPROOF_PRICE_ID"),
        build_id=getenv("PAYWALLPROOF_BUILD_ID"),
        database_path=Path(database_path) if database_path else None,
    )
