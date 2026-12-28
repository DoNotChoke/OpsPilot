"""The generator without a cluster: a small shop is measured, and days are made from it (P2-03)."""

import json
import math
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from generator.config import Config, Size, load_config
from generator.days import PROFILE, compare, file_name, make_hour, read_hour
from generator.profile import (
    CHANGING,
    TAIL,
    Profile,
    Service,
    calls,
    measure,
    percentile,
    summary,
    weighted,
)
from generator.storage import pack, unpack
from generator.telemetry import generate_hour
from scripts.topics import problems

START = datetime(2026, 12, 28, 3, 0, tzinfo=UTC)
MINUTES = 10
SIZE = Size(scale=1.0, metrics_seconds=60)


def nanos(moment: datetime, plus: int = 0) -> str:
    """A time as OTLP writes it."""
    return str(int(moment.timestamp()) * 1_000_000_000 + plus)


def text(key: str, value: str) -> dict[str, Any]:
    """One OTLP attribute."""
    return {"key": key, "value": {"stringValue": value}}


def resource(service: str) -> dict[str, Any]:
    """A resource that names a service."""
    return {"attributes": [text("service.name", service)]}


def span_message(service: str, trace: str, **span: Any) -> dict[str, Any]:
    """One span in a message of its own; the collector also splits traces."""
    scope = {"scope": {"name": "test"}, "spans": [{"traceId": trace, "status": {}, **span}]}
    return {"resourceSpans": [{"resource": resource(service), "scopeSpans": [scope]}]}


def gauge(name: str, unit: str, now: str, value: dict[str, Any]) -> dict[str, Any]:
    """A metric with one point."""
    return {"name": name, "unit": unit, "gauge": {"dataPoints": [{"timeUnixNano": now, **value}]}}


def shop() -> tuple[list[Any], list[Any], list[Any]]:
    """Ten minutes: `web` calls `pay` 12 times a minute, and one of our own services runs too."""
    spans: list[Any] = []
    logs: list[Any] = []
    metrics: list[Any] = []
    for n in range(MINUTES * 12):
        trace, start = f"{n:032x}", START + timedelta(seconds=5 * n)
        order = f"00000000-0000-11f2-81e2-{n:012x}"
        length = 10_000_000 + n * 100_000
        times = {"startTimeUnixNano": nanos(start), "endTimeUnixNano": nanos(start, length)}
        spans.append(span_message("web", trace, spanId=f"{n:015x}a", name="buy", kind=1, **times))
        times = {"startTimeUnixNano": nanos(start, 2_000_000)}
        times["endTimeUnixNano"] = nanos(start, 2_000_000 + length // 2)
        ids = {"spanId": f"{n:015x}b", "parentSpanId": f"{n:015x}a"}
        attributes = [text("order", order)]
        spans.append(
            span_message("pay", trace, name="charge", kind=2, attributes=attributes, **ids, **times)
        )
        record = {
            "timeUnixNano": nanos(start, 3_000_000),
            "traceId": trace,
            "spanId": f"{n:015x}b",
            "body": {"stringValue": f"order {order} paid by {{userId}} in {n} ms"},
        }
        scope = {"scope": {}, "logRecords": [record]}
        logs.append({"resourceLogs": [{"resource": resource("pay"), "scopeLogs": [scope]}]})
    ours = {"spanId": "c" * 16, "startTimeUnixNano": nanos(START)}
    ours["endTimeUnixNano"] = nanos(START, 5)
    spans.append(span_message("change-publisher", "c" * 32, name="query", kind=1, **ours))
    lost = {**ours, "spanId": "d" * 16, "parentSpanId": "e" * 16}
    spans.append(span_message("web", "d" * 32, name="half a trace", kind=1, **lost))
    for minute in range(MINUTES):
        now = nanos(START + timedelta(minutes=minute))
        gauges = [
            gauge("container.cpu.usage", "{cpu}", now, {"asDouble": 0.1}),
            gauge("container.memory.working_set", "By", now, {"asInt": "500"}),
            gauge("container.filesystem.usage", "By", now, {"asInt": "7"}),
        ]
        names = [text("k8s.namespace.name", "shop"), text("k8s.container.name", "pay")]
        where: dict[str, Any] = {"attributes": names}
        kubelet = {"scope": {"name": "kubelet"}, "metrics": gauges}
        metrics.append({"resourceMetrics": [{"resource": where, "scopeMetrics": [kubelet]}]})
    return spans, logs, metrics


@pytest.fixture(scope="module")
def profile() -> Profile:
    """What is known about the small shop."""
    return measure(*shop(), START, MINUTES)


def config(**changes: Any) -> Config:
    """Settings of the tests: no daily rhythm unless one is asked for."""
    values = {"seed": 1, "first_day": date(2026, 9, 21), "jitter": 0.0, "swing": 0.0, "weekend": 1}
    return Config.model_validate({**values, "sizes": {"test": SIZE}, **changes})


def test_the_profile_holds_what_was_measured(profile: Profile) -> None:
    """Rates per minute and latencies of the calls that enter a service."""
    assert {name: s.per_minute for name, s in profile.services.items()} == {"web": 12, "pay": 12}
    assert profile.services["web"].p50_ms == pytest.approx(16, rel=0.02)
    assert profile.services["pay"].p99_ms == pytest.approx(10.9, rel=0.02)
    [group] = profile.groups
    assert (group.service, group.name, group.per_minute) == ("web", "buy", 12)


def test_ids_are_not_in_the_profile(profile: Profile) -> None:
    """Every generated trace gets new ones."""
    saved = profile.model_dump_json()
    assert "11f2-81e2" not in saved and "<uuid:0>" in saved
    assert len(profile.logs) == 1


def test_the_access_log_of_the_proxy_becomes_one_template() -> None:
    """Its time, durations and ports differ in every line."""
    line = (
        '[2026-12-28T04:10:02.349Z] "GET / HTTP/1.1" 200 - via_upstream - "-" 0 475 3 4 "-" '
        '"python-requests/2.34.2" "x" "10.96.213.1:8080" frontend 10.244.0.9:53504 '
        "10.244.0.9:8080 10.244.0.11:33084"
    )
    text = json.dumps({"body": line})
    for pattern, place in CHANGING:
        text = pattern.sub(place, text)
    assert json.loads(text)["body"] == (
        '[<time>] "GET / HTTP/1.1" 200 - via_upstream - "-" 0 475 <ms> <ms> "-" '
        '"python-requests/2.34.2" "x" "10.96.213.1:8080" frontend 10.244.0.9:<port> '
        "10.244.0.9:8080 10.244.0.11:<port>"
    )


def test_a_wrong_clock_of_the_shop_is_not_learned() -> None:
    """The clock of `quote` was 164 s behind. Its logs were right."""
    spans, logs, metrics = shop()
    for message in spans:
        part = message["resourceSpans"][0]
        if part["resource"] == resource("pay"):
            [span] = part["scopeSpans"][0]["spans"]
            for name in ("startTimeUnixNano", "endTimeUnixNano"):
                span[name] = str(int(span[name]) - 164_000_000_000)
    [group] = measure(spans, logs, metrics, START, MINUTES).groups
    for shape in group.shapes:
        (_, _, _, length), (_, _, start, took) = shape.spans
        assert start == (length - took) // 2
        assert [offset for _, _, offset in shape.logs] == [3000]


def test_a_saved_profile_is_the_same_after_loading(profile: Profile, tmp_path: Path) -> None:
    """It is a file in git."""
    path = tmp_path / "profile.json"
    profile.save(path)
    assert Profile.load(path) == profile


def test_a_generated_hour_looks_like_the_shop(profile: Profile) -> None:
    """Same rates and latencies, measured in the same way as in the real one."""
    made = generate_hour(profile, config(), SIZE, date(2026, 9, 22), 5).lines
    spans = [json.loads(line) for line in made["otel.spans"]]
    found = summary(calls(spans), 60)
    assert set(found) == {"web", "pay"}
    for name, real in profile.services.items():
        assert found[name].per_minute == pytest.approx(real.per_minute, rel=0.12)
        assert found[name].p50_ms == pytest.approx(real.p50_ms, rel=0.1)
        assert found[name].p99_ms == pytest.approx(real.p99_ms, rel=0.1)


def test_a_log_tells_the_same_as_its_span(profile: Profile) -> None:
    """The same new order id, and the time that the call really took. Braces stay as they are."""
    made = generate_hour(profile, config(), SIZE, date(2026, 9, 22), 5).lines
    orders = {}
    for line in made["otel.spans"]:
        for r in json.loads(line)["resourceSpans"]:
            for span in r["scopeSpans"][0]["spans"]:
                if span["name"] == "charge":
                    took = int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])
                    order = span["attributes"][0]["value"]["stringValue"]
                    orders[span["spanId"]] = (order, took // 1_000_000)
    records = [
        record
        for line in made["otel.logs"]
        for r in json.loads(line)["resourceLogs"]
        for record in r["scopeLogs"][0]["logRecords"]
    ]
    assert len(records) == len(orders) == len(set(orders.values()))
    for record in records:
        order, took = orders[record["spanId"]]
        assert record["body"]["stringValue"] == f"order {order} paid by {{userId}} in {took} ms"


def test_only_the_metrics_that_jobs_use_are_made(profile: Profile) -> None:
    """CPU and memory, once per interval, with the unit and the type of the real ones."""
    made = generate_hour(profile, config(), SIZE, date(2026, 9, 22), 5).lines
    assert len(made["otel.metrics"]) == 60
    [scope] = json.loads(made["otel.metrics"][0])["resourceMetrics"][0]["scopeMetrics"]
    cpu, memory = scope["metrics"]
    assert (cpu["name"], cpu["unit"]) == ("container.cpu.usage", "{cpu}")
    assert cpu["gauge"]["dataPoints"][0]["asDouble"] == pytest.approx(0.1)
    assert memory["gauge"]["dataPoints"][0]["asInt"] == "500"


@settings(max_examples=15, deadline=None)
@given(
    seed=st.integers(0, 2**40),
    day=st.integers(0, 89),
    hour=st.integers(0, 23),
    scale=st.sampled_from([0.05, 0.3]),
)
def test_every_line_is_valid_and_can_be_made_again(
    seed: int, day: int, hour: int, scale: float
) -> None:
    """Whatever the settings: the contracts of T36 hold, and the same input gives the same bytes."""
    profile = measure(*shop(), START, MINUTES)
    size = Size(scale=scale, metrics_seconds=600)
    settings_ = config(seed=seed, jitter=0.2, swing=0.5, weekend=0.5)
    when = settings_.first_day + timedelta(days=day)
    made = generate_hour(profile, settings_, size, when, hour).lines
    assert made == generate_hour(profile, settings_, size, when, hour).lines
    begin = datetime(when.year, when.month, when.day, hour, tzinfo=UTC)
    for topic, lines in made.items():
        for line in lines:
            message = json.loads(line)
            key = None
            if topic == "otel.spans":
                spans = [
                    s
                    for r in message["resourceSpans"]
                    for sc in r["scopeSpans"]
                    for s in sc["spans"]
                ]
                key = spans[0]["traceId"]
                starts = [int(s["startTimeUnixNano"]) for s in spans]
                assert nanos(begin) <= str(min(starts)) < nanos(begin + timedelta(hours=1))
                assert all(int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"]) for s in spans)
            assert problems(topic, key, message) == []


def test_another_seed_or_hour_gives_other_data(profile: Profile) -> None:
    """Nothing repeats, so no id can appear twice."""
    day = date(2026, 9, 22)
    first = generate_hour(profile, config(), SIZE, day, 5).lines["otel.spans"]
    for other in (
        generate_hour(profile, config(seed=2), SIZE, day, 5),
        generate_hour(profile, config(), SIZE, day, 6),
        generate_hour(profile, config(), SIZE, day + timedelta(days=1), 5),
    ):
        assert not set(first) & set(other.lines["otel.spans"])


def test_the_rhythm_moves_traffic_but_does_not_change_a_working_day() -> None:
    """More in the afternoon, less at night and on weekends; the average of a day stays 1."""
    rhythm = config(swing=0.4, weekend=0.7, peak_hour=14)
    monday, sunday = date(2026, 9, 21), date(2026, 9, 27)
    loads = [rhythm.load(monday, hour) for hour in range(24)]
    assert math.isclose(sum(loads) / 24, 1)
    assert loads.index(max(loads)) == 14 and min(loads) == pytest.approx(0.6)
    assert rhythm.load(sunday, 14) == pytest.approx(0.7 * rhythm.load(monday, 14))


def test_the_history_ends_before_the_first_real_fault() -> None:
    """Otherwise synthetic and real days would lie on top of each other."""
    settings_ = load_config()
    assert settings_.first_day + timedelta(days=settings_.days) <= date(2026, 12, 22)
    assert set(settings_.sizes) == {"small", "large"}


def test_the_profile_in_git_gives_valid_lines() -> None:
    """The real one: 14 services, and every kind of line fits its contract."""
    real, size = Profile.load(PROFILE), Size(scale=0.02, metrics_seconds=1800)
    assert len(real.services) == 14 and "change-publisher" not in real.services
    made = generate_hour(real, load_config(), size, date(2026, 9, 23), 14).lines
    for topic, lines in made.items():
        assert len(lines) > 90 or topic in ("k8s.events", "change.events")
        for line in lines:
            message = json.loads(line)
            spans = message.get("resourceSpans", [{}])[0].get("scopeSpans", [{}])[0].get("spans")
            assert problems(topic, spans[0]["traceId"] if spans else None, message) == []
            assert not re.search(r"<(uuid|trace|span|time|ms|port)", line)


def test_equal_lines_give_equal_files() -> None:
    """A gzip file normally holds the time at which it was made."""
    lines = ["{}", '{"name":"Zürich"}']
    assert pack(lines) == pack(lines) and unpack(pack(lines)) == lines
    assert pack(lines)[4:8] == bytes(4)


def test_a_day_is_stored_by_topic_and_hour(tmp_path: Path) -> None:
    """The names tell Spark which day a file belongs to; the same hour replaces its file."""
    place, slot = (str(tmp_path),), (date(2026, 9, 21), 3)
    first = make_hour(place, "small", slot)
    name = "otel.spans/day=2026-09-21/hour=03.jsonl.gz"
    assert file_name("otel.spans", *slot) == name
    content = (tmp_path / name).read_bytes()
    assert make_hour(place, "small", slot) == first and len(list(tmp_path.rglob("*.gz"))) == 7
    late = tmp_path / "otel.spans/day=2026-09-21/hour=04.from-03.jsonl.gz"
    assert (tmp_path / name).read_bytes() == content
    assert len(content) + len(late.read_bytes()) == first["otel.spans"]
    assert len(read_hour(place, slot).lengths) == 14


def test_the_comparison_marks_what_is_off() -> None:
    """Traffic is compared after the scale is taken out; a service that is missing counts too."""
    shop = {n: Service(per_minute=10, p50_ms=2, p99_ms=9) for n in ("good", "slow", "gone")}
    good = Service(per_minute=1.05, p50_ms=2.1, p99_ms=9)
    made = {"good": good, "slow": Service(per_minute=1, p50_ms=2, p99_ms=12)}
    _, *rows = compare(shop, made, 0.1)
    assert ["!" in row for row in rows] == [False, True, True]


def test_examples_count_as_much_as_what_they_stand_for() -> None:
    """The latencies of a choice are read like those of the shop, or rare calls would be off."""
    values = [float(n * n) for n in range(900)]
    everything = weighted([(value, 1.0) for value in values])
    assert everything == pytest.approx([percentile(values, share) for share in TAIL], rel=0.002)
    # three calls of which the last stands for half of the traffic
    assert weighted([(1, 1), (2, 1), (30, 2)])[0] == pytest.approx(2 + 28 / 3)
