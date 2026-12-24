"""agents/chart as Helm renders it: tools, prompts and what the agents must not reach."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from evals.reports import report_in
from services.action_mcp.allowlist import DEPLOYMENTS
from target.injector import SCENARIOS, load_scenario

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts/rca_report.schema.json").read_text())
FLAGS = {s.flag["name"] for p in SCENARIOS.glob("S*.yaml") if (s := load_scenario(p.stem)).flag}
# PROJECT 6.1. rank_root_cause comes in phase 4.
TOOLS = {
    "triage-agent": {
        "opsdata": {"get_service_health"},
        "kagent-tool-server": {"k8s_get_resources", "k8s_get_events"},
    },
    "rca-agent": {
        "opsdata": {
            "get_topology",
            "get_recent_changes",
            "search_logs",
            "get_trace_exemplars",
        },
        "rag": {"similar_incidents"},
    },
}


@pytest.fixture(scope="module")
def objects() -> list[dict[str, Any]]:
    """Everything the chart creates."""
    command = ["helm", "template", "agents", str(ROOT / "agents/chart"), "--namespace", "kagent"]
    text = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return [doc for doc in yaml.safe_load_all(text) if doc]


@pytest.fixture(scope="module")
def agents(objects: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The agents by name."""
    return {o["metadata"]["name"]: o["spec"] for o in objects if o["kind"] == "Agent"}


def test_each_agent_has_exactly_its_tools(agents: dict[str, dict[str, Any]]) -> None:
    """A tool that is not listed here, or one without a list of names, is a change to review."""
    found: dict[str, dict[str, set[str]]] = {}
    for name, spec in agents.items():
        for tool in spec["declarative"]["tools"]:
            assert tool["type"] == "McpServer"
            server = tool["mcpServer"]
            found.setdefault(name, {})[server["name"]] = set(server["toolNames"])
    assert found == TOOLS


def test_agents_get_nothing_but_their_tools(objects: list[dict[str, Any]]) -> None:
    """No volume, variable, account or role: truth and Chaos Mesh are out of reach (CLAUDE.md 6)."""
    assert {o["kind"] for o in objects} == {"Agent", "ModelConfig"}
    for spec in (o["spec"] for o in objects if o["kind"] == "Agent"):
        assert set(spec) == {"type", "description", "declarative"}
        assert set(spec["declarative"]) == {"modelConfig", "systemMessage", "tools", "deployment"}
        assert set(spec["declarative"]["deployment"]) == {"resources"}


def test_no_tool_takes_free_queries(agents: dict[str, dict[str, Any]]) -> None:
    """Prometheus knows the pods of Chaos Mesh, so PromQL would tell that a fault is injected."""
    assert "prom" not in json.dumps([a["declarative"]["tools"] for a in agents.values()]).lower()


def test_agents_use_the_model_of_the_gateway(
    objects: list[dict[str, Any]], agents: dict[str, dict[str, Any]]
) -> None:
    """With a limit, because a small model sometimes thinks in circles."""
    [config] = [o for o in objects if o["kind"] == "ModelConfig"]
    assert {a["declarative"]["modelConfig"] for a in agents.values()} == {
        config["metadata"]["name"]
    }
    settings = config["spec"]["openAI"]
    assert settings["baseUrl"] == "http://gateway.agentgateway:8080/v1"
    assert 0 < settings["maxTokens"] <= 16384


def test_every_agent_has_requests_and_limits(agents: dict[str, dict[str, Any]]) -> None:
    """kagent's default is 384 Mi per agent."""
    for name, spec in agents.items():
        resources = spec["declarative"]["deployment"]["resources"]
        assert {"cpu", "memory"} <= set(resources["requests"]), name
        assert "memory" in resources["limits"], name


def test_the_prompts_are_the_files_in_git(agents: dict[str, dict[str, Any]]) -> None:
    """Whole, and the chart fails on a missing one instead of giving an empty prompt."""
    for name, spec in agents.items():
        prompt = ROOT / "agents/prompts" / f"{name.removesuffix('-agent')}.md"
        assert spec["declarative"]["systemMessage"] == prompt.read_text()


def test_the_example_in_the_rca_prompt_is_a_valid_report() -> None:
    """The model copies its form, and it knows every fault type of the contract."""
    text = (ROOT / "agents/prompts/rca.md").read_text()
    blocks = re.findall(r"```json\n.*?\n```", text, re.DOTALL)
    assert len(blocks) == 1
    Draft202012Validator(SCHEMA).validate(report_in(blocks[0]))
    for kind in SCHEMA["$defs"]["fault_type"]["enum"]:
        assert f"`{kind}`" in text, kind
    for kind in SCHEMA["properties"]["evidence"]["items"]["properties"]["type"]["enum"]:
        assert f"`{kind}`" in text, kind


def test_the_rca_prompt_gives_each_tool_a_type_of_evidence() -> None:
    """Without it, the model invents types such as `topology`, and the report is invalid."""
    text = (ROOT / "agents/prompts/rca.md").read_text()
    pairs = dict(re.findall(r"^\| `(\w+)` \| `(\w+)` \|$", text, re.MULTILINE))
    assert set(pairs) == set().union(*TOOLS["rca-agent"].values())
    kinds = SCHEMA["properties"]["evidence"]["items"]["properties"]["type"]["enum"]
    assert set(pairs.values()) <= set(kinds)


@pytest.mark.parametrize("name", ["triage", "rca"])
def test_prompts_do_not_give_answers_away(name: str) -> None:
    """The evals measure whether an agent finds the cause, not whether it can read it."""
    text = (ROOT / f"agents/prompts/{name}.md").read_text()
    words = (*DEPLOYMENTS, *FLAGS, r"S\d\d", "chaos", "inject(ed)?", "scenario", "truth", "flagd")
    assert not re.findall(rf"\b({'|'.join(words)})\b", text, re.IGNORECASE)
