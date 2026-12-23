"""Entry point: python -m services.opsdata_mcp."""

from pydantic_settings import BaseSettings, SettingsConfigDict

from services.common.app import serve
from services.common.prometheus import Prometheus
from services.opsdata_mcp.backends.changes import KubernetesChanges
from services.opsdata_mcp.backends.loki import LokiLogs
from services.opsdata_mcp.backends.prometheus import PrometheusHealth
from services.opsdata_mcp.backends.tempo import TempoTraces
from services.opsdata_mcp.backends.topology import PrometheusTopology
from services.opsdata_mcp.tools import Backends, build_server


class Settings(BaseSettings):
    """Read from OPSDATA_* variables."""

    model_config = SettingsConfigDict(env_prefix="OPSDATA_")

    prometheus_url: str = "http://kps-prometheus.observability:9090"
    loki_url: str = "http://loki.observability:3100"
    tempo_url: str = "http://tempo.observability:3200"
    kubernetes_url: str = "https://kubernetes.default.svc"
    namespace: str = "shop"
    cache_seconds: float = 15
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Start the server."""
    settings = Settings()
    prometheus = Prometheus(settings.prometheus_url, settings.namespace)
    changes = KubernetesChanges(settings.kubernetes_url, settings.namespace)
    backends = Backends(
        catalog=prometheus,
        health=PrometheusHealth(prometheus),
        topology=PrometheusTopology(prometheus),
        changes=changes,
        logs=LokiLogs(settings.loki_url),
        traces=TempoTraces(settings.tempo_url),
    )
    mcp = build_server(backends, settings.cache_seconds)
    serve(mcp, settings.port, settings.log_level, background=[changes.watch])


if __name__ == "__main__":
    main()
