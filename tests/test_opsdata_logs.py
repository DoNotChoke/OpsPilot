"""search_logs without a cluster: escaping, templates and grouping."""

import json
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from services.common.templates import template_id
from services.opsdata_mcp.backends.loki import Line, group, logql

LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"')


@given(st.text(min_size=1))
def test_a_query_stays_inside_its_string(query: str) -> None:
    """Whatever the model writes, the query ends where we end it, and means the same text."""
    result = logql("payment", query, serious=True)
    head, tail = '{service_name="payment"} |~ ', " | keep detected_level"
    assert result.startswith(head)
    literal = LITERAL.match(result, len(head))
    assert literal
    assert result[literal.end() :].startswith(" | detected_level=~")
    assert result.endswith(tail)
    text = query.encode("utf-8", "replace").decode()
    pattern = json.loads(literal[0], strict=False)
    assert re.fullmatch(pattern, text)
    result.encode()  # a lone surrogate cannot be sent


def test_without_a_query_there_is_no_line_filter() -> None:
    """All lines of the service."""
    assert "|~" not in logql("payment", None, serious=False)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Order placed: 69a8f99a-fec3, total 10.5 USD", "Order placed: b19f1fcb-feee, total 7 USD"),
        ("ids:[0PUK6V6EV0, 6E92ZMYYFZ]", "ids:[LS4PSXUNUM2]"),
    ],
)
def test_lines_that_differ_in_ids_share_a_template(one: str, other: str) -> None:
    """Words with a digit are variables."""
    assert template_id(one) == template_id(other)
    assert template_id("Order placed") != template_id("Order failed")


def test_errors_come_first_and_repeats_are_counted() -> None:
    """Fifty equal lines would hide the one that matters."""
    lines = [Line(9 * 10**9 + n, "info", f"served {n} ads") for n in range(40)]
    lines += [Line(5 * 10**9, "error", "charge failed\n  at x"), Line(4 * 10**9, "warn", "slow")]
    error, warn, info = group(lines, 50)
    assert (error.level, error.message, error.count) == ("error", "charge failed at x", 1)
    assert error.ts == "1970-01-01T00:00:05.000Z"
    assert (warn.level, info.count, info.message) == ("warn", 40, "served 39 ads")
    assert len(group(lines, 2)) == 2
    assert len(group([Line(1, "info", "x" * 999)], 1)[0].message) == 300
