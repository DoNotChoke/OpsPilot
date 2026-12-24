"""Entry point: python -m services.alert_bridge."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from services.alert_bridge.app import create_app
from services.alert_bridge.commander import Commander
from services.alert_bridge.dispatcher import Dispatcher
from services.alert_bridge.grouping import Call
from services.alert_bridge.store import PostgresStore
from services.common.app import run
from services.common.cache import TtlCache
from services.common.prometheus import GRAPH, Prometheus


class Settings(BaseSettings):
    """Read from ALERT_BRIDGE_* variables."""

    model_config = SettingsConfigDict(env_prefix="ALERT_BRIDGE_")

    database_url: SecretStr
    gateway_key: SecretStr
    commander_url: str = "http://gateway.agentgateway:8080/a2a/incident-commander"
    prometheus_url: str = "http://kps-prometheus.observability:9090"
    user: str = "admin@kagent.dev"  # the kagent UI shows the sessions of this user
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Receive alerts and send incidents."""
    settings = Settings()
    store = PostgresStore(settings.database_url.get_secret_value())
    key = settings.gateway_key.get_secret_value()
    dispatcher = Dispatcher(store, Commander(settings.commander_url, key, settings.user))
    prometheus, cache = Prometheus(settings.prometheus_url, "shop"), TtlCache(60)

    async def load() -> set[Call]:
        """Which services called each other in the last hour."""
        query = f"sum by (client, server) (increase({GRAPH}_total[1h])) > 0"
        found = await prometheus.query(query)
        return {(series["metric"]["client"], series["metric"]["server"]) for series in found}

    app = create_app(store, lambda: cache.get("calls", load), [dispatcher.run])
    run(app, settings.port, settings.log_level)


if __name__ == "__main__":
    main()
