"""Entry point: python -m services.action_mcp."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from services.action_mcp.proposals import PostgresProposals
from services.action_mcp.tools import build_server
from services.common.app import serve
from services.common.kubernetes import kubernetes_api


class Settings(BaseSettings):
    """Read from ACTION_* variables. The limits of ADR 0005 are not settings."""

    model_config = SettingsConfigDict(env_prefix="ACTION_")

    database_url: SecretStr
    kubernetes_url: str = "https://kubernetes.default.svc"
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Start the server."""
    settings = Settings()
    store = PostgresProposals(settings.database_url.get_secret_value())
    mcp = build_server(kubernetes_api(settings.kubernetes_url), store)
    serve(mcp, settings.port, settings.log_level)


if __name__ == "__main__":
    main()
