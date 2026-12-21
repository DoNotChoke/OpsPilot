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
    "eval",
    "port-forward",
]

TODO_TARGETS = [
    ("cluster-up", "P0-03"),
    ("cluster-down", "P0-03"),
    ("status", "P0-03"),
    ("up", "P0-04"),
    ("down", "P0-04"),
    ("port-forward", "P0-05"),
    ("llm-smoke", "P1-01"),
    ("build", "P1-04"),
    ("test-int", "P1-04"),
    ("chaos", "P1-08"),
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
