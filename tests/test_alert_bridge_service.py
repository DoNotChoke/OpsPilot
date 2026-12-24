"""alert-bridge without a cluster: webhooks, and when and how the commander is called.

tests/integration/test_alert_bridge.py runs the same with real Postgres and kagent.
"""

import json
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from starlette.applications import Starlette

from services.alert_bridge.app import create_app
from services.alert_bridge.commander import Commander, Task
from services.alert_bridge.dispatcher import Dispatcher
from services.alert_bridge.grouping import Alert, Call
from services.alert_bridge.store import Record
from services.common.http import BackendError

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def webhook(*services: str, status: str = "firing", **labels: str) -> dict[str, Any]:
    """What Alertmanager sends."""
    return {
        "version": "4",
        "status": status,
        "alerts": [
            {
                "status": status,
                "labels": {
                    "alertname": "ShopRequestErrors",
                    "service": service,
                    "severity": "critical",
                    **labels,
                },
                "annotations": {"summary": f"{service}: 30% of the requests fail"},
                "startsAt": "2026-12-24T10:00:00.123456789Z",
                "endsAt": "0001-01-01T00:00:00Z" if status == "firing" else "2026-12-24T10:05:00Z",
            }
            for service in services
        ],
    }


class FakeStore:
    """Remembers what it is told; the real one is tested on Postgres."""

    def __init__(self, record: Record | None = None, broken: bool = False) -> None:
        """Start with at most one incident."""
        self.record, self.broken = record, broken
        self.received: list[Alert] = []
        self.calls: Collection[Call] = ()

    async def receive(self, alerts: Collection[Alert], calls: Collection[Call]) -> list[str]:
        """Keep the alerts."""
        if self.broken:
            raise BackendError("Postgres failed: OperationalError")
        self.received, self.calls = list(alerts), calls
        return ["inc-1"]

    async def active(self) -> Record | None:
        """The incident, while the commander works on it."""
        busy = self.record and self.record.state in ("sending", "investigating")
        return self.record if busy else None

    async def claim(self) -> Record | None:
        """Claim the incident if it waits."""
        if self.record and self.record.state == "waiting":
            self.record.state = "sending"
            return self.record
        return None

    async def update(self, incident: str, state: str, task_id: str | None = None) -> None:
        """Change the incident."""
        assert self.record and self.record.id == incident
        self.record.state, self.record.task_id = state, task_id or self.record.task_id

    async def recent(self) -> list[Record]:
        """All incidents."""
        return [self.record] if self.record else []


class FakeCommander:
    """kagent with the tasks of one context."""

    def __init__(self, *states: str, lose_answer: bool = False, exists: bool = False) -> None:
        """Give these states one after the other."""
        self.states, self.lose_answer, self.exists = list(states), lose_answer, exists
        self.texts: list[str] = []

    async def find(self, context: str) -> Task | None:
        """The task, if one was started."""
        return Task("task-1", "working") if self.exists else None

    async def start(self, context: str, text: str) -> Task:
        """Start a task; the answer can get lost on the way back."""
        self.texts.append(text)
        self.exists = True
        if self.lose_answer:
            raise BackendError("kagent did not answer: ReadTimeout")
        return Task("task-1", "submitted")

    async def get(self, task: str) -> Task:
        """The next state."""
        return Task(task, self.states.pop(0))


async def no_calls() -> set[Call]:
    """No service graph."""
    return set()


def incident(
    state: str = "waiting", task: str | None = None, sent: datetime | None = None
) -> Record:
    """An incident with one alert."""
    alert = Alert("Slow", "payment", "warning", "payment is slow", NOW)
    return Record("inc-1", state, NOW, "ctx-1", task, sent, [alert])


async def request(app: Starlette, method: str, path: str, body: Any = None) -> httpx2.Response:
    """One request without a network."""
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, json=body)


async def test_a_webhook_becomes_alerts() -> None:
    """Firing alerts have no end; resolved ones do."""
    store = FakeStore()
    answer = await request(create_app(store, no_calls), "POST", "/alerts", webhook("payment"))
    assert (answer.status_code, answer.json()) == (200, {"opened": ["inc-1"]})
    [alert] = store.received
    assert (alert.name, alert.service, alert.ends_at) == ("ShopRequestErrors", "payment", None)
    assert alert.starts_at == datetime(2026, 12, 24, 10, 0, 0, 123456, UTC)
    await request(create_app(store, no_calls), "POST", "/alerts", webhook("ad", status="resolved"))
    assert store.received[0].ends_at == datetime(2026, 12, 24, 10, 5, tzinfo=UTC)


async def test_an_alert_without_a_service_does_not_stop_the_others() -> None:
    """Alertmanager does not send again after a 4xx, so the rest would be lost."""
    store = FakeStore()
    body = webhook("payment", "ad")
    del body["alerts"][0]["labels"]["service"]
    answer = await request(create_app(store, no_calls), "POST", "/alerts", body)
    assert answer.status_code == 200
    assert [alert.service for alert in store.received] == ["ad"]


async def test_alertmanager_sends_again_when_nothing_was_stored() -> None:
    """It repeats after a 5xx. Without the graph the alerts could be grouped wrongly."""

    async def broken() -> set[Call]:
        """Prometheus is down."""
        raise BackendError("Prometheus did not answer")

    for app in (create_app(FakeStore(broken=True), no_calls), create_app(FakeStore(), broken)):
        assert (await request(app, "POST", "/alerts", webhook("payment"))).status_code == 503


async def test_nonsense_is_refused() -> None:
    """Sending it again would not help."""
    app = create_app(FakeStore(), no_calls)
    assert (await request(app, "POST", "/alerts", {"alerts": "x"})).status_code == 400


async def test_incidents_can_be_read() -> None:
    """For people and for the eval harness."""
    app = create_app(FakeStore(incident("paused", "task-1", NOW)), no_calls)
    [found] = (await request(app, "GET", "/incidents")).json()
    assert (found["id"], found["state"], found["task_id"]) == ("inc-1", "paused", "task-1")
    assert found["alerts"][0]["service"] == "payment"


async def test_an_incident_is_sent_once_and_followed_until_it_pauses() -> None:
    """One step at a time, as the loop does it."""
    store, commander = FakeStore(incident()), FakeCommander("working", "input-required")
    dispatcher = Dispatcher(store, commander, now=lambda: NOW)
    states = []
    for _ in range(4):
        await dispatcher.step()
        assert store.record
        states.append(store.record.state)
    assert states == ["investigating", "investigating", "paused", "paused"]
    [text] = commander.texts
    assert text.startswith("Incident inc-1\n")


@pytest.mark.parametrize(
    ("task_state", "state"),
    [
        ("completed", "completed"),
        ("failed", "failed"),
        ("canceled", "failed"),
        ("rejected", "failed"),
    ],
)
async def test_how_a_task_can_end(task_state: str, state: str) -> None:
    """All other ends are failures."""
    store = FakeStore(incident("investigating", "task-1", NOW))
    await Dispatcher(store, FakeCommander(task_state), now=lambda: NOW).step()
    assert store.record and store.record.state == state


async def test_a_lost_answer_does_not_start_a_second_task() -> None:
    """The same as a crash between sending and writing down the task."""
    store, commander = FakeStore(incident()), FakeCommander(lose_answer=True)
    dispatcher = Dispatcher(store, commander, now=lambda: NOW)
    with pytest.raises(BackendError):
        await dispatcher.step()
    assert store.record and store.record.state == "sending"
    await Dispatcher(store, commander, now=lambda: NOW).step()
    assert (store.record.state, store.record.task_id) == ("investigating", "task-1")
    assert len(commander.texts) == 1


async def test_a_task_that_never_ends_does_not_block_the_next_incident() -> None:
    """A task stays `working` forever when the agent's pod dies."""
    late = NOW + timedelta(minutes=11)
    store = FakeStore(incident("investigating", "task-1", NOW))
    await Dispatcher(store, FakeCommander(), now=lambda: late).step()
    assert store.record and store.record.state == "lost"


async def test_the_loop_survives_errors() -> None:
    """Of the backends, and of our own."""
    slept: list[float] = []

    class Stop(BaseException):
        """Ends the endless loop."""

    async def sleep(seconds: float) -> None:
        """Let the loop turn three times."""
        slept.append(seconds)
        if len(slept) == 3:
            raise Stop

    class Broken(FakeStore):
        """Fails in two ways."""

        async def active(self) -> Record | None:
            """An expected and an unexpected error."""
            raise BackendError("down") if len(slept) else RuntimeError("bug")

    with pytest.raises(Stop):
        await Dispatcher(Broken(), FakeCommander(), sleep=sleep).run()
    assert len(slept) == 3


async def test_what_kagent_is_asked() -> None:
    """The user decides in whose list the session is; without blocking the answer is immediate."""
    seen: list[tuple[httpx2.Request, dict[str, Any]]] = []

    def kagent(sent: httpx2.Request) -> httpx2.Response:
        """Answer like kagent."""
        body = json.loads(sent.content)
        seen.append((sent, body))
        task = {"id": "t1", "status": {"state": "working"}}
        result = {"tasks": [task]} if body["method"] == "tasks/list" else task
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    url = "http://gateway/a2a/incident-commander"
    commander = Commander(url, "k1", "admin@kagent.dev", httpx2.MockTransport(kagent))
    assert await commander.start("ctx", "Incident inc-1") == Task("t1", "working")
    assert await commander.find("ctx") == Task("t1", "working")
    assert await commander.get("t1") == Task("t1", "working")
    sent, body = seen[0]
    assert str(sent.url) == f"{url}/"
    assert sent.headers["Authorization"] == "Bearer k1"
    assert sent.headers["X-User-Id"] == "admin@kagent.dev"
    assert body["params"]["configuration"] == {"blocking": False}
    assert body["params"]["message"]["contextId"] == "ctx"
    assert [body["params"] for _, body in seen[1:]] == [{"contextId": "ctx"}, {"id": "t1"}]


async def test_an_error_inside_a_successful_answer_is_an_error() -> None:
    """JSON-RPC errors come with status 200."""
    error = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32001, "message": "task not found"}}
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=error))
    with pytest.raises(BackendError, match="task not found"):
        await Commander("http://gateway/a2a/x", "k1", "me", transport).get("t1")


async def test_only_a_missing_session_means_that_there_is_no_task() -> None:
    """Any other error could hide a task, and sending again would repeat the incident."""

    def commander(message: str) -> Commander:
        """kagent that answers with an error."""
        error = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": message}}
        transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=error))
        return Commander("http://gateway/a2a/x", "k1", "me", transport)

    assert await commander("get session x: record not found").find("x") is None
    with pytest.raises(BackendError):
        await commander("get session x: connection refused").find("x")
