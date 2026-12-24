"""Find the JSON object that an agent puts at the end of its answer (PROJECT §6.3)."""

import json
import re
from typing import Any

BLOCK = re.compile(r"^```json\s*\n(.*?)\n\s*```", re.DOTALL | re.MULTILINE)


def report_in(text: str) -> dict[str, Any] | None:
    """The last ```json block, or the whole text if it is JSON. Nothing is repaired."""
    blocks = BLOCK.findall(text)
    try:
        value = json.loads(blocks[-1] if blocks else text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
