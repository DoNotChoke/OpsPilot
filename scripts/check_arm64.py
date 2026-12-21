"""Check whether images have a linux/arm64 variant (P0-02).

Reads a `<component> <image-ref>` list, then runs `docker buildx imagetools inspect --raw`
on each ref (registry read-only) and prints a markdown table: yes / no / unknown.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ARM64 = "yes"
NO_ARM64 = "no"
UNKNOWN = "unknown"

DEFAULT_LIST = Path(__file__).with_name("arm64-images.txt")

Runner = Callable[[list[str]], str]


@dataclass(frozen=True)
class ImageRef:
    """One line of the image list: component key and image reference."""

    component: str
    ref: str


@dataclass
class Result:
    """Outcome of inspecting one image reference."""

    image: ImageRef
    platforms: list[str] | None
    verdict: str
    error: str = field(default="")


def parse_image_list(text: str) -> list[ImageRef]:
    """Parse `<component> <image-ref>` lines; `#` starts a comment."""
    refs: list[ImageRef] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ValueError(f"line {lineno}: expected '<component> <image-ref>', got '{raw}'")
        refs.append(ImageRef(parts[0], parts[1]))
    return refs


def _platform_string(p: dict[str, Any]) -> str | None:
    """Format a platform dict as os/arch[/variant], or None when unknown."""
    os_, arch = p.get("os"), p.get("architecture")
    if not os_ or not arch or "unknown" in (os_, arch):
        return None
    variant = p.get("variant")
    return f"{os_}/{arch}/{variant}" if variant else f"{os_}/{arch}"


def platforms_from_manifest(raw: dict[str, Any]) -> list[str] | None:
    """Return platforms of an index/manifest list, or None for a single manifest."""
    manifests = raw.get("manifests")
    if not isinstance(manifests, list):
        return None
    found = (_platform_string(m.get("platform") or {}) for m in manifests)
    return [p for p in found if p is not None]


def platform_from_config(cfg: dict[str, Any]) -> str | None:
    """Return os/arch[/variant] from an image config blob."""
    return _platform_string(cfg)


def verdict(platforms: list[str] | None) -> str:
    """Map a platform list to yes / no / unknown."""
    if not platforms:
        return UNKNOWN
    has_arm64 = any(p == "linux/arm64" or p.startswith("linux/arm64/") for p in platforms)
    return ARM64 if has_arm64 else NO_ARM64


def docker_runner(args: list[str]) -> str:
    """Run `docker buildx imagetools inspect` with args; raise with stderr on failure."""
    proc = subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines() or ["unknown error"]
        raise RuntimeError(lines[-1])
    return proc.stdout


def check_ref(image: ImageRef, runner: Runner = docker_runner) -> Result:
    """Inspect one ref; single manifests fall back to the image config for arch."""
    try:
        raw = json.loads(runner(["--raw", image.ref]))
        platforms = platforms_from_manifest(raw)
        if platforms is None:
            cfg = json.loads(runner(["--format", "{{json .Image}}", image.ref]))
            single = platform_from_config(cfg)
            platforms = [single] if single else []
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return Result(image, None, UNKNOWN, error=str(exc))
    return Result(image, platforms, verdict(platforms))


def render_table(results: Sequence[Result]) -> str:
    """Render results as a markdown table."""
    lines = ["| Component | Image | Platform | arm64 |", "|---|---|---|---|"]
    for r in results:
        plats = ", ".join(r.platforms) if r.platforms else f"error: {r.error or 'none'}"
        lines.append(f"| {r.image.component} | `{r.image.ref}` | {plats} | {r.verdict} |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry: check every image in the list and print the table plus a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("list_file", nargs="?", type=Path, default=DEFAULT_LIST)
    parser.add_argument("--jobs", type=int, default=8)
    args = parser.parse_args(argv)
    images = parse_image_list(args.list_file.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(check_ref, images))
    print(render_table(results))
    counts = {v: sum(r.verdict == v for r in results) for v in (ARM64, NO_ARM64, UNKNOWN)}
    print(f"\nTotal {len(results)} images: " + ", ".join(f"{k} {n}" for k, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
