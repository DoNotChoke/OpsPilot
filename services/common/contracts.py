"""Which messages break the contract of their topic. The same schemas as in contracts/.

Spark and Flink both use this, so that they refuse the same messages.
"""

import json
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import fastjsonschema

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
REASON = 300  # letters


@cache
def _check(topic: str) -> Callable[[Any], Any]:
    """The schema of a topic as compiled code, ten times faster than reading it each time."""
    entry = json.loads((CONTRACTS / "registry.json").read_text())[topic]
    schema = json.loads((CONTRACTS / entry["schema"]).read_text())
    found: Callable[[Any], Any] = fastjsonschema.compile(schema, use_default=False)
    return found


def problem(topic: str, message: str) -> str | None:
    """Why a message breaks its contract, or None."""
    try:
        _check(topic)(json.loads(message))
    except fastjsonschema.JsonSchemaValueException as err:
        return str(err.message)[:REASON]
    except ValueError as err:
        return f"not JSON: {err}"[:REASON]
    return None
