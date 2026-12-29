"""The contracts of the Kafka topics: which schema, key and dead-letter topic belong to a topic."""

import json
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
DEAD_LETTER = {"schema": "topics/dlq.schema.json", "key": "none"}


@cache
def registry() -> dict[str, dict[str, str]]:
    """All topics by name; a name can end in `*`."""
    entries: dict[str, dict[str, str]] = json.loads((CONTRACTS / "registry.json").read_text())
    return entries


def contract(topic: str) -> dict[str, str]:
    """The entry of a topic, also for a dead-letter topic."""
    if topic in {entry["dlq"] for entry in registry().values()}:
        return DEAD_LETTER
    for name, entry in registry().items():
        if fnmatchcase(topic, name):
            return entry
    raise KeyError(f"{topic} is not in contracts/registry.json")


@cache
def _validator(schema: str) -> Draft202012Validator:
    """The validator of one schema file."""
    return Draft202012Validator(json.loads((CONTRACTS / schema).read_text()))


def _keys(kind: str, message: Any) -> set[str] | None:
    """Keys that a valid message can have, or None if the message does not tell."""
    if kind == "trace_id":
        return {
            span["traceId"]
            for resource in message["resourceSpans"]
            for scope in resource["scopeSpans"]
            for span in scope["spans"]
        }
    return {message[kind]} if kind in ("target", "fingerprint", "service") else None


def problems(topic: str, key: str | None, message: Any) -> list[str]:
    """Why a message breaks the contract of its topic; empty if it does not."""
    entry = contract(topic)
    errors = _validator(entry["schema"]).iter_errors(message)
    if found := [f"{error.json_path}: {error.message[:200]}" for error in errors]:
        return found
    keys = _keys(entry["key"], message)
    return [] if keys is None or keys == {key} else [f"the key is not the {entry['key']}"]


def example(topic: str) -> tuple[str | None, dict[str, Any]]:
    """Key and message of the example that belongs to a contract."""
    name = Path(contract(topic)["schema"]).name.removesuffix(".schema.json")
    content = json.loads((CONTRACTS / "topics/examples" / f"{name}.json").read_text())
    return content["key"], content["message"]
