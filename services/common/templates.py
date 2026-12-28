"""Groups log messages that say the same with other values.

opsdata-mcp and the Spark jobs both use this, so that an id means the same everywhere. Needs only
the standard library, because the image of Spark has nothing else of the services.
"""

import hashlib
import re

VARIABLE = re.compile(r"\S*\d\S*(\s+\S*\d\S*)*")  # words with a digit, several as one


def template_id(message: str) -> str:
    """Same for messages that differ only in words with a digit."""
    template = VARIABLE.sub("<*>", message)
    return hashlib.sha256(template.encode()).hexdigest()[:8]
