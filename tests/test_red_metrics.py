"""`red_metrics` without Flink: which spans count in which minute, and what the minute says."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from generator.profile import percentile as of_generator
from scripts.build import image_of
from scripts.topics import example
from streaming.flink.red_metrics.red import (
    FIRST,
    LATE,
    MINUTE,
    Minutes,
    Red,
    Span,
    percentile,
    read,
    red,
)

ROOT = Path(__file__).resolve().parents[1]
NOON = 1_798_200_000_000  # a full minute, in ms
CLOSED = NOON + MINUTE + LATE


def message(*spans: dict[str, Any], service: str = "payment") -> str:
    """Spans of one service, as the collector writes them."""
    _, found = example("otel.spans")
    part = found["resourceSpans"][0]
    for each in part["resource"]["attributes"]:
        if each["key"] == "service.name":
            each["value"] = {"stringValue": service}
    part["scopeSpans"] = [{"scope": {}, "spans": list(spans)}]
    return json.dumps({"resourceSpans": [part]})


def span(number: int = 1, start: int = NOON, ms: int = 5, **fields: Any) -> dict[str, Any]:
    """A request that a service answered."""
    return {
        "traceId": f"{number:032x}",
        "spanId": f"{number:016x}",
        "name": "charge",
        "kind": 2,
        "startTimeUnixNano": str(start * 1_000_000),
        "endTimeUnixNano": str((start + ms) * 1_000_000),
        "status": {},
        **fields,
    }


def test_only_answered_requests_count() -> None:
    """In the minute in which they began, also when the answer took longer."""
    failed = span(2, NOON + 59_999, ms=3000, status={"code": 2})
    text = message(span(1), failed, span(3, kind=3), span(4, kind=1))
    spans, reason = read(text, NOON + 63_000)
    assert reason is None
    assert [(s.service, s.minute, s.ms, s.failed) for s in spans] == [
        ("payment", NOON, 5.0, False),
        ("payment", NOON, 3000.0, True),
    ]
    assert read(message(span(), service="opspilot-smoke"), NOON) == ([], None)
    listens = span(ms=600_000, name="flagd.evaluation.v2.Service/EventStream", status={"code": 2})
    assert read(message(listens), NOON + 600_000) == ([], None)


@pytest.mark.parametrize(
    ("came", "counts", "reason"),
    [
        (NOON + 5000, 1, None),
        (CLOSED, 1, None),
        (CLOSED + 1, 0, "late: 1 spans, of payment 120 s after the end of the minute"),
        (NOON - LATE, 1, None),
        (NOON - LATE - 1, 0, "early: 1 spans, of payment, whose clock is ahead"),
    ],
)
def test_a_span_counts_until_its_minute_is_closed(
    came: int, counts: int, reason: str | None
) -> None:
    """Whether a span is late depends on Kafka's time alone."""
    spans, found = read(message(span()), came)
    assert (len(spans), found) == (counts, reason)


def test_one_late_span_does_not_take_the_others_with_it() -> None:
    """The message goes to the dead letters, and the spans in time still count."""
    spans, reason = read(message(span(1), span(2, NOON + 600_000)), NOON + 600_000)
    assert [s.minute for s in spans] == [NOON + 600_000]
    assert reason and reason.startswith("late: 1 spans")


@pytest.mark.parametrize("text", ["{", "[]", '{"resourceSpans": 1}', message({"kind": 2})])
def test_a_broken_message_has_a_reason(text: str) -> None:
    """And no span of it counts."""
    spans, reason = read(text, NOON)
    assert spans == [] and reason


@given(
    values=st.lists(st.floats(0, 1e6), min_size=1, max_size=60),
    share=st.sampled_from([0.5, 0.95, 0.99]),
)
def test_percentiles_are_those_of_the_other_tools(values: list[float], share: float) -> None:
    """The batch job and this one must not differ by their formula."""
    assert percentile(sorted(values), share) == pytest.approx(of_generator(sorted(values), share))


@given(st.lists(st.tuples(st.floats(0, 1e6), st.booleans()), min_size=1, max_size=60))
def test_the_order_of_spans_makes_no_difference(spans: list[tuple[float, bool]]) -> None:
    """After a crash they can come in another one."""
    found = red(spans)
    assert found == red(spans[::-1])
    assert found.requests == len(spans) and 0 <= found.errors <= found.requests
    assert found.p50_ms <= found.p95_ms <= found.p99_ms


def test_a_minute_is_told_before_it_is_closed() -> None:
    """Otherwise a late span could never correct it."""
    assert 0 < FIRST < LATE and len(Span._fields) == 5


def manifests(name: str) -> list[dict[str, Any]]:
    """The objects of a file in infra/k8s/flink."""
    return list(yaml.safe_load_all((ROOT / "infra/k8s/flink" / name).read_text()))


def test_the_operator_takes_the_jar_from_the_same_image() -> None:
    """Python and Java of PyFlink must have one version."""
    values = yaml.safe_load((ROOT / "infra/values/flink-operator.yaml").read_text())
    [copy] = values["operatorPod"]["initContainers"]
    assert copy["image"] == image_of("flink")


def test_flink_cannot_start_pods_or_read_secrets() -> None:
    """In the namespace of the lakehouse it could take the key of the truth with either."""
    [role] = [doc for doc in manifests("cluster.yaml") if doc["kind"] == "Role"]
    assert [rule["resources"] for rule in role["rules"]] == [["configmaps"]]
    [cluster] = [doc for doc in manifests("cluster.yaml") if doc["kind"] == "FlinkDeployment"]
    assert cluster["spec"]["mode"] == "standalone"
    [main] = cluster["spec"]["podTemplate"]["spec"]["containers"]
    assert main["envFrom"] == [{"secretRef": {"name": "s3-flink"}}]


def test_every_job_has_a_file_and_keeps_its_state() -> None:
    """A job without a savepoint would count the open minutes again, from the middle."""
    for job in manifests("jobs.yaml"):
        spec = job["spec"]["job"]
        script = Path(spec["args"][-1]).relative_to("/app")
        assert (ROOT / script).exists() and spec["upgradeMode"] == "savepoint"


class State(dict[Any, Any]):
    """A `MapState` in memory."""

    contains = dict.__contains__
    put = dict.__setitem__
    remove = dict.__delitem__


def told(minutes: Minutes, *moments: int) -> list[tuple[int, int, int]]:
    """Minute, revision and requests of all that is told at these times."""
    return [(m, r, found.requests) for at in moments for m, r, found in minutes.due(at)]


def test_a_minute_is_told_soon_and_again_only_if_more_came() -> None:
    """Copies are not more. Afterwards nothing is left."""
    spans, state = State(), State()
    minutes = Minutes(spans, state)
    end = NOON + MINUTE
    minutes.add(NOON, "a", 5, False)
    assert told(minutes, end + FIRST - 1, end + FIRST, end + FIRST + 1) == [(NOON, 0, 1)]
    minutes.add(NOON, "a", 5, False)
    minutes.add(end, "c", 5, False)
    assert told(minutes, end + LATE) == [(end, 0, 1)]
    minutes.add(end, "d", 5, True)
    assert list(minutes.due(end + MINUTE + LATE)) == [(end, 1, Red(2, 1, 5, 5, 5))]
    assert not spans and not state


@given(
    st.lists(st.tuples(st.integers(0, 4), st.integers(0, 60)), min_size=1, max_size=40),
    st.sets(st.integers(0, 9)),
)
def test_any_later_timer_tells_what_a_lost_one_should_have(
    spans: list[tuple[int, int]], lost: set[int]
) -> None:
    """Whichever timers are lost, the last row of each minute has all its spans."""
    state = State()
    minutes = Minutes(State(), state)
    timers = {NOON + n * MINUTE + MINUTE + wait: n for n in range(5) for wait in (FIRST, LATE)}
    kept = [at for number, at in enumerate(sorted(timers)) if number not in lost]
    for n, name in spans:
        minutes.add(NOON + n * MINUTE, str(name), 1, False)
    rows = {m: count for m, _, count in told(minutes, *kept, CLOSED + 9 * MINUTE)}
    wanted = {NOON + n * MINUTE: len({b for a, b in spans if a == n}) for n, _ in spans}
    assert rows == wanted and not state
