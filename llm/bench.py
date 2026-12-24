"""Time to the first token and tokens per second, with 1, 4 and 8 requests at a time."""

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx2

from llm.client import Settings, configured, connect

LEVELS = (1, 4, 8)
REQUESTS = 16  # per level, and at least four rounds
MAX_TOKENS = 256
LOG_LINES = 60  # about as much text as the result of a tool


@dataclass(frozen=True)
class Sample:
    """One answer."""

    ttft: float
    seconds: float
    tokens: int


def prompt() -> str:
    """A text to work on. It starts with a random id, or the server would reuse its cache."""
    lines = [
        f"08:{i // 60:02}:{i % 60:02} order {i * 7919} took {i * 37 % 900} ms, status {i % 5}"
        for i in range(LOG_LINES)
    ]
    return f"Report {uuid.uuid4()}\n" + "\n".join(lines) + "\nDescribe these log lines in detail."


async def ask(client: httpx2.AsyncClient, model: str) -> Sample:
    """Stream one answer. A model that thinks sends its thoughts first; they are tokens too."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt()}],
        "max_tokens": MAX_TOKENS,
        "ignore_eos": True,  # vLLM: always the full length, so that levels can be compared
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    start = time.perf_counter()
    first: float | None = None
    tokens: int | None = None
    async with client.stream("POST", "chat/completions", json=body) as response:
        if response.status_code != 200:
            text = (await response.aread()).decode(errors="replace")
            raise ValueError(f"status {response.status_code}: {text[:200]}")
        async for line in response.aiter_lines():
            data = line.removeprefix("data: ")
            if data == line or data == "[DONE]":
                continue
            chunk: dict[str, Any] = json.loads(data)
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if first is None and any(delta.get(key) for key in ("content", "reasoning")):
                    first = time.perf_counter() - start
            tokens = (chunk.get("usage") or {}).get("completion_tokens", tokens)
    if first is None or not tokens:
        raise ValueError("the stream had no text or no usage")
    return Sample(ttft=first, seconds=time.perf_counter() - start, tokens=tokens)


async def level(client: httpx2.AsyncClient, model: str, concurrency: int) -> tuple[Any, ...]:
    """One row of the table: `concurrency` clients that ask one question after the other."""
    left = iter(range(max(REQUESTS, 4 * concurrency)))
    samples: list[Sample] = []

    async def work() -> None:
        """Ask until no request is left."""
        for _ in left:
            samples.append(await ask(client, model))

    start = time.perf_counter()
    await asyncio.gather(*(work() for _ in range(concurrency)))
    wall = time.perf_counter() - start
    ttft = sorted(sample.ttft for sample in samples)
    each = [sample.tokens / sample.seconds for sample in samples]
    return (
        concurrency,
        len(samples),
        f"{statistics.median(ttft) * 1000:.0f}",
        f"{ttft[-1] * 1000:.0f}",
        f"{sum(sample.tokens for sample in samples) / wall:.0f}",
        f"{statistics.median(each):.0f}",
    )


async def bench(settings: Settings) -> str:
    """The table as Markdown."""
    head = ("Concurrency", "Requests", "TTFT p50 (ms)", "TTFT max (ms)", "Tokens/s", "Per request")
    rows: list[tuple[Any, ...]] = [head, ("---",) * len(head)]
    async with connect(settings) as client:
        await ask(client, settings.model)  # warm up
        for concurrency in LEVELS:
            rows.append(await level(client, settings.model, concurrency))
    return "\n".join(f"| {' | '.join(map(str, row))} |" for row in rows)


def main(argv: Sequence[str] | None = None) -> int:
    """0: measured or skipped, 1: failed."""
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    settings = configured()
    if settings is None:
        return 0
    try:
        table = asyncio.run(bench(settings))
    except (httpx2.HTTPError, httpx2.InvalidURL, ValueError) as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    print(f"{settings.model}, {MAX_TOKENS} tokens per answer\n\n{table}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
