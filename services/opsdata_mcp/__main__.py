"""Entry point: python -m services.opsdata_mcp."""

from pydantic_settings import BaseSettings, SettingsConfigDict

from services.common.app import serve
from services.opsdata_mcp.backends.prometheus import PrometheusHealth
from services.opsdata_mcp.tools import build_server


class Settings(BaseSettings):
    """Read from OPSDATA_* variables."""

    model_config = SettingsConfigDict(env_prefix="OPSDATA_")

    prometheus_url: str = "http://kps-prometheus.observability:9090"
    namespace: str = "shop"
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Start the server."""
    settings = Settings()
    backend = PrometheusHealth(settings.prometheus_url, settings.namespace)
    serve(build_server(backend), settings.port, settings.log_level)


if __name__ == "__main__":
    main()
