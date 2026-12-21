from scripts.preflight import GIB, memory_problem, missing_tools


def test_missing_tools_lists_only_absent_binaries() -> None:
    """Only tools the lookup cannot find are reported, in input order."""
    present = {"docker", "kubectl"}

    def which(name: str) -> str | None:
        """Pretend only `present` tools are installed."""
        return f"/usr/bin/{name}" if name in present else None

    assert missing_tools(["docker", "kind", "kubectl", "helm"], which) == ["kind", "helm"]


def test_memory_problem_none_when_vm_has_enough_ram() -> None:
    """A VM at or above the minimum passes."""
    assert memory_problem(16 * GIB, min_gib=14) is None
    assert memory_problem(14 * GIB, min_gib=14) is None


def test_memory_problem_explains_shortfall() -> None:
    """A small VM fails with a message naming actual and required GiB."""
    problem = memory_problem(8 * GIB, min_gib=14)
    assert problem is not None
    assert "8.0" in problem
    assert "14" in problem
