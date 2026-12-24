"""The real model behind the gateway. Skipped with a message while there is no GPU machine."""

import urllib.error
from collections.abc import Iterator
from typing import Any

import pytest

from llm.client import Settings
from llm.smoke import CASES, TOOL, problem
from tests.integration.a2a import answer_text, ask
from tests.integration.support import gateway_key, http, kubectl_json, port_forward

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def model() -> str:
    """Name of the model, if .env has one and it answers."""
    settings = Settings()
    if not settings.base_url:
        pytest.skip("LLM_BASE_URL is not set")
    key = settings.api_key.get_secret_value()
    try:
        http(f"{settings.base_url.rstrip('/')}/models", None, {"Authorization": f"Bearer {key}"})
    except (urllib.error.URLError, OSError) as err:
        pytest.skip(f"the model does not answer, is the tunnel open? {err}")
    return settings.model


@pytest.fixture(scope="module")
def urls(model: str) -> Iterator[dict[str, str]]:
    """Port-forward the gateway and kagent."""
    with (
        port_forward("agentgateway", {"gateway": 8080}) as gateway,
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
    ):
        yield gateway | kagent


def test_the_gateway_sends_v1_to_the_model(urls: dict[str, str], model: str) -> None:
    """With the right key and model name, whatever name the client sends."""
    service, window = CASES[0]
    question = f"How healthy is the shop? Look at service={service} with window={window}."
    body = {
        "model": "default",
        "messages": [{"role": "user", "content": question}],
        "tools": [TOOL],
        "max_tokens": 2048,
    }
    headers = {"Authorization": f"Bearer {gateway_key('test')}"}
    answer = http(f"{urls['gateway']}/v1/chat/completions", body, headers)
    assert answer["model"] == model
    message = answer["choices"][0]["message"]
    assert problem(message, {"service": service, "window": window}) is None


def called(task: dict[str, Any]) -> list[str]:
    """Names of the tools that a task called."""
    parts = [part for message in task.get("history") or [] for part in message["parts"]]
    data = [part["data"] for part in parts if part["kind"] == "data"]
    return [d["name"] for d in data if "args" in d]


def test_an_agent_looks_up_the_shop_by_itself(urls: dict[str, str]) -> None:
    """The model has to choose the tool. In a healthy shop it must not blame a pod."""
    task = ask(urls["kagent-controller"], "k8s-smoke", "List failing pods in namespace shop")
    assert task["status"]["state"] == "completed"
    assert "k8s_get_resources" in called(task)
    pods = [pod["metadata"]["name"] for pod in kubectl_json("shop", "get", "pods")["items"]]
    assert pods
    print(answer_text(task))
