"""alert-bridge with real Postgres and kagent (stub agent), and as it is deployed.

test_incident.py has a real fault with the real agents.
"""

import base64
import re
import sys
import time
import urllib.error
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from services.alert_bridge.commander import Commander, Task
from services.alert_bridge.dispatcher import Dispatcher
from services.alert_bridge.grouping import Alert
from services.alert_bridge.store import PostgresStore, Record
from services.common.http import BackendError
from tests.integration.support import eventually, gateway_key, http, kubectl_json, port_forward

pytestmark = pytest.mark.integration

START = datetime.now(UTC)  # set anew for each test
CALLS = {("checkout", "payment"), ("frontend", "checkout")}
AT_ONCE = timedelta(0)


@pytest.fixture(autouse=True)
def start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four minutes ago, counted from the test itself, however long the ones before it took."""
    now = datetime.now(UTC).replace(microsecond=0)
    monkeypatch.setattr(sys.modules[__name__], "START", now - timedelta(minutes=4))


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward Postgres, kagent, the gateway and Alertmanager."""
    with (
        port_forward("postgres", {"postgres": 5432}) as postgres,
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
        port_forward("agentgateway", {"gateway": 8080}) as gateway,
        port_forward("observability", {"kps-alertmanager": 9093}) as alertmanager,
    ):
        yield postgres | kagent | gateway | alertmanager


@pytest.fixture
async def database(urls: dict[str, str]) -> AsyncIterator[str]:
    """An empty schema in the database of alert-bridge; the real tables are not touched."""
    secret = kubectl_json("opspilot", "get", "secret", "alert-bridge-database")["data"]["url"]
    address = urls["postgres"].removeprefix("http://")
    url = re.sub(r"@[^/]+/", f"@{address}/", base64.b64decode(secret).decode())
    schema = f"test_{uuid.uuid4().hex[:8]}"
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as db:
        await db.execute(f"CREATE SCHEMA {schema}".encode())
        yield f"{url}&options=-csearch_path%3D{schema}"
        await db.execute(f"DROP SCHEMA {schema} CASCADE".encode())


def stub_agent(urls: dict[str, str]) -> Commander:
    """The same A2A server with an agent that needs no GPU."""
    url = f"{urls['kagent-controller']}/api/a2a/kagent/stub-smoke"
    return Commander(url, "unused", "integration-test")


def alert(service: str, start: float = 0, end: float | None = None) -> Alert:
    """An alert that fires from `start` to `end`, in seconds."""
    ends_at = None if end is None else START + timedelta(seconds=end)
    starts_at = START + timedelta(seconds=start)
    return Alert("ShopRequestErrors", service, "critical", f"{service} fails", starts_at, ends_at)


async def only(store: PostgresStore) -> Record:
    """The one incident there is."""
    [record] = await store.recent()
    return record


async def test_repeats_restarts_and_late_alerts_stay_one_incident(database: str) -> None:
    """Every message meets a new process: all that is known is in Postgres."""
    messages = [
        [alert("payment")],
        [alert("payment"), alert("checkout", 30)],
        [alert("payment", 0, 200), alert("checkout", 30)],
        [alert("payment"), alert("frontend", 60)],  # an old message, too late
        [alert("payment", 260)],  # came back within 2 minutes
    ]
    opened = [await PostgresStore(database).receive(message, CALLS) for message in messages]
    record = await only(PostgresStore(database))
    assert opened == [[record.id], [], [], [], []]
    assert re.fullmatch(r"inc-\d{8}-0001", record.id)
    assert [a.service for a in record.alerts] == ["payment", "checkout", "frontend", "payment"]
    assert record.alerts[0].ends_at == START + timedelta(seconds=200)


async def test_an_alert_that_was_over_long_ago_opens_nothing(database: str) -> None:
    """Prometheus repeats ended alerts for a while; the bridge may have been down before."""
    store = PostgresStore(database)
    assert await store.receive([alert("payment", 0, 60)], CALLS) == []  # over for 3 minutes
    [opened] = await store.receive([alert("payment", 0, 200)], CALLS)  # over for 40 seconds
    await store.receive([alert("checkout", 0, 60), alert("checkout", 10)], CALLS)
    record = await only(store)
    assert (record.id, len(record.alerts)) == (opened, 2)


async def test_two_faults_are_two_incidents_until_an_alert_links_them(database: str) -> None:
    """payment and frontend do not call each other, but checkout is between them."""
    store = PostgresStore(database, quiet=AT_ONCE)
    assert len(await store.receive([alert("payment"), alert("frontend")], CALLS)) == 2
    assert await store.receive([alert("checkout", 10)], CALLS) == []
    assert len((await only(store)).alerts) == 3
    assert (claimed := await store.claim()) and claimed.id.endswith("-0001")
    assert await store.claim() is None


async def test_an_incident_that_was_claimed_is_not_merged_away(database: str) -> None:
    """The commander may already know it."""
    store = PostgresStore(database, quiet=AT_ONCE)
    await store.receive([alert("frontend")], CALLS)
    assert (sent := await store.claim())
    await store.receive([alert("payment")], CALLS)
    await store.receive([alert("checkout", 10)], CALLS)
    record = await only(store)
    assert (record.id, record.state, len(record.alerts)) == (sent.id, "sending", 3)


async def test_an_incident_waits_for_more_alerts_but_not_forever(database: str) -> None:
    """45 seconds without a new alert, or 2 minutes in total."""
    await PostgresStore(database).receive([alert("payment")], CALLS)
    hour = timedelta(hours=1)
    assert await PostgresStore(database).claim() is None
    assert await PostgresStore(database, quiet=hour, window=hour).claim() is None
    assert await PostgresStore(database, quiet=hour, window=AT_ONCE).claim()


@dataclass
class Dying:
    """The commander, seen by a process that dies right after a call reached kagent."""

    real: Commander

    async def find(self, context: str) -> Task | None:
        """As it is."""
        return await self.real.find(context)

    async def start(self, context: str, text: str) -> Task:
        """The task starts, but nobody writes it down."""
        await self.real.start(context, text)
        raise BackendError("killed")

    async def get(self, task: str) -> Task:
        """As it is."""
        return await self.real.get(task)


async def test_a_crash_while_sending_neither_loses_nor_repeats(
    urls: dict[str, str], database: str
) -> None:
    """The worst moment: kagent has the task, the store does not know it."""
    await PostgresStore(database).receive([alert("payment")], CALLS)
    store = PostgresStore(database, quiet=AT_ONCE)
    with pytest.raises(BackendError, match="killed"):
        await Dispatcher(store, Dying(stub_agent(urls))).step()
    assert (await only(store)).state == "sending"

    kagent, after = stub_agent(urls), PostgresStore(database)
    for _ in range(20):
        await Dispatcher(after, kagent).step()
        record = await only(after)
        if record.state == "completed":
            break
        time.sleep(1)
    assert record.state == "completed"
    url = f"{urls['kagent-controller']}/api/sessions/{record.context_id}/tasks"
    tasks = http(url, headers={"X-User-Id": "integration-test"})["data"]
    assert [task["id"] for task in tasks] == [record.task_id]
    assert f"Incident {record.id}" in str(tasks[0]["history"][0])


def test_only_alert_bridge_reaches_the_commander(urls: dict[str, str]) -> None:
    """Asking for an unknown task starts nothing. Other agents and paths have no route."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"id": "none"}}

    def status(client: str, path: str) -> int:
        """HTTP status for a client."""
        headers = {"Authorization": f"Bearer {gateway_key(client)}"}
        try:
            http(f"{urls['gateway']}{path}", body, headers)
        except urllib.error.HTTPError as err:
            return err.code
        return 200

    commander = "/a2a/incident-commander/"
    assert eventually(lambda: status("alert-bridge", commander) == 200)
    assert {status(c, commander) for c in ("kagent", "remediation-agent", "test")} == {403}
    assert status("alert-bridge", "/a2a/remediation-agent/") == 503
    assert status("alert-bridge", "/a2a/incident-commander/../../../agents") != 200


def test_alertmanager_has_the_route(urls: dict[str, str]) -> None:
    """The operator took the object over, with the namespace added."""
    config = http(f"{urls['kps-alertmanager']}/api/v2/status")["config"]["original"]
    assert "http://alert-bridge.opspilot:8000/alerts" in config or "url: <secret>" in config
    assert 'alertname=~"Shop.+"' in config and 'namespace="shop"' in config
