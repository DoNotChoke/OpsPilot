"""Check the local machine before creating the opspilot kind cluster."""

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence

GIB = 1024**3
REQUIRED_TOOLS = ("docker", "kind", "kubectl", "helm")
MIN_VM_GIB = 14


def missing_tools(
    tools: Sequence[str], which: Callable[[str], str | None] = shutil.which
) -> list[str]:
    """Return the tools that are not on PATH, preserving order."""
    return [tool for tool in tools if which(tool) is None]


def memory_problem(mem_bytes: int, min_gib: float = MIN_VM_GIB) -> str | None:
    """Describe the shortfall if the container VM has less RAM than required."""
    if mem_bytes >= min_gib * GIB:
        return None
    return (
        f"container runtime VM has only {mem_bytes / GIB:.1f} GiB, needs ≥ {min_gib} GiB "
        "(OrbStack: orb config set memory_mib 16384 && orb stop && orb start)"
    )


def docker_memory_bytes() -> int:
    """Read total VM memory from `docker info`; raise if the daemon is down."""
    result = subprocess.run(
        ["docker", "info", "--format", "{{.MemTotal}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("docker daemon is not running (start OrbStack first)")
    return int(result.stdout.strip())


def main() -> int:
    """Run all checks, print problems, return 0 only when everything passes."""
    problems = [f"missing tool: {tool}" for tool in missing_tools(REQUIRED_TOOLS)]
    if "docker" not in missing_tools(["docker"]):
        try:
            problem = memory_problem(docker_memory_bytes())
        except RuntimeError as err:
            problem = str(err)
        if problem:
            problems.append(problem)
    for problem in problems:
        print(f"preflight: {problem}", file=sys.stderr)
    if not problems:
        print("preflight: OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
