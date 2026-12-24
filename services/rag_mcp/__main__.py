"""Entry point: python -m services.rag_mcp."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from services.common.app import serve
from services.rag_mcp.documents import runbooks
from services.rag_mcp.embedding import LocalModel
from services.rag_mcp.index import Index
from services.rag_mcp.ingest import ingest
from services.rag_mcp.tools import build_server


class Settings(BaseSettings):
    """Read from RAG_* variables."""

    model_config = SettingsConfigDict(env_prefix="RAG_")

    database_url: SecretStr
    assets_dir: Path = Path("assets")  # the model and the runbooks, see assets.py
    port: int = 8000
    log_level: str = "INFO"


def main() -> None:
    """Start the server; it indexes the runbooks while it already answers."""
    settings = Settings()
    documents = runbooks(settings.assets_dir / "runbooks")
    if not documents:
        raise SystemExit(f"no runbooks in {settings.assets_dir / 'runbooks'}")
    embedder = LocalModel(settings.assets_dir / "model")
    index = Index(settings.database_url.get_secret_value(), embedder)
    background = [lambda: ingest(index, documents)]
    serve(build_server(index), settings.port, settings.log_level, background)


if __name__ == "__main__":
    main()
