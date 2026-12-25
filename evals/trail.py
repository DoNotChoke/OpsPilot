"""What the agents told the commander, read from its kagent session."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

AGENT = "kagent__NS__"


@dataclass(frozen=True)
class Answer:
    """The text that one agent gave back, and when."""

    agent: str
    text: str
    at: datetime


def _parts(data: Any) -> list[Any]:
    """The parts of an event, which kagent stores as JSON text."""
    try:
        value = json.loads(data) if isinstance(data, str) else data
        parts = value["content"]["parts"]
    except (ValueError, TypeError, KeyError):
        return []
    return parts if isinstance(parts, list) else []


def answers(events: Iterable[dict[str, Any]]) -> list[Answer]:
    """Answers of the agents, oldest first. One that waits for approval has none yet."""
    found = []
    for event in events:
        for part in _parts(event["data"]):
            response = part.get("functionResponse") if isinstance(part, dict) else None
            if not isinstance(response, dict):
                continue
            name, content = response.get("name"), response.get("response")
            text = content.get("result") if isinstance(content, dict) else None
            if isinstance(name, str) and name.startswith(AGENT) and isinstance(text, str):
                agent = name.removeprefix(AGENT).replace("_", "-")
                found.append(Answer(agent, text, datetime.fromisoformat(event["created_at"])))
    return sorted(found, key=lambda answer: answer.at)


def last(found: Sequence[Answer], agent: str) -> Answer | None:
    """The newest answer of an agent."""
    return next((answer for answer in reversed(found) if answer.agent == agent), None)
