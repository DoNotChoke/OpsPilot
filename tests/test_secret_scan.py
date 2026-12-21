import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    shutil.which("gitleaks") is None,
    reason="gitleaks binary not installed (brew install gitleaks); secret-scan hook untested",
)


def fake_aws_key() -> str:
    """Build a random AWS-style access key at runtime so no secret lives in git."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    return "AKIA" + "".join(secrets.choice(alphabet) for _ in range(16))


def run_gitleaks_hook(repo: Path, content: str) -> subprocess.CompletedProcess[str]:
    """Stage one file in a scratch repo and run the project's gitleaks hook on it."""
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    shutil.copy(ROOT / ".pre-commit-config.yaml", repo / ".pre-commit-config.yaml")
    (repo / "settings.py").write_text(content)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return subprocess.run(
        [sys.executable, "-m", "pre_commit", "run", "gitleaks-system"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def test_hook_blocks_staged_aws_key(tmp_path: Path) -> None:
    """A staged file containing an AWS access key fails the pre-commit hook."""
    result = run_gitleaks_hook(tmp_path, f'AWS_ACCESS_KEY_ID = "{fake_aws_key()}"\n')
    assert result.returncode != 0
    assert "leaks found" in result.stdout.lower()


def test_hook_passes_clean_file(tmp_path: Path) -> None:
    """A staged file without secrets passes the pre-commit hook."""
    result = run_gitleaks_hook(tmp_path, 'REGION = "ap-southeast-1"\n')
    assert result.returncode == 0, result.stdout
