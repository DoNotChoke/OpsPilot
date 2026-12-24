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
PROMPTS = sorted((ROOT / "agents/prompts").glob("*.md"))
PROPOSAL = json.loads((ROOT / "contracts/remediation_proposal.schema.json").read_text())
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
    "remediation-agent": {
        "rag": {"search_runbook"},
        "remediation": {"propose_remediation", "apply_remediation", "verify_slo"},
    },
    "postmortem-agent": {"postmortem": {"get_incident_timeline", "write_postmortem"}},
    "incident-commander": {},
}


def render(*options: str) -> list[dict[str, Any]]:
    """What the chart creates."""
    command = ["helm", "template", "agents", str(ROOT / "agents/chart"), *options]
    text = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return [doc for doc in yaml.safe_load_all(text) if doc]


def servers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The MCP servers of an agent, each with the names of its tools."""
    return [t["mcpServer"] for t in spec["declarative"]["tools"] if t["type"] == "McpServer"]


@pytest.fixture(scope="module")
def objects() -> list[dict[str, Any]]:
    """Everything the chart creates."""
    return render("--namespace", "kagent")


@pytest.fixture(scope="module")
def agents(objects: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The agents by name."""
    return {o["metadata"]["name"]: o["spec"] for o in objects if o["kind"] == "Agent"}


def test_each_agent_has_exactly_its_tools(agents: dict[str, dict[str, Any]]) -> None:
    """A tool that is not listed here, or one without a list of names, is a change to review."""
    found: dict[str, dict[str, set[str]]] = {name: {} for name in agents}
    for name, spec in agents.items():
        for server in servers(spec):
            assert server["toolNames"], name  # without names, kagent gives all tools
            found[name][server["name"]] = set(server["toolNames"])
    assert found == TOOLS


def test_only_the_commander_calls_other_agents(agents: dict[str, dict[str, Any]]) -> None:
    """All four, and nothing else: it cannot read or change the shop itself."""
    for name, spec in agents.items():
        called = [t["agent"]["name"] for t in spec["declarative"]["tools"] if t["type"] == "Agent"]
        expected = set(agents) - {name} if name == "incident-commander" else set()
        assert set(called) == expected, name


def test_every_call_of_an_agent_starts_a_new_session(agents: dict[str, dict[str, Any]]) -> None:
    """By default all incidents share one session, so an agent would read the earlier answers."""
    tools = agents["incident-commander"]["declarative"]["tools"]
    assert tools and all(tool["isolateSessions"] is True for tool in tools)


def test_apply_remediation_waits_for_approval(agents: dict[str, dict[str, Any]]) -> None:
    """The one tool that changes the shop; only one agent has it (CLAUDE.md 6.4)."""
    gated = {}
    for name, spec in agents.items():
        for server in servers(spec):
            if approval := server.get("requireApproval"):
                gated[name] = approval
            assert ("apply_remediation" in server["toolNames"]) == bool(approval)
    assert gated == {"remediation-agent": ["apply_remediation"]}


def test_approval_does_not_depend_on_the_values() -> None:
    """Whoever gives an agent the tool gets the approval with it, and cannot leave it out."""
    tools = 'agents.rogue={"prompt":"rca","tools":{"x":["apply_remediation"]}}'
    docs = render("--set-json", tools, "--set-json", "agents.rogue.requireApproval=[]")
    [rogue] = [d for d in docs if d["metadata"]["name"] == "rogue"]
    [server] = servers(rogue["spec"])
    assert server["requireApproval"] == ["apply_remediation"]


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
        short = name.removesuffix("-agent").removeprefix("incident-")
        prompt = ROOT / "agents/prompts" / f"{short}.md"
        assert spec["declarative"]["systemMessage"] == prompt.read_text()


def test_no_prompt_holds_a_variable() -> None:
    """kagent replaces a word in braces with a value of the session; without one, all tasks fail."""
    for prompt in PROMPTS:
        assert not re.findall(r"\{\s*[A-Za-z_][\w.:]*\??\s*\}", prompt.read_text()), prompt.name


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


def test_the_examples_in_the_remediation_prompt_are_valid_proposals() -> None:
    """One with an action and one without; the prompt knows every kind of the contract."""
    text = (ROOT / "agents/prompts/remediation.md").read_text()
    blocks = re.findall(r"```json\n.*?\n```", text, re.DOTALL)
    proposals = [report_in(block) for block in blocks]
    for proposal in proposals:
        Draft202012Validator(PROPOSAL).validate(proposal)
    assert [p["requires_approval"] for p in proposals if p] == [True, False]
    for kind in PROPOSAL["$defs"]["kind"]["enum"]:
        assert f"`{kind}`" in text, kind


@pytest.mark.parametrize("prompt", PROMPTS, ids=lambda p: p.stem)
def test_prompts_do_not_give_answers_away(prompt: Path) -> None:
    """The evals measure whether an agent finds the cause, not whether it can read it."""
    text = prompt.read_text()
    words = (*DEPLOYMENTS, *FLAGS, r"S\d\d", "chaos", "inject(ed)?", "scenario", "truth", "flagd")
    assert not re.findall(rf"\b({'|'.join(words)})\b", text, re.IGNORECASE)
