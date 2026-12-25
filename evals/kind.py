"""The world of the eval harness: the kind cluster, through kubectl and port-forwards."""

import asyncio
import base64
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import psycopg

from evals import a2a
from evals.approver import Stored
from evals.models import Suspect, Truth
from evals.runner import OPEN, Event, Incident
from evals.trail import Answer, answers
from llm.client import Settings
from services.common.prometheus import Prometheus
from services.opsdata_mcp.backends.changes import changed_at, variants
from services.opsdata_mcp.backends.prometheus import PrometheusHealth
from target.injector import CONTEXT, SHOP, KindCluster, TruthStore, inject, load_scenario, stop

KUBECTL = ["kubectl", "--context", CONTEXT]
COMMANDER = "incident-commander"
SESSION_USER = "admin@kagent.dev"  # alert-bridge opens the sessions as this user
RESTARTED = "kubectl.kubernetes.io/restartedAt"

FAULT_SECONDS = 3600  # only a limit; the harness ends the fault earlier
PREPARE_LIMIT = timedelta(minutes=40)
CALM = "150s"  # alert-bridge joins alerts that are less than 2 minutes apart (L15)
OLD_CHANGE = timedelta(minutes=13)  # rca-agent looks 15 minutes back, 2 minutes after the start
WINDOW = "5m"  # of get_service_health, as in the prompt of the agents

ORDERS = (
    'sum(increase(traces_spanmetrics_calls_total{{service="checkout",'
    'span_name=~".*PlaceOrder",span_kind="SPAN_KIND_SERVER"{more}}}[2m]))'
)
ALERTS = f'count_over_time(ALERTS{{alertname=~"Shop.+",alertstate="firing"}}[{CALM}])'
TOKENS = 'sum(agentgateway_gen_ai_client_token_usage_sum{client="kagent"})'
BACKENDS = {
    "kagent-controller": ("kagent", 8083),
    "alert-bridge": ("opspilot", 8000),
    "kps-prometheus": ("observability", 9090),
    "kps-alertmanager": ("observability", 9093),
    "postgres": ("postgres", 5432),
}


def kubectl(namespace: str, *args: str, stdin: str | None = None) -> str:
    """Output of a kubectl command."""
    command = [*KUBECTL, "-n", namespace, *args]
    result = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def http(url: str, headers: Mapping[str, str] | None = None) -> Any:
    """Decoded answer of a GET request."""
    request = urllib.request.Request(url, headers=dict(headers or {}))
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


class Forwards:
    """Port-forwards that are opened when needed, and again when they break."""

    def __init__(self) -> None:
        """Nothing is open yet."""
        self._open: dict[str, tuple[subprocess.Popen[str], str]] = {}

    def address(self, service: str) -> str:
        """Local host and port of a service."""
        process, address = self._open.get(service, (None, ""))
        if process is None or process.poll() is not None:
            namespace, port = BACKENDS[service]
            command = [*KUBECTL, "-n", namespace, "port-forward", f"svc/{service}", f":{port}"]
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
            assert process.stdout is not None
            line = process.stdout.readline()
            match = re.search(r"127\.0\.0\.1:\d+", line)
            if match is None:
                process.terminate()
                raise ConnectionError(f"no port-forward to {service}: {line.strip()}")
            address = match[0]
            self._open[service] = process, address
        return address

    def close(self, service: str) -> None:
        """End one port-forward."""
        if service in self._open:
            process, _ = self._open.pop(service)
            process.terminate()
            process.wait()

    def close_all(self) -> None:
        """End all of them."""
        for service in list(self._open):
            self.close(service)

    def use[T](self, service: str, action: Callable[[str], T]) -> T:
        """Do something that may be repeated; a broken connection is opened again."""
        for wait in (1, 5, 15):
            try:
                return action(self.address(service))
            except urllib.error.HTTPError:
                raise  # the service itself answered
            except (OSError, psycopg.OperationalError):
                self.close(service)
                time.sleep(wait)
        return action(self.address(service))


def differences(saved: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """The saved state of everything in the shop that is different now. Restarts do not count."""

    def settings(deployment: dict[str, Any]) -> dict[str, Any]:
        """A Deployment without the mark of a restart."""
        found: dict[str, Any] = json.loads(json.dumps(deployment))
        metadata = found["template"].get("metadata", {})
        notes = {k: v for k, v in metadata.get("annotations", {}).items() if k != RESTARTED}
        found["template"]["metadata"] = metadata | {"annotations": notes}
        return found

    return {
        "deployments": {
            name: old
            for name, old in saved["deployments"].items()
            if name in current["deployments"]
            and settings(old) != settings(current["deployments"][name])
        },
        "flags": {
            name: variant
            for name, variant in saved["flags"].items()
            if current["flags"].get(name) != variant
        },
    }


class Kind:
    """The real World of evals/runner.py."""

    def __init__(self, directory: Path) -> None:
        """Remember how the shop looks now, or how it looked when this eval began."""
        self._forwards, self._cluster, self._truth = Forwards(), KindCluster(), TruthStore()
        path = directory / "shop.json"
        if not path.exists():
            shop = self._shop()
            if switched := [name for name, variant in shop["flags"].items() if variant != "off"]:
                raise RuntimeError(f"the shop is not healthy: flags {switched} are not off")
            path.write_text(json.dumps(shop))
        self._saved = json.loads(path.read_text())

    def __enter__(self) -> Self:
        """Use as a context manager, so that no port-forward stays."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        """Close the connections."""
        self._forwards.close_all()

    def now(self) -> datetime:
        """The time."""
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        """Wait."""
        time.sleep(seconds)

    def _get(self, service: str, path: str, headers: Mapping[str, str] | None = None) -> Any:
        """Ask a backend."""
        return self._forwards.use(service, lambda at: http(f"http://{at}{path}", headers))

    def _query(self, promql: str) -> list[Any]:
        """Result of an instant query."""
        query = urllib.parse.urlencode({"query": promql})
        found: list[Any] = self._get("kps-prometheus", f"/api/v1/query?{query}")["data"]["result"]
        return found

    def _value(self, promql: str) -> float | None:
        """Value of a query with one series."""
        found = self._query(promql)
        return float(found[0]["value"][1]) if found else None

    def _objects(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The Deployments of the shop and its flags."""
        output = ("-o", "json", "--show-managed-fields")  # they tell when something was changed
        deployments = json.loads(kubectl(SHOP, "get", "deployments", *output))["items"]
        flags = json.loads(kubectl(SHOP, "get", "configmap", "flagd-config", *output))
        return deployments, flags

    def _shop(self) -> dict[str, Any]:
        """What agents can change."""
        deployments, flags = self._objects()
        return {
            "deployments": {
                item["metadata"]["name"]: {
                    "replicas": item["spec"]["replicas"],
                    "template": item["spec"]["template"],
                }
                for item in deployments
            },
            "flags": variants(flags),
        }

    def restore(self) -> None:
        """Put back what differs from the start of the eval."""
        found = differences(self._saved, self._shop())
        for name, old in found["deployments"].items():
            patch = [
                {"op": "replace", "path": "/spec/replicas", "value": old["replicas"]},
                {"op": "replace", "path": "/spec/template", "value": old["template"]},
            ]
            command = ("patch", "deployment", name, "--type=json", "--patch-file=/dev/stdin")
            kubectl(SHOP, *command, stdin=json.dumps(patch))
            self._cluster.wait_rollout(name)
        for name, variant in found["flags"].items():
            self._cluster.set_flag(name, variant)

    def _problems(self) -> list[str]:
        """Why the next fault cannot start yet."""
        found = []
        deployments, flags = self._objects()
        for item in deployments:
            if item["status"].get("availableReplicas", 0) != item["spec"]["replicas"]:
                found.append(f"{item['metadata']['name']} is not ready")
        newest = max(changed_at(item, None, self.now()) for item in [*deployments, flags])
        if self.now() - datetime.fromisoformat(newest) < OLD_CHANGE:
            found.append(f"the shop was changed at {newest}")
        if self._query(ALERTS):
            found.append("alerts were firing")
        if any(incident.state in OPEN for incident in self.incidents()):
            found.append("an incident is open")
        orders = self._value(ORDERS.format(more="")) or 0
        failed = self._value(ORDERS.format(more=',status_code="STATUS_CODE_ERROR"')) or 0
        if orders < 5 or failed >= 1:
            found.append(f"{orders:.0f} orders in 2 minutes, {failed:.0f} failed")
        if away := self.model_problem():
            found.append(f"the model does not answer: {away}")
        return found

    def prepare(self) -> None:
        """Wait until the shop is as it was and nothing of the last run can be seen."""
        self._truth.check_idle()
        self.restore()
        alerts = self._get("kps-alertmanager", "/api/v2/silences")
        if any(silence["status"]["state"] == "active" for silence in alerts):
            raise RuntimeError("alerts are silenced, see docs/alert-bridge.md")
        deadline, shown = self.now() + PREPARE_LIMIT, ""
        while problems := self._problems():
            if self.now() > deadline:
                raise TimeoutError(f"the shop does not calm down: {'; '.join(problems)}")
            if (text := "; ".join(problems)) != shown:
                print(f"  waiting: {text}", flush=True)
                shown = text
            time.sleep(15)

    def inject(self, scenario_id: str, observe: Callable[[], None]) -> Truth:
        """Keep the fault while `observe` runs; the truth goes to data/truth/ as always."""
        scenario = load_scenario(scenario_id)
        try:
            inject(scenario, FAULT_SECONDS, self._cluster, self._truth, sleep=lambda _: observe())
        except Exception:
            stop(self._cluster, self._truth)  # once more, in case the cleanup itself failed
            raise
        return Truth.model_validate_json(self._truth.records.read_text().splitlines()[-1])

    def incidents(self) -> list[Incident]:
        """Incidents of alert-bridge, newest first."""
        return [Incident.model_validate(i) for i in self._get("alert-bridge", "/incidents")]

    def health(self) -> list[Suspect]:
        """What get_service_health says about every service, the most unusual first."""

        async def ask(address: str) -> list[Suspect]:
            """One service after the other, to be gentle with Prometheus."""
            prometheus = Prometheus(f"http://{address}", SHOP)
            backend, found = PrometheusHealth(prometheus), []
            for service in await prometheus.services():
                health = await backend.get_service_health(service, WINDOW)
                signal = health.anomaly_signal
                found.append(Suspect(service=service, score=health.anomaly_score, signal=signal))
            return sorted(found, key=lambda suspect: (-suspect.score, suspect.service))

        return self._forwards.use("kps-prometheus", lambda address: asyncio.run(ask(address)))

    def task(self, task_id: str) -> dict[str, Any]:
        """A task of the commander."""

        def get(address: str) -> dict[str, Any]:
            """Ask kagent."""
            url = f"http://{address}"
            return a2a.call(url, COMMANDER, "tasks/get", {"id": task_id}, SESSION_USER)

        return self._forwards.use("kagent-controller", get)

    def decide(self, task: dict[str, Any], approve: bool) -> dict[str, Any]:
        """Approve or reject. The answer comes when the agents are done, so it takes minutes."""
        url = f"http://{self._forwards.address('kagent-controller')}"
        decision = "approve" if approve else "reject"
        try:
            return a2a.decide(url, COMMANDER, task, decision, SESSION_USER)
        except urllib.error.HTTPError:
            raise
        except OSError as err:  # never repeat a decision: look what became of it
            print(f"  lost the connection after the decision: {err}", flush=True)
            deadline = time.monotonic() + a2a.TIMEOUT
            while (found := self.task(task["id"]))["status"]["state"] in ("working", "submitted"):
                if time.monotonic() > deadline:
                    raise TimeoutError("the agents did not finish after the decision") from err
                time.sleep(5)
            return found

    def _rows(self, query: str, *values: Any) -> list[tuple[Any, ...]]:
        """Read from the database of action-mcp."""
        secret = json.loads(kubectl("opspilot", "get", "secret", "action-mcp-database", "-o=json"))
        url = base64.b64decode(secret["data"]["url"]).decode()

        def read(address: str) -> list[tuple[Any, ...]]:
            """Use the port-forward instead of the name in the cluster."""
            with psycopg.connect(re.sub(r"@[^/]+/", f"@{address}/", url)) as database:
                database.read_only = True
                return database.execute(query.encode(), values).fetchall()

        return self._forwards.use("postgres", read)

    def stored(self, proposal_id: str) -> Stored | None:
        """A proposal in the database of action-mcp."""
        query = "SELECT incident_id, action, risk, diff FROM proposals WHERE id = %s"
        names = ("incident_id", "action", "risk", "diff")
        rows = self._rows(query, proposal_id)
        return Stored(**dict(zip(names, rows[0], strict=True))) if rows else None

    def events(self, since: datetime) -> list[Event]:
        """What action-mcp has logged."""
        query = "SELECT ts, tool, outcome, detail FROM events WHERE ts >= %s ORDER BY ts"
        return [Event(*row) for row in self._rows(query, since)]

    def answers(self, context_id: str) -> list[Answer]:
        """What the agents told the commander."""
        path = f"/api/sessions/{context_id}"
        session = self._get("kagent-controller", path, {"X-User-Id": SESSION_USER})
        return answers(session["data"]["events"] or [])

    def tokens(self) -> int | None:
        """Tokens of all agents, counted by the gateway."""
        value = self._value(TOKENS)
        return None if value is None else round(value)

    def model_problem(self) -> str:
        """Why the model does not answer; empty if it does."""
        settings = Settings()
        key = settings.api_key.get_secret_value()
        try:
            url = f"{settings.base_url.rstrip('/')}/models"
            http(url, {"Authorization": f"Bearer {key}"})
        except (OSError, ValueError) as err:
            return str(err)
        return ""
