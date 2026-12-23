"""Postmortems as files on a volume, until Phase 2 brings object storage."""

from pathlib import Path

from services.common.http import BackendError


class PostmortemFiles:
    """One Markdown file per incident; writing again replaces it."""

    def __init__(self, directory: Path) -> None:
        """Use a directory on the volume."""
        self._directory = directory

    def write(self, incident_id: str, markdown: str) -> str:
        """Write the file in one step and return its URI."""
        path = self._directory / f"{incident_id}.md"
        part = path.with_name(f".{path.name}.part")
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            part.write_text(markdown, encoding="utf-8")
            part.replace(path)
        except (OSError, UnicodeEncodeError) as err:
            raise BackendError(f"The postmortem was not written: {type(err).__name__}") from err
        return path.as_uri()
