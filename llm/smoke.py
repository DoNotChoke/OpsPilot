"""`make llm-smoke`: one chat answer, and tool calls whose arguments must be valid."""

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Mapping, Sequence
from itertools import cycle, islice, product
from typing import Any

import httpx2
from jsonschema import Draft202012Validator

from llm.client import Settings, configured, connect

PARAMETERS = {
    "type": "object",
    "additionalProperties": False,
    "required": ["service", "window"],
    "properties": {
        "service": {"type": "string", "description": "Name of the service"},
        "window": {"type": "string", "pattern": r"^\d+[smh]$", "description": "e.g. 15m"},
    },
}
TOOL = {
    "type": "function",
    "function": {
        "name": "get_service_health",
        "description": "Traffic, errors and latency of a service of the shop.",
        "parameters": PARAMETERS,
    },
}
CASES = list(product(["payment", "checkout", "cart", "product-catalog"], ["15m", "5m", "1h"]))


def problem(message: Mapping[str, Any], expected: Mapping[str, str]) -> str | None:
    """What is wrong with the answer to a request that needs one tool call; None if nothing."""
    calls = message.get("tool_calls") or []
    content = str(message.get("content") or "")
    if not calls:
        if "<tool_call>" in content:
            return "the call came as text; check --tool-call-parser"
        return f"no tool call, but: {content[:100]!r}"
    if len(calls) != 1:
        return f"{len(calls)} tool calls instead of one"
    function = calls[0].get("function") or {}
    if function.get("name") != "get_service_health":
        return f"called {function.get('name')!r}"
    try:
        arguments = json.loads(str(function.get("arguments")))
    except ValueError:
        return f"the arguments are not JSON: {function.get('arguments')!r}"
    for error in Draft202012Validator(PARAMETERS).iter_errors(arguments):
        return f"the arguments break the schema: {error.message}"
    return None if arguments == expected else f"wrong arguments: {arguments}"


async def answer(client: httpx2.AsyncClient, model: str, text: str, **more: Any) -> dict[str, Any]:
    """The assistant message for one question."""
    body = {"model": model, "messages": [{"role": "user", "content": text}], "max_tokens": 2048}
    response = await client.post("chat/completions", json=body | more)
    if response.status_code != 200:
        raise ValueError(f"status {response.status_code}: {response.text[:200]}")
    message = response.json()["choices"][0]["message"]
    if not isinstance(message, dict):
        raise ValueError("the answer has no message")
    return message


async def tool_call(client: httpx2.AsyncClient, model: str, service: str, window: str) -> str:
    """Ask for one tool call. The model is free not to call, as it is for the agents."""
    question = f"How healthy is the shop? Look at service={service} with window={window}."
    message = await answer(client, model, question, tools=[TOOL], tool_choice="auto")
    return problem(message, {"service": service, "window": window}) or ""


async def smoke(settings: Settings, calls: int) -> bool:
    """Run all checks and print them; whether they passed."""
    print(f"{settings.model} at {settings.base_url}")
    try:
        async with connect(settings) as client:
            start = time.perf_counter()
            message = await answer(client, settings.model, "Say hello in one short sentence.")
            text = str(message.get("content") or "").strip()
            print(f"chat        {'ok' if text else 'EMPTY'}  {time.perf_counter() - start:.1f} s")
            valid = 0
            for service, window in islice(cycle(CASES), calls):
                wrong = await tool_call(client, settings.model, service, window)
                valid += not wrong
                if wrong:
                    print(f"tool call   WRONG  {wrong}")
            print(f"tool calls  {valid}/{calls} valid")
            return bool(text) and valid == calls
    except (httpx2.HTTPError, httpx2.InvalidURL, ValueError, KeyError, IndexError) as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return False


def main(argv: Sequence[str] | None = None) -> int:
    """0: passed or skipped, 1: failed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=1, help="number of tool calls")
    args = parser.parse_args(argv)
    settings = configured()
    if settings is None:
        return 0
    return 0 if asyncio.run(smoke(settings, args.calls)) else 1


if __name__ == "__main__":
    sys.exit(main())
