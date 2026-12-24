"""Which alerts are one incident."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import Random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from services.alert_bridge.grouping import Alert, Incident, file_alerts, group, incident_text

START = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=2)
CALLS = {
    ("frontend", "checkout"),
    ("frontend", "ad"),
    ("checkout", "payment"),
    ("checkout", "shipping"),
    ("shipping", "quote"),
}
SERVICES = sorted({service for call in CALLS for service in call})


def alert(service: str, start: float = 0, end: float | None = None, name: str = "Slow") -> Alert:
    """An alert that fires from `start` to `end`, in seconds."""
    return Alert(
        name=name,
        service=service,
        severity="warning",
        summary=f"{service} is slow",
        starts_at=START + timedelta(seconds=start),
        ends_at=None if end is None else START + timedelta(seconds=end),
    )


@st.composite
def alerts(draw: st.DrawFn) -> Alert:
    """Any alert within ten minutes that has ended."""
    start = draw(st.integers(0, 600))
    length = draw(st.integers(0, 300))
    name = draw(st.sampled_from(["Slow", "Errors"]))
    return alert(draw(st.sampled_from(SERVICES)), start, start + length, name)


BATCH = st.lists(alerts(), max_size=12, unique_by=lambda a: a.key)


def sets(found: list[Alert]) -> set[frozenset[Alert]]:
    """Groups without an order."""
    return {frozenset(one) for one in group(found, CALLS, WINDOW)}


class Notebook:
    """The store without a database: applies what `file_alerts` decides."""

    def __init__(self) -> None:
        """No incidents."""
        self.filed: dict[tuple[str, datetime], tuple[Alert, str]] = {}
        self.sent: set[str] = set()
        self.next = 0

    def receive(self, batch: list[Alert]) -> None:
        """One webhook."""
        known = {key: replace(a, incident=owner) for key, (a, owner) in self.filed.items()}
        for one in batch:
            known[one.key] = replace(
                one, incident=known[one.key].incident if one.key in known else None
            )
        for found in file_alerts(list(known.values()), self.sent, CALLS, WINDOW):
            if found.id is None:
                self.next += 1
            owner = found.id or f"inc-{self.next:04d}"
            for one in found.alerts:
                self.filed[one.key] = (one, owner)

    def incidents(self) -> set[frozenset[Alert]]:
        """Alerts by incident, as they were reported."""
        by_owner: dict[str, set[Alert]] = {}
        for one, owner in self.filed.values():
            by_owner.setdefault(owner, set()).add(replace(one, incident=None))
        return {frozenset(found) for found in by_owner.values()}


@pytest.mark.parametrize(
    ("other", "together"),
    [
        (alert("payment", 100, name="Errors"), True),  # the same service
        (alert("checkout", 100), True),  # calls payment
        (alert("frontend", 100), False),  # calls checkout, which has no alert
        (alert("payment", 180), True),  # 2 minutes after the first one ended
        (alert("payment", 181), False),
    ],
)
def test_two_alerts(other: Alert, together: bool) -> None:
    """Near in the call graph and near in time."""
    assert len(group([alert("payment", 0, 60), other], CALLS, WINDOW)) == (1 if together else 2)


def test_an_alert_that_still_fires_keeps_the_incident_open() -> None:
    """In S03 the last alert came 151 s after the first."""
    assert len(group([alert("payment"), alert("checkout", 900)], CALLS, WINDOW)) == 1


def test_a_chain_of_services_is_one_incident() -> None:
    """One fault gives up to 13 alerts on 11 services."""
    chain = [alert(service, 10) for service in ("quote", "shipping", "checkout", "frontend", "ad")]
    assert len(group(chain, CALLS, WINDOW)) == 1


@given(BATCH, st.randoms())
def test_the_order_does_not_matter(batch: list[Alert], random: Random) -> None:
    """Alerts of one fault come in any order."""
    mixed = random.sample(batch, len(batch))
    assert sets(mixed) == sets(batch)


@given(BATCH)
def test_every_alert_is_in_exactly_one_incident(batch: list[Alert]) -> None:
    """None is lost and none is counted twice."""
    assert sorted(a.key for one in group(batch, CALLS, WINDOW) for a in one) == sorted(
        a.key for a in batch
    )


@given(BATCH, st.data())
def test_webhooks_in_any_order_and_repeated_give_the_same_incidents(
    batch: list[Alert], data: st.DataObject
) -> None:
    """One at a time, mixed and repeated, is the same as all at once."""
    repeats = data.draw(st.lists(st.sampled_from(batch), max_size=6)) if batch else []
    book = Notebook()
    for one in data.draw(st.permutations(batch + repeats)):
        book.receive([one])
    assert book.incidents() == sets(batch)


@given(BATCH, st.data())
def test_duplicates_never_open_a_second_incident(batch: list[Alert], data: st.DataObject) -> None:
    """Also after the commander got the incidents."""
    book = Notebook()
    book.receive(batch)
    before = book.incidents()
    book.sent = {owner for _, owner in book.filed.values()}
    for one in data.draw(st.permutations(batch)):
        book.receive([one])
    assert book.incidents() == before


def test_a_late_alert_joins_the_incident_that_was_sent() -> None:
    """No second task for the same fault."""
    sent = replace(alert("payment"), incident="inc-0001")
    [found] = file_alerts([sent, alert("checkout", 150)], {"inc-0001"}, CALLS, WINDOW)
    assert found == Incident(id="inc-0001", alerts=[alert("checkout", 150)])


def test_an_alert_between_two_waiting_incidents_joins_them() -> None:
    """The younger one disappears."""
    first = replace(alert("payment"), incident="inc-0001")
    second = replace(alert("frontend", 10), incident="inc-0002")
    [found] = file_alerts([second, alert("checkout", 20), first], set(), CALLS, WINDOW)
    assert (found.id, {a.service for a in found.alerts}) == ("inc-0001", {"checkout", "frontend"})
    assert found.merged == {"inc-0002"}


def test_an_incident_that_was_sent_is_never_merged_away() -> None:
    """Its task exists. A waiting one joins it, another one that was sent stays."""
    old = replace(alert("payment"), incident="inc-0001")
    sent = replace(alert("frontend", 10), incident="inc-0002")
    bridge = alert("checkout", 20)
    [found] = file_alerts([old, sent, bridge], {"inc-0002"}, CALLS, WINDOW)
    assert (found.id, found.merged) == ("inc-0002", {"inc-0001"})
    [found] = file_alerts([old, sent, bridge], {"inc-0001", "inc-0002"}, CALLS, WINDOW)
    assert (found.id, found.merged, found.alerts) == ("inc-0001", set(), [bridge])


def test_alerts_of_one_incident_stay_together() -> None:
    """Also when their services no longer call each other."""
    one = replace(alert("ad"), incident="inc-0001")
    two = replace(alert("quote"), incident="inc-0001")
    assert file_alerts([one, two], set(), CALLS, WINDOW) == []


def test_the_fingerprint_is_about_what_is_wrong_and_where() -> None:
    """Severity, text and time may change while an alert fires."""
    one = alert("payment")
    assert (
        one.fingerprint
        == replace(alert("payment", 5), severity="critical", summary="x").fingerprint
    )
    assert (
        len({one.fingerprint, alert("ad").fingerprint, alert("payment", name="E").fingerprint}) == 3
    )


def test_the_text_for_the_commander() -> None:
    """Its prompt expects this form. An alert that came back is told once, with its last text."""
    again = replace(alert("payment", 200), summary="payment is slower")
    text = incident_text("inc-1", [again, alert("checkout", 30), alert("payment", 0, 60)])
    assert text == (
        "Incident inc-1\n"
        "Started: 2026-12-24T10:00:00Z\n"
        "Alerts:\n"
        "- Slow: payment is slower\n"
        "- Slow: checkout is slow"
    )
