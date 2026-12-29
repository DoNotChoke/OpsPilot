"""Incidents, changes and dirty data in the generated history (P2-03)."""

import json
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import cache
from typing import Any

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from evals.models import Truth
from generator import defects
from generator.config import Config, Defects, Incidents, Size, load_config
from generator.days import PROFILE
from generator.incidents import CALLED, MINUTE, NEEDS, SPACE, TARGETS, Incident, nanos, plan
from generator.profile import Profile, Shape, Template, percentile
from generator.telemetry import Hour, Made, generate_hour
from generator.traces import CLIENT, Blow, retell
from scripts.topics import problems
from target import truth_sync
from target.injector import FAULT_TYPES

REAL = load_config()
SMALL = Size(scale=0.15, metrics_seconds=60)
Row = tuple[str, dict[str, Any]]


@cache
def shop() -> Profile:
    """The measured shop."""
    return Profile.load(PROFILE)


def clean(**changes: Any) -> Config:
    """The real settings without defects and incidents, except those asked for."""
    nothing = {"defects": Defects(), "incidents": Incidents(), "release": None}
    return REAL.model_copy(update={**nothing, **changes})


def rows(lines: list[str]) -> Iterator[Row]:
    """Service and span of every span in some lines."""
    for line in lines:
        for part in json.loads(line)["resourceSpans"]:
            attributes = part["resource"]["attributes"]
            [service] = [
                a["value"]["stringValue"] for a in attributes if a["key"] == "service.name"
            ]
            for scope in part["scopeSpans"]:
                yield from ((service, span) for span in scope["spans"])


def took(span: dict[str, Any]) -> float:
    """Duration in ms."""
    return (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1e6


# --- one trace -------------------------------------------------------------------------------

NAMES = ("web", "web", "pay", "pay", "web", "mail", "web", "ads")
KINDS = (2, CLIENT, 2, 1, CLIENT, 2, CLIENT, 2)
TEMPLATES = [
    Template(service=name, scope={}, fields={"kind": kind})
    for name, kind in zip(NAMES, KINDS, strict=True)
]
# web calls pay (which works inside), and then mail; it calls ads next to pay
TRACE = Shape(
    spans=[
        *[(0, -1, 0, 1000), (1, 0, 100, 400), (2, 1, 150, 300), (3, 2, 200, 100)],
        *[(4, 0, 600, 200), (5, 4, 650, 100), (6, 0, 120, 250), (7, 6, 130, 200)],
    ],
    logs=[(0, 0, 50), (1, 2, 400), (2, 0, 900)],
)


def told(blow: Blow, service: str = "pay") -> tuple[dict[int, tuple[int, int]], Any]:
    """Start and length by template, after something happened to the calls of a service."""
    story = retell(TRACE, TEMPLATES, lambda _, called, __: blow if called == service else None)
    return {number: (start, length) for number, _, start, length in story.spans}, story


def test_a_trace_without_trouble_stays_as_it_was() -> None:
    """For the small one and every example in the profile."""
    everything = [(TRACE, TEMPLATES)]
    everything += [(shape, shop().spans) for group in shop().groups for shape in group.shapes]
    for shape, templates in everything:
        story = retell(shape, templates)
        times = [
            sorted((n, start, length) for n, _, start, length in s.spans) for s in (shape, story)
        ]
        assert times[0] == times[1]
        assert sorted((n, at) for n, _, at in shape.logs) == sorted(
            (n, at) for n, _, at in story.logs
        )


def test_who_waits_for_a_slow_call_is_slower_and_nobody_else() -> None:
    """The caller, and what it does next. A call at the same time is not touched."""
    spans, story = told(Blow(wait=1000))
    assert spans[0] == (0, 2000) and spans[1] == (100, 1400)
    assert spans[2] == (650, 300)  # pay itself is as fast as before; half of the wait is before it
    assert spans[4] == (1600, 200) and spans[6] == (120, 250)
    assert [at for _, _, at in story.logs if at > 1000] == [1900] and not story.failed


def test_a_slow_service_works_longer_in_all_its_spans() -> None:
    """Its caller waits for it."""
    spans, _ = told(Blow(stretch=3))
    assert spans[2][1] == 900 and spans[3][1] == 300
    assert spans[1][1] == 1000 and spans[0][1] == 1600


def test_a_failed_call_ends_the_work_of_its_callers() -> None:
    """The order without payment gets no mail, and the one who waited sees the error."""
    spans, story = told(Blow(wait=5000, error="refused", arrives=False))
    assert not {2, 3, 4, 5} & set(spans) and 7 in spans
    assert {story.spans[n][0] for n in story.failed} == {0, 1}
    assert spans[1][1] >= 5000 and spans[0][1] >= 5100
    [(service, text, _, _)] = story.cries
    assert service == "web" and text == "call to pay failed: refused"
    assert 2 not in {number for number, _, _ in story.logs}  # what would have come at the end


def test_an_error_of_the_service_itself_is_in_its_own_span() -> None:
    """And a caller goes on without an answer that it does not need."""
    _, story = told(Blow(error="broken"))
    assert {story.spans[n][0] for n in story.failed} == {0, 1, 2}
    assert [cry[0] for cry in story.cries] == ["pay"]
    templates = [t.model_copy(update={"service": "email"}) if t.service == "mail" else t
                 for t in TEMPLATES]  # fmt: skip
    judge = lambda _, called, __: Blow(error="full") if called == "email" else None  # noqa: E731
    story = retell(TRACE, templates, judge)
    assert {story.spans[n][0] for n in story.failed} == {4, 5} and len(story.spans) == 8


# --- the plan --------------------------------------------------------------------------------


@settings(max_examples=30, deadline=None)
@given(
    seed=st.integers(0, 2**40),
    per_day=st.integers(1, 12),
    share=st.floats(0, 1),
    longest=st.integers(10, 100),
)
def test_incidents_never_overlap(seed: int, per_day: int, share: float, longest: int) -> None:
    """Otherwise nobody could say which one a symptom belongs to."""
    wanted = {"per_day": per_day, "minutes": (10, longest), "with_change": share, "decoys": share}
    try:
        incidents = Incidents.model_validate({**wanted, "harmless_changes": 3})
    except ValueError:
        assert per_day * (longest + 11) > 24 * 60
        return
    config = clean(seed=seed, days=10, incidents=incidents)
    happened = plan(config)
    assert len(happened.incidents) == 10 * per_day
    begin, end = nanos(config.first_day), nanos(config.first_day + timedelta(days=10))
    for before, after in zip([None, *happened.incidents], [*happened.incidents, None], strict=True):
        assert (before.end if before else begin) + SPACE <= (after.start if after else end)
    for incident in happened.incidents:
        Truth.model_validate(incident.truth())
        assert all(incident.start <= a < b <= incident.end for a, b in incident.outages)
        if incident.fault_type == "bad_deploy":
            assert incident.params["change"] == "deploy"
    assert happened.changes == sorted(happened.changes, key=lambda change: change.moment)


def test_every_fault_type_comes_equally_often() -> None:
    """All ten that the injector knows, 270 incidents in 90 days."""
    assert set(TARGETS) == FAULT_TYPES
    counts = Counter(incident.fault_type for incident in plan(REAL).incidents)
    assert counts == dict.fromkeys(FAULT_TYPES, 27)


def test_targets_are_called_as_the_plan_believes() -> None:
    """A fault in a service that nobody calls would leave no trace."""
    calls = set()
    for group in shop().groups:
        for shape in group.shapes:
            for number, parent, _, _ in shape.spans:
                if parent >= 0:
                    caller = shop().spans[shape.spans[parent][0]].service
                    calls.add((caller, shop().spans[number].service))
    assert set(CALLED) <= {called for _, called in calls}
    assert {(name, other) for name, others in NEEDS.items() for other in others} <= calls


def test_a_change_alone_proves_nothing() -> None:
    """Most changes are harmless, and about half of the faults come without one."""
    happened = plan(REAL)
    caused = {i.start for i in happened.incidents if i.params["change"]}
    ended = {i.end for i in happened.incidents if i.params["change"]}
    harmless = [c for c in happened.changes if c.moment not in caused | ended]
    assert len(harmless) > 1.5 * len(caused)
    others = [i for i in happened.incidents if i.fault_type != "bad_deploy"]
    assert 0.35 < sum(i.params["change"] is not None for i in others) / len(others) < 0.65
    decoys = [i for i in happened.incidents if i.params["decoy"]]
    assert len(decoys) > 20
    for incident in decoys:
        near = [c for c in harmless if 0 < incident.start - c.moment <= SPACE]
        assert near and all(change.target != incident.service for change in near)


def test_a_change_says_what_was_there_before() -> None:
    """The image or the variant of the change before it."""
    now: dict[str, str] = {}
    for change in plan(REAL).changes:
        if " -> " in change.detail:
            old, new = change.detail.removeprefix("image ").split(" -> ")
            assert old == now.get(change.target, old) and old != new
            now[change.target] = new


# --- what an hour with an incident looks like ------------------------------------------------


@cache
def hour(fault_type: str) -> tuple[Incident, Config, Made]:
    """The hour in which an incident of this kind begins, with nothing else wrong in it."""
    config = clean(incidents=REAL.incidents.model_copy(update={"stray_errors": 0}))
    quiet = ("currency", "email", "frontend", "quote")  # too fast, or not needed by the caller
    found = [
        i for i in plan(config).incidents
        if i.fault_type == fault_type
        and (fault_type == "kafka_lag" or i.service not in quiet)
        and i.start % (60 * MINUTE) < 30 * MINUTE and i.end - i.start > 20 * MINUTE
        and i.params.get("failure_ratio", 1) > 0.3 and i.params.get("slower", 9) > 3
    ]  # fmt: skip
    incident = found[0]
    begin = datetime.fromtimestamp(incident.start // 1_000_000_000, UTC)
    return incident, config, generate_hour(shop(), config, SMALL, begin.date(), begin.hour)


def hurt(incident: Incident, made: Made) -> dict[str, tuple[float, float]]:
    """Share of failed calls and p90 in ms per caller-side service, during the incident only."""
    lengths: dict[str, list[float]] = defaultdict(list)
    failed = Counter[str]()
    for service, span in rows(made.lines["otel.spans"]):
        if incident.start <= int(span["startTimeUnixNano"]) < incident.end and span["kind"] == 2:
            lengths[service].append(took(span))
            failed[service] += span["status"].get("code") == 2
    return {
        name: (failed[name] / len(values), percentile(sorted(values), 0.9))
        for name, values in lengths.items()
    }


@pytest.mark.parametrize("fault_type", sorted(FAULT_TYPES - {"cpu_saturation", "kafka_lag"}))
def test_callers_of_the_broken_service_suffer_too(fault_type: str) -> None:
    """More errors or longer waits up to the edge of the shop, or a sign on the pod itself."""
    incident, config, made = hour(fault_type)
    if "missing_image" in incident.params:
        assert "Failed to pull image" in "".join(made.lines["k8s.events"])
        return
    begin = datetime.fromtimestamp(incident.start // 1_000_000_000, UTC)
    quiet = config.model_copy(update={"incidents": Incidents()})
    before = hurt(incident, generate_hour(shop(), quiet, SMALL, begin.date(), begin.hour))
    now = hurt(incident, made)
    callers = {
        shop().spans[shape.spans[row[1]][0]].service
        for group in shop().groups
        for shape in group.shapes
        for row in shape.spans
        if row[1] >= 0 and shop().spans[row[0]].service == incident.service
    } - {incident.service}
    assert not any(errors for name, (errors, _) in before.items() if name != "flagd")
    worse = {
        name for name, (errors, p90) in now.items() if errors > 0.01 or p90 > 1.2 * before[name][1]
    }
    if fault_type == "dns_failure":  # the broken service is the one that calls
        assert incident.service in worse
    assert callers & worse
    assert worse - {incident.service} and "flagd" not in worse


def values(made: Made, name: str, service: str) -> list[float]:
    """The values of a metric of one container, in the order of time."""
    found = []
    for line in made.lines["otel.metrics"]:
        [part] = json.loads(line)["resourceMetrics"]
        texts = [a["value"].get("stringValue") for a in part["resource"]["attributes"]]
        for metric in part["scopeMetrics"][0]["metrics"]:
            if metric["name"] == name and (service in texts or not service):
                [point] = metric["gauge"]["dataPoints"]
                found.append(float(point.get("asInt", point.get("asDouble"))))
    return found


def test_metrics_show_what_traces_do_not() -> None:
    """Restarts, a full memory, a busy CPU, and a queue that grows."""
    for fault_type in ("crashloop", "oom"):
        incident, _, made = hour(fault_type)
        restarts = values(made, "k8s.container.restarts", incident.service)
        assert restarts[-1] - restarts[0] >= 2 and 0 in values(
            made, "k8s.container.ready", incident.service
        )
        assert "Back-off restarting" in "".join(made.lines["k8s.events"])
    incident, _, made = hour("oom")
    [limit] = set(values(made, "k8s.container.memory_limit", incident.service))
    assert 0.8 < max(values(made, "container.memory.working_set", incident.service)) / limit <= 1
    incident, _, made = hour("cpu_saturation")
    assert max(values(made, "container.cpu.usage", incident.service)) > 0.9
    _, _, made = hour("kafka_lag")
    lag = values(made, "kafka.consumer_group.lag", "")
    assert lag[0] < 4 and max(lag) > 1000


def test_nothing_but_the_truth_names_an_incident() -> None:
    """No id, no fault type, no word of the injector in anything that goes to `landing`."""
    words = {*FAULT_TYPES, "gen-", "generated", "incident", "inject", "chaos", "truth", "fault"}
    healthy = json.dumps(shop().model_dump(mode="json")).lower()
    words = {word for word in words if word not in healthy}
    assert {"crashloop", "gen-", "inject", "truth"} <= words
    for fault_type in FAULT_TYPES:
        incident, _, made = hour(fault_type)
        lines = [line for topic in made.lines.values() for line in topic] + [*made.late]
        everything = "\n".join([*lines, json.dumps(made.defects)]).lower()
        assert not [word for word in {*words, incident.id} if word in everything]
        for topic, content in made.lines.items():
            for line in content[:: 1 if "event" in topic else 50]:
                message = json.loads(line)
                key = message.get("target")
                if topic == "otel.spans":
                    key = message["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
                assert problems(topic, key, message) == []


def test_an_incident_goes_on_in_the_next_hour() -> None:
    """Hours are made apart from each other, but they follow the same plan."""
    config = clean(incidents=REAL.incidents)
    incident = next(
        i for i in plan(config).incidents
        if i.end // (60 * MINUTE) > i.start // (60 * MINUTE) and i.fault_type == "dependency_down"
    )  # fmt: skip
    after = datetime.fromtimestamp(incident.end // 1_000_000_000, UTC)
    story = Hour(shop(), config, SMALL, after.date(), after.hour)
    failed = [t.start for t in story.traces if len(t.story.failed) > 1]
    assert any(start < incident.end for start in failed)


# --- the release -----------------------------------------------------------------------------


def test_the_new_version_is_slower_for_good() -> None:
    """From its first hour on, and whoever calls it notices."""
    release = REAL.release
    assert release is not None and REAL.first_day < release.day
    config = clean(release=release)
    before, after = (
        list(rows(generate_hour(shop(), config, SMALL, day, 9).lines["otel.spans"]))
        for day in (release.day - timedelta(days=3), release.day + timedelta(days=4))
    )  # both are a Friday
    medians = [
        percentile(sorted(took(s) for n, s in part if n == release.service and s["kind"] == 2), 0.5)
        for part in (before, after)
    ]
    assert medians[1] / medians[0] == pytest.approx(release.slower, rel=0.05)
    changes = [c for c in plan(config).changes if release.version in c.detail]
    assert [(c.moment, c.target) for c in changes] == [(nanos(release.day), release.service)]


# --- defects ---------------------------------------------------------------------------------


@settings(max_examples=12, deadline=None)
@given(
    seed=st.integers(0, 2**40),
    twice=st.floats(0, 0.3),
    late=st.floats(0, 0.3),
    hot=st.floats(0.1, 0.9),
    wrong=st.floats(0, 1),
)
@example(seed=26, twice=0, late=0.28515625, hot=0.5, wrong=0)  # a first span with an empty user.id
def test_what_is_made_is_found_again(
    seed: int, twice: float, late: float, hot: float, wrong: float
) -> None:
    """At any rate, also while something is broken: a reader of the files counts exactly what the
    generator counted."""
    dirt = {"duplicate_spans": twice, "late_spans": late, "hot_user": hot, "skewed_hours": wrong}
    dirty = Defects.model_validate({**dirt, "json_logs_from": REAL.first_day})
    config = clean(seed=seed, days=10, defects=dirty, incidents=REAL.incidents)
    incident = next(i for i in plan(config).incidents if i.fault_type == "dependency_down")
    begin = datetime.fromtimestamp(incident.start // 1_000_000_000, UTC)
    size = Size(scale=0.05, metrics_seconds=3600)
    made = generate_hour(shop(), config, size, begin.date(), begin.hour)
    parts = (made.lines["otel.spans"], made.late, made.lines["otel.logs"])
    found = defects.measure(*([json.loads(line) for line in lines] for lines in parts))
    assert +found == +made.defects
    for part, whole, rate in (
        ("duplicate_spans", "spans", twice),
        ("late_spans", "spans", late),
        ("hot_requests", "user_requests", hot),
    ):
        chance = 5 * (rate * (1 - rate) / found[whole]) ** 0.5 + 5 / found[whole]
        assert found[part] / found[whole] == pytest.approx(rate, abs=chance)


@settings(max_examples=50, deadline=None)
@given(seed=st.integers(0, 2**40), rate=st.floats(0, 1))
def test_the_share_of_hours_with_a_wrong_clock_is_exact(seed: int, rate: float) -> None:
    """There are too few of them to leave it to chance."""
    config = clean(seed=seed, defects=Defects(skewed_hours=rate))
    hours = [(REAL.first_day + timedelta(days=d), h) for d in range(90) for h in range(24)]
    found = [defects.skew(config, ["a", "b"], *slot) for slot in hours]
    assert abs(sum(map(bool, found)) - rate * len(hours)) <= 1
    offsets = [abs(ns) / 1e9 for one in found for ns in one.values()]
    assert all(0.5 <= seconds <= 5 for seconds in offsets)


def test_a_copy_is_the_same_span_again() -> None:
    """With the same id and content, so that dropping either one is right."""
    config = clean(defects=Defects(duplicate_spans=0.2, late_spans=0.2))
    made = generate_hour(shop(), config, Size(scale=0.05, metrics_seconds=3600), REAL.first_day, 3)
    seen: dict[str, Row] = {}
    for service, span in rows([*made.lines["otel.spans"], *made.late]):
        assert seen.setdefault(span["spanId"], (service, span)) == (service, span)
    assert made.late and made.defects["spans"] == len(seen)


def test_logs_change_their_format_and_not_their_meaning() -> None:
    """The text of before is the message of after; the access log of the proxy stays."""
    day = date(2026, 11, 5)
    old, new = (
        generate_hour(shop(), config, Size(scale=0.02, metrics_seconds=3600), day, 9)
        for config in (clean(), clean(defects=Defects(json_logs_from=day)))
    )
    texts: list[list[str]] = [[], []]
    for n, made in enumerate((old, new)):
        for line in made.lines["otel.logs"]:
            for scope in json.loads(line)["resourceLogs"][0]["scopeLogs"]:
                for record in scope["logRecords"]:
                    text = record["body"].get("stringValue", "")
                    assert problems("otel.logs", None, json.loads(line)) == []
                    if n and text.startswith("{"):
                        entry = json.loads(text)
                        assert entry["level"] and "severityText" not in record
                        text = entry["message"]
                    texts[n].append(text)
    assert sorted(texts[0]) == sorted(texts[1])
    silent = texts[1].count("")  # `shipping` writes one kind of log without a text
    assert old.defects["json_logs"] == 0 < new.defects["json_logs"]
    assert new.defects["json_logs"] == new.defects["logs"] - silent


def test_the_report_marks_a_rate_that_is_off() -> None:
    """Also when a reader finds something else than what was made."""
    config, days = clean(defects=Defects(duplicate_spans=0.1)), [REAL.first_day]
    good = Counter(spans=10_000, duplicate_spans=1_050, hours=24, user_requests=9, logs=9)
    bad = good + Counter(duplicate_spans=100)
    assert "!" not in defects.report(config, days, good, good)
    assert "!" in defects.report(config, days, bad, bad)
    assert "!" in defects.report(config, days, good, good + Counter(duplicate_spans=1))


# --- the truth -------------------------------------------------------------------------------


def test_the_truth_of_some_days_is_replaced() -> None:
    """Only generated records of these days go; those of real faults stay."""
    sent: list[str] = []

    def sql(statement: str) -> list[list[Any]]:
        """Remember a statement."""
        sent.append(statement)
        return [[1]]

    records = [incident.truth() for incident in plan(REAL).incidents[:3]]
    truth_sync.replace(sql, records, "gen-", date(2026, 9, 21), date(2026, 9, 22))
    [delete] = [statement for statement in sent if statement.startswith("DELETE")]
    assert "LIKE 'gen-%'" in delete and "2026-09-21" in delete and "2026-09-22" in delete
    assert sent[-1].startswith("MERGE") and sent.index(delete) < len(sent) - 1
    assert all(record["injection_id"].startswith("gen-2026") for record in records)
