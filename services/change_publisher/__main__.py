"""Entry point: python -m services.change_publisher."""

from functools import partial

from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.applications import Starlette

from services.change_publisher.kafka import KafkaTopic
from services.change_publisher.publisher import Publisher, repeat
from services.common.app import add_basics, run
from services.common.changes import Comparison, ShopWatcher


class Settings(BaseSettings):
    """Read from CHANGE_PUBLISHER_* variables."""

    model_config = SettingsConfigDict(env_prefix="CHANGE_PUBLISHER_")

    kafka_bootstrap: str = "events-kafka-bootstrap.kafka:9092"
    topic: str = "change.events"
    kubernetes_url: str = "https://kubernetes.default.svc"
    namespace: str = "shop"
    interval_seconds: float = 5
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Watch the shop and publish what changes."""
    settings = Settings()
    shop = ShopWatcher(settings.kubernetes_url, settings.namespace, Comparison())
    publisher = Publisher(shop, KafkaTopic(settings.kafka_bootstrap, settings.topic))
    steps = (publisher.look, publisher.deliver)
    loops = [partial(repeat, step, settings.interval_seconds) for step in steps]
    run(add_basics(Starlette(), loops), settings.port, settings.log_level)


if __name__ == "__main__":
    main()
