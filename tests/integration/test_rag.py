"""rag-mcp on the real cluster: the running server, and its index code on the real pgvector."""

import asyncio
import base64
import json
import statistics
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import psycopg
import pytest
import yaml
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from services.rag_mcp.assets import download
from services.rag_mcp.documents import incident, runbooks
from services.rag_mcp.embedding import LocalModel
from services.rag_mcp.index import Index
from services.rag_mcp.ingest import ingest
from tests.integration.support import gateway_key, kubectl_json, port_forward

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = yaml.safe_load((ROOT / "evals/rag_questions.yaml").read_text())
CONTRACTS = {"search_runbook": "runbook_search", "similar_incidents": "similar_incidents"}
SCHEMA = "rag_test"
INCIDENTS = [
    incident(
        "i-image",
        "New pods are in ImagePullBackOff after a release",
        "The image tag does not exist",
        "rollback",
    ),
    incident(
        "i-flag",
        "Every charge fails with an error",
        "A feature flag was switched on",
        "toggle_flag",
    ),
    incident(
        "i-network",
        "Calls between two services take 2 seconds",
        "The network between them is slow",
        "escalate",
    ),
]


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    """The MCP endpoint of the running server."""
    with port_forward("opspilot", {"rag-mcp": 8000}) as urls:
        yield f"{urls['rag-mcp']}/mcp"


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """The server's database, as the server's own role."""
    secret = kubectl_json("opspilot", "get", "secret", "rag-mcp-database")["data"]["url"]
    with port_forward("postgres", {"postgres": 5432}) as urls:
        address = urls["postgres"].removeprefix("http://")
        yield base64.b64decode(secret).decode().replace("postgres.postgres:5432", address)


@pytest.fixture
def empty(database: str) -> Iterator[str]:
    """An empty schema in that database, so that the server's rows are not touched."""
    with psycopg.connect(database, autocommit=True) as db:
        db.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        db.execute(f"CREATE SCHEMA {SCHEMA}")
        yield f"{database}&options=-c%20search_path%3D{SCHEMA},public"
        db.execute(f"DROP SCHEMA {SCHEMA} CASCADE")


@pytest.fixture(scope="module")
def model() -> LocalModel:
    """The same model as in the image; downloaded once."""
    directory = ROOT / "data/rag-assets/model"
    if not (directory / "model_optimized.onnx").exists():
        download(directory)
    return LocalModel(directory)


async def use(url: str, tool: str, calls: list[dict[str, Any]], key: str = "") -> list[Any]:
    """The answers of a tool, checked against its contract."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    schema = json.loads((ROOT / f"contracts/{CONTRACTS[tool]}.schema.json").read_text())
    answers = []
    async with (
        httpx2.AsyncClient(headers=headers, timeout=30) as web,
        Client(streamable_http_client(url, http_client=web)) as client,
    ):
        for arguments in calls:
            result = await client.call_tool(tool, arguments)
            assert not result.is_error, result.content
            Draft202012Validator(schema).validate(result.structured_content)
            answers.append(result.structured_content)
    return answers


def count(database: str) -> tuple[int, int]:
    """Documents and pieces in the index."""
    with psycopg.connect(database) as db:
        row = db.execute(
            "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM pieces)"
        ).fetchone()
    assert row
    return row[0], row[1]


async def test_a_bad_image_tag_finds_the_bad_deploy_runbook(server: str) -> None:
    """The example of the plan."""
    [answer] = await use(server, "search_runbook", [{"query": "bad image tag"}])
    first = answer["runbooks"][0]
    assert first["doc_id"] == "bad-deploy"
    assert first["text"] == (ROOT / "docs/runbooks/bad-deploy.md").read_text().strip()


async def test_recall_at_3_is_at_least_80_percent(server: str) -> None:
    """ROADMAP P1-06, on the running server. Prints what docs/evidence/P1-06 shows."""
    questions = [{"query": question["question"], "k": 3} for question in QUESTIONS]
    start = time.perf_counter()
    answers = await use(server, "search_runbook", questions)
    mean = (time.perf_counter() - start) / len(questions)
    ranks = []
    for question, answer in zip(QUESTIONS, answers, strict=True):
        found = [runbook["doc_id"] for runbook in answer["runbooks"]]
        rank = found.index(question["expect"]) + 1 if question["expect"] in found else None
        ranks.append(rank)
        print(f"{rank or 'miss':>4}  {question['question']} -> {', '.join(found)}")
    recall = statistics.mean(rank is not None for rank in ranks)
    print(f"recall@3 {recall:.2f}, recall@1 {ranks.count(1) / 20:.2f}, {mean * 1000:.0f} ms each")
    assert recall >= 0.8


async def test_an_agent_reaches_both_tools_through_the_gateway() -> None:
    """With kagent's key; there are no incidents yet, or only valid ones."""
    with port_forward("agentgateway", {"gateway": 8080}) as urls:
        url, key = f"{urls['gateway']}/mcp/rag", gateway_key("kagent")
        [answer] = await use(url, "search_runbook", [{"query": "OOMKilled"}], key)
        assert answer["runbooks"][0]["doc_id"] == "out-of-memory"
        await use(url, "similar_incidents", [{"description": "pods are OOMKilled"}], key)


async def test_ingestion_can_be_repeated(empty: str, model: LocalModel) -> None:
    """No duplicates, not even by three servers at once; only changes are embedded again."""
    documents = runbooks(ROOT / "docs/runbooks")
    index = Index(empty, model)
    servers = [Index(empty, model) for _ in range(3)]
    await asyncio.gather(*(ingest(server, documents, retry=0.1) for server in servers))
    before = count(empty)
    assert before == (len(documents), sum(len(document.pieces) for document in documents))
    assert await index.put(documents) == 0
    assert count(empty) == before

    changed = replace(documents[0], text="new", pieces=("only one piece now",))
    assert await index.put([changed, *documents[1:]]) == 1
    assert count(empty) == (before[0], before[1] - len(documents[0].pieces) + 1)

    await index.put(INCIDENTS)
    await index.keep_only("runbook", [documents[1].id])
    assert count(empty)[0] == 1 + len(INCIDENTS)


async def test_an_empty_store_has_no_similar_incidents(empty: str, model: LocalModel) -> None:
    """An empty list, not an error; runbooks do not count as incidents."""
    index = Index(empty, model)
    assert await index.search("incident", "anything", 3) == []
    await index.put(runbooks(ROOT / "docs/runbooks"))
    assert await index.search("incident", "anything", 3) == []


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("pods cannot pull their image since the last deploy", "i-image"),
        ("payments return 500 and a flag has changed", "i-flag"),
        ("high latency on the way from one service to another", "i-network"),
    ],
)
async def test_the_similar_incident_comes_first(
    empty: str, model: LocalModel, description: str, expected: str
) -> None:
    """In other words than those it was recorded with."""
    index = Index(empty, model)
    await index.put(INCIDENTS)
    first = (await index.search("incident", description, 3))[0]
    assert first.id == expected
    assert set(first.fields) == {"summary", "root_cause", "action"}


@pytest.mark.parametrize(
    "question", ["the", "' | & <-> !:*", "a\\b 'c' http://x/y?a=1&b=2", "back-off", "%s ế 🚨"]
)
async def test_any_text_can_be_searched(empty: str, model: LocalModel, question: str) -> None:
    """Nothing in a question is taken for search syntax."""
    index = Index(empty, model)
    await index.put(INCIDENTS)
    assert len(await index.search("incident", question, 3)) == len(INCIDENTS)
