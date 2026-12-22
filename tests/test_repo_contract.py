import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

STANDARD_TARGETS = [
    "cluster-up",
    "cluster-down",
    "up",
    "down",
    "status",
    "lint",
    "test",
    "test-int",
    "typecheck",
    "build",
    "llm-smoke",
    "chaos",
    "chaos-stop",
    "eval",
    "port-forward",
]

TODO_TARGETS = [
    ("llm-smoke", "P1-01"),
    ("build", "P1-04"),
    ("eval", "P1-10"),
]


def run_make(*args: str) -> subprocess.CompletedProcess[str]:
    """Run make in the repo root and capture output."""
    return subprocess.run(
        ["make", "--no-print-directory", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_help_lists_every_standard_target() -> None:
    """`make help` documents all targets from CLAUDE.md §3."""
    result = run_make("help")
    assert result.returncode == 0
    listed = {line.split()[0] for line in result.stdout.splitlines() if line.strip()}
    assert set(STANDARD_TARGETS) <= listed


@pytest.mark.parametrize(("target", "task_id"), TODO_TARGETS)
def test_unimplemented_target_prints_todo_with_task_id(target: str, task_id: str) -> None:
    """Placeholder targets exit 0 and name the task that will implement them."""
    result = run_make(target)
    assert result.returncode == 0
    assert "TODO" in result.stdout
    assert task_id in result.stdout


def test_chaos_without_a_scenario_explains_usage() -> None:
    """`make chaos` alone must not inject anything."""
    result = run_make("chaos")
    assert result.returncode != 0
    assert "SCENARIO=S01" in result.stdout + result.stderr


def test_env_example_declares_llm_settings() -> None:
    """`.env.example` lists the LLM env vars read by services."""
    keys = {
        line.split("=", 1)[0]
        for line in (ROOT / ".env.example").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    }
    assert {"LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"} <= keys


@pytest.mark.parametrize("path", [".env", ".env.local", "data/truth/x.jsonl", ".venv/x"])
def test_local_only_paths_are_git_ignored(path: str) -> None:
    """Secrets, local data and venv never get staged."""
    result = subprocess.run(
        ["git", "check-ignore", "-q", path], cwd=ROOT, capture_output=True, check=False
    )
    assert result.returncode == 0


def version_row(component: str) -> str:
    """The versions.md table row whose first cell starts with a component name."""
    rows = (ROOT / "versions.md").read_text().splitlines()
    return next(r for r in rows if r.lower().startswith(f"| {component} "))


def image_tags(component: str) -> list[str]:
    """Tags listed for a component in scripts/arm64-images.txt."""
    lines = (ROOT / "scripts/arm64-images.txt").read_text().splitlines()
    images = [line.split()[1] for line in lines if line.startswith(f"{component} ")]
    return [image.rsplit(":", 1)[1] for image in images]


@pytest.mark.parametrize("component", ["kagent", "agentgateway", "chaos mesh", "pgvector"])
def test_checked_images_match_the_pinned_version(component: str) -> None:
    """The arm64 check covers the same tags that versions.md pins."""
    tags = image_tags(component.replace(" ", "-"))
    assert tags
    assert [tag for tag in tags if tag.removeprefix("v") not in version_row(component)] == []


def test_kagent_line_has_ordinary_agent_pods() -> None:
    """ADR 0004: stay on 0.10.x, whose Agent CRD is kagent.dev/v1alpha2 without Substrate."""
    row = version_row("kagent")
    assert "| 0.10." in row
    assert "`kagent.dev/v1alpha2`" in row


@pytest.mark.parametrize("component", ["gateway api crds", "mcp python sdk", "embedding model"])
def test_phase_1_components_are_pinned(component: str) -> None:
    """Every component Phase 1 adds has an exact version in versions.md."""
    assert re.search(r"\d+\.\d+", version_row(component))
