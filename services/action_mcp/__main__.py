"""Entry point: python -m services.action_mcp."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from services.action_mcp.allowlist import NAMESPACE
from services.action_mcp.postmortems import PostmortemFiles
from services.action_mcp.store import PostgresStore
from services.action_mcp.tools import Backends, build_server
from services.common.app import serve
from services.common.kubernetes import kubernetes_api
from services.common.prometheus import Prometheus


class Settings(BaseSettings):
    """Read from ACTION_* variables. The limits of ADR 0005 and 0006 are not settings."""

    model_config = SettingsConfigDict(env_prefix="ACTION_")

    database_url: SecretStr
    kubernetes_url: str = "https://kubernetes.default.svc"
    prometheus_url: str = "http://kps-prometheus.observability:9090"
    postmortem_dir: Path = Path("/data/postmortems")
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Start the server."""
    settings = Settings()
    backends = Backends(
        cluster=kubernetes_api(settings.kubernetes_url),
        prometheus=Prometheus(settings.prometheus_url, NAMESPACE),
        store=PostgresStore(settings.database_url.get_secret_value()),
        postmortems=PostmortemFiles(settings.postmortem_dir),
    )
    serve(build_server(backends), settings.port, settings.log_level)


if __name__ == "__main__":
    main()
