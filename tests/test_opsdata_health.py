"""get_service_health without a cluster: scoring, missing data, input checks and the contract."""

import json
import math
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from mcp import Client

from services.opsdata_mcp.backends.base import ServiceHealth, UnknownServiceError
from services.opsdata_mcp.backends.prometheus import (
    expressions,
    number,
    summarize,
    usual_value,
)
from services.opsdata_mcp.tools import build_server

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "contracts/service_health.schema.json").read_text()
)
CALM: dict[str, float | None] = {
    "rate": 0.25,
    "errors": 0.0,
    "p50_ms": 4.0,
    "p99_ms": 20.0,
    "server_p99_ms": 2.0,
    "restarts": 0.0,
    "unready_pods": 0.0,
    "cpu_saturation": None,
    "memory_saturation": 0.4,
}
values = st.none() | st.floats(min_value=0, max_value=1e6)


def health(**now: float | None) -> ServiceHealth:
    """Health when some signals differ from a calm hour before."""
    return summarize("payment", "15m", CALM | now, CALM)


def test_a_calm_service_is_not_anomalous() -> None:
    """Nothing changed, so there is nothing to report."""
    assert (health().anomaly_score, health().anomaly_signal) == (0, None)


@pytest.mark.parametrize(
    ("now", "signal"),
    [
        ({"p50_ms": 803.0, "p99_ms": 990.0}, "p99_ms"),  # S01
        ({"restarts": 3.0, "errors": 0.01}, "restarts"),  # S02, S03
        ({"cpu_saturation": 1.0, "memory_saturation": 1.0}, "memory_saturation"),
        ({"unready_pods": 1.0}, "unready_pods"),  # S05
        ({"errors": 0.12}, "error_ratio"),  # S06
        ({"rate": 0.0, "p50_ms": None, "p99_ms": None}, "rate"),  # S09
    ],
)
def test_each_kind_of_fault_is_named(now: dict[str, float | None], signal: str) -> None:
    """The scenarios of PROJECT 8.1, seen through the metrics."""
    result = health(**now)
    assert result.anomaly_signal == signal
    assert result.anomaly_score >= 0.5


@pytest.mark.parametrize(
    "now", [{"p99_ms": 45.0}, {"rate": 0.2}, {"memory_saturation": 0.5}, {"errors": 0.002}]
)
def test_normal_noise_scores_low(now: dict[str, float | None]) -> None:
    """Small services vary a lot in relative terms."""
    assert health(**now).anomaly_score < 0.3


def test_a_fault_is_visible_without_any_history() -> None:
    """On a fresh cluster there is no hour before."""
    empty = dict.fromkeys(CALM)
    assert summarize("payment", "15m", CALM | {"errors": 0.12}, empty).anomaly_score > 0.5
    assert summarize("payment", "15m", CALM, empty).anomaly_score == 0


def test_no_traffic_is_not_zero_errors() -> None:
    """A ratio of nothing is unknown."""
    result = summarize("payment", "15m", dict.fromkeys(CALM), CALM)
    assert (result.rate, result.error_ratio, result.p99_ms) == (0, None, None)


@given(
    now=st.fixed_dictionaries(dict.fromkeys(CALM, values)),
    before=st.fixed_dictionaries(dict.fromkeys(CALM, values)),
)
def test_every_result_matches_the_contract(
    now: dict[str, float | None], before: dict[str, float | None]
) -> None:
    """Whatever Prometheus returns."""
    result = summarize("payment", "15m", now, before).model_dump(mode="json")
    Draft202012Validator(SCHEMA).validate(result)
    assert set(result) == set(SCHEMA["properties"])


def test_missing_and_undefined_numbers_become_none() -> None:
    """Prometheus answers NaN for 0/0 and an empty list for unknown series."""
    assert number([]) is None
    assert number([{"metric": {}, "value": [0, "NaN"]}]) is None
    assert number([{"metric": {}, "value": [0, "+Inf"]}]) is None
    assert number([{"metric": {}, "value": [0, "1.5"]}]) == 1.5
    assert not math.isnan(health(p99_ms=None).anomaly_score)


class FakeHealth:
    """A backend that knows one service."""

    async def get_service_health(self, service: str, window: str) -> ServiceHealth:
        """A calm answer, or the error for a wrong name."""
        if service != "payment":
            raise UnknownServiceError(service, ["payment"])
        return summarize(service, window, CALM, CALM)


async def call(arguments: dict[str, Any]) -> Any:
    """Call the tool through a real MCP client, in process."""
    async with Client(build_server(FakeHealth())) as client:
        return await client.call_tool("get_service_health", arguments)


async def test_the_tool_answers_with_the_contract() -> None:
    """Default window of PROJECT 6.2."""
    result = await call({"service": "payment"})
    assert not result.is_error
    Draft202012Validator(SCHEMA).validate(result.structured_content)
    assert result.structured_content["window"] == "15m"


async def test_a_wrong_name_tells_the_model_what_exists() -> None:
    """So it can correct itself."""
    result = await call({"service": "payments"})
    assert result.is_error
    assert "payments" in result.content[0].text and "known: payment" in result.content[0].text


@pytest.mark.parametrize(
    "arguments",
    [
        {"service": 'x"} or vector(1) #'},
        {"service": ""},
        {"service": "payment", "window": "15m] offset 1d"},
        {"service": "payment", "window": "7h"},
        {"service": "payment", "window": "0m"},
        {"service": "payment", "window": "400m"},
    ],
)
async def test_input_cannot_change_the_query(arguments: dict[str, str]) -> None:
    """Names and windows end up inside PromQL."""
    assert (await call(arguments)).is_error


def test_the_usual_value_is_a_median_before_the_window() -> None:
    """A maximum or a rate over the whole hour would remember every short fault."""
    assert usual_value("up", "3m") == "quantile_over_time(0.5, (up)[1h:5m] offset 3m)"


def test_no_errors_count_as_zero_errors() -> None:
    """Otherwise the median sees only the minutes that had errors."""
    assert expressions("payment", "3m", "shop")["errors"].endswith("or vector(0)")


async def test_the_tool_describes_itself() -> None:
    """The model chooses tools by description alone."""
    async with Client(build_server(FakeHealth())) as client:
        [tool] = (await client.list_tools()).tools
    assert tool.annotations and tool.annotations.read_only_hint
    assert "caller" in (tool.description or "")
    assert "  " not in (tool.description or "")  # indentation costs tokens
