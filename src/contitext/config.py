"""Environment-only configuration for the Contitext service."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Mapping

from contitext.auth import AuthenticationError


class ConfigurationError(RuntimeError):
    """Raised when required service configuration is missing or unsafe."""


LEGACY_TOKENS = (
    "configuration-file tokens are no longer supported (CONTITEXT_AUTH_TOKENS / "
    "CONTITEXT_AUTH_MODE=config). Back up the database, import the tokens once with "
    "`contitext credential import-config`, remove CONTITEXT_AUTH_TOKENS and "
    "CONTITEXT_AUTH_MODE from the service configuration, then restart. "
    "See docs/upgrading-to-0.13.md."
)


@dataclass(frozen=True)
class Settings:
    database_url: str
    resource_url: str | None = None

    def credential_resolver(self, session_factory):
        if session_factory is None:
            raise AuthenticationError("database credential resolver requires a database session")
        from contitext.credentials import DatabaseTokenStore
        return DatabaseTokenStore(session_factory, resource=self.resource_url)

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        testing: bool = False,
        require_auth: bool = True,
        allow_legacy_tokens: bool = False,
    ) -> "Settings":
        """Read service settings.

        ``allow_legacy_tokens`` is only for the one-time
        ``credential import-config`` migration, which reads the old token map.
        """
        values = os.environ if environ is None else environ
        database_key = "CONTITEXT_TEST_DATABASE_URL" if testing else "DATABASE_URL"
        database_url = values.get(database_key, "").strip()
        auth_mode = values.get("CONTITEXT_AUTH_MODE", "").strip()
        legacy = auth_mode not in {"", "database"} or bool(values.get("CONTITEXT_AUTH_TOKENS", "").strip())
        if legacy and not allow_legacy_tokens:
            raise ConfigurationError(LEGACY_TOKENS)

        if not database_url:
            raise ConfigurationError("missing required environment configuration: " + database_key)
        if not database_url.startswith(("postgresql+psycopg://", "postgresql://")):
            raise ConfigurationError("Contitext requires a PostgreSQL database URL")
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
        if testing and "test" not in database_url.rsplit("/", 1)[-1].lower():
            raise ConfigurationError("test database URL must name a dedicated test database")

        workspace = values.get("CONTITEXT_COMPATIBILITY_WORKSPACE", "").strip()
        if workspace:
            from contitext.namespaces import validate_slug
            try:
                validate_slug(workspace)
            except ValueError as exc:
                raise ConfigurationError("invalid CONTITEXT_COMPATIBILITY_WORKSPACE") from exc

        resource_url = values.get("CONTITEXT_RESOURCE_URL") or None
        if resource_url:
            from contitext.urls import secure_url
            try:
                resource_url = secure_url(resource_url)
            except ValueError as exc:
                raise ConfigurationError("invalid CONTITEXT_RESOURCE_URL") from exc
        return cls(database_url=database_url, resource_url=resource_url)
