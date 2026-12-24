"""Documents, and the pieces in which they are searched."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Kind = Literal["runbook", "incident"]
MAX_WORDS = 200  # the model reads about 350 words; shorter pieces have a clearer meaning


@dataclass(frozen=True)
class Document:
    """Something to find. Only the pieces are searched; the rest is for the answer."""

    kind: Kind
    id: str
    title: str
    text: str
    pieces: tuple[str, ...]
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        """Changes whenever the document has to be indexed again."""
        parts = (self.title, self.text, *self.pieces, *sorted(map(str, self.fields.items())))
        return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def split(markdown: str) -> tuple[str, list[str]]:
    """Title and pieces of a text: one per section, more if a section is long."""
    title = ""
    sections: list[tuple[str, list[str]]] = [("", [])]
    for block in re.split(r"\n\s*\n|\n(?=#)", markdown.strip()):
        heading, _, body = block.partition("\n")
        if match := re.match(r"(#+)\s+(.*)", heading):
            if match[1] == "#" and not title:
                title = match[2].strip()
            else:
                sections.append((match[2].strip(), []))
            block = body
        if block.strip():
            sections[-1][1].append(block.strip())
    pieces = []
    for name, blocks in sections:
        label = ": ".join(part for part in (title, name) if part)
        pieces += [f"{label}\n{part}".strip() for part in pack(blocks)]
    return title, pieces


def pack(blocks: list[str]) -> list[str]:
    """Join lines of blocks to parts of at most MAX_WORDS, unless a single line is longer."""
    parts: list[str] = []
    size = MAX_WORDS
    for line in (line for block in blocks for line in block.splitlines()):
        words = len(line.split())
        if size + words > MAX_WORDS:
            parts.append(line)
            size = words
        else:
            parts[-1] += f"\n{line}"
            size += words
    return parts


def runbooks(directory: Path) -> list[Document]:
    """The runbooks in a directory; the file name is the id."""
    found = []
    for path in sorted(directory.glob("*.md")):
        text = path.read_text(encoding="utf-8").strip()
        title, pieces = split(text)
        found.append(Document("runbook", path.stem, title or path.stem, text, tuple(pieces)))
    return found


def incident(incident_id: str, summary: str, root_cause: str, action: str) -> Document:
    """A closed incident. It is found by what was seen and by its cause, not by the action."""
    fields = {"summary": summary, "root_cause": root_cause, "action": action}
    pieces = (f"{summary}\n{root_cause}",)
    return Document("incident", incident_id, incident_id, summary, pieces, fields)
