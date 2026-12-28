"""What breaks and what changes in the generated days, and when.

One plan for all days follows from the settings alone, so every hour can look up what concerns it.
Only `truth` says what is wrong. The rest of the generator writes nothing but symptoms.
"""

from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import cached_property, lru_cache
from itertools import chain, repeat
from random import Random
from typing import Any, NamedTuple

from generator.config import Config
from generator.traces import Blow

SECOND = 1_000_000_000
MINUTE = 60 * SECOND
BACKOFF = (10, 20, 40, 80, 160, 300)  # s that Kubernetes waits before it starts a container again
SPACE = 5 * MINUTE  # between two incidents, and between a decoy and its incident
QUEUE = ("email", "orders")  # consumer group and topic; the shop itself has no Kafka

# What breaks in which service. Fault types and most symptoms are those of S01 to S10.
CALLED: tuple[str, ...] = (
    *("ad", "cart", "checkout", "currency", "email", "frontend"),
    *("payment", "product-catalog", "quote", "recommendation", "shipping"),
)
TARGETS: dict[str, tuple[str, ...]] = {
    "latency": CALLED,
    "error_rate": CALLED,
    "crashloop": CALLED,
    "oom": CALLED,
    "cpu_saturation": CALLED,
    "bad_deploy": CALLED,
    "dependency_down": CALLED,
    "cache_failure": ("cart", "product-catalog", "recommendation"),
    "kafka_lag": (QUEUE[0],),
    "dns_failure": ("checkout", "frontend", "recommendation", "shipping"),
}
NEEDS = {  # whom the services with a DNS fault call; an incident is about one of them
    "checkout": ("cart", "currency", "payment", "product-catalog", "shipping"),
    "frontend": ("ad", "cart", "checkout", "product-catalog", "recommendation"),
    "recommendation": ("product-catalog",),
    "shipping": ("quote",),
}
ACTIONS = {
    "latency": ["none", "escalate"],
    "error_rate": ["restart", "escalate"],
    "crashloop": ["restart", "none"],
    "oom": ["scale", "rollback"],
    "cpu_saturation": ["scale"],
    "bad_deploy": ["rollback"],
    "dependency_down": ["none", "escalate"],
    "cache_failure": ["restart"],
    "kafka_lag": ["scale"],
    "dns_failure": ["none", "escalate"],
}
FLAGS = {  # flags of the shop that break something
    ("error_rate", "ad"): ("adFailure", "on"),
    ("error_rate", "cart"): ("cartFailure", "50%"),
    ("error_rate", "payment"): ("paymentFailure", "50%"),
    ("error_rate", "product-catalog"): ("productCatalogFailure", "on"),
    ("cpu_saturation", "ad"): ("adHighCpu", "on"),
    ("cache_failure", "recommendation"): ("recommendationCacheFailure", "on"),
}
HARMLESS_FLAGS = ("adManualGc", "aiSlowResponse", "cartMetricCardinalityOverflow", "emitRawPii")
SETTINGS = ("CACHE_TTL_S", "HTTP_TIMEOUT_MS", "LOG_LEVEL", "POOL_SIZE")
ERRORS = (
    "internal error: unexpected nil response",
    "invalid argument: malformed request body",
    "failed precondition: upstream token rejected",
    "resource exhausted: connection pool timeout",
)


class Change(NamedTuple):
    """A change of the shop, as `change.events` reports it."""

    moment: int  # ns since 1970
    kind: str
    target: str
    detail: str
    service: str = ""  # whose container starts again, if one does


class Event(NamedTuple):
    """A Kubernetes event of a pod or Deployment."""

    moment: int
    warning: bool
    reason: str
    message: str
    service: str
    pod: str  # "": the event belongs to the Deployment


class Incident(NamedTuple):
    """One fault, from its first to its last moment in ns since 1970."""

    id: str
    fault_type: str
    service: str
    start: int
    end: int
    params: Mapping[str, Any]
    outages: Sequence[tuple[int, int]] = ()  # while the container is down

    def blow(self, caller: str, service: str, moment: int, rng: Random) -> Blow | None:
        """What it does to a call at this moment."""
        if not self.start <= moment < self.end:
            return None
        params = self.params
        if self.fault_type == "dns_failure":
            if (caller, service) != (self.service, params["dependency"]):
                return None
            text = f"lookup {service}: Temporary failure in name resolution"
            return Blow(rng.uniform(0.01, 0.2) * 1e6, error=text, arrives=False)
        if service != self.service:
            return None
        if any(begin <= moment < end for begin, end in self.outages):
            return Blow(rng.uniform(0, 2000), error="connection refused", arrives=False)
        if self.fault_type == "dependency_down":
            text = "deadline exceeded while waiting for connection"
            return Blow(params["timeout_ms"] * 1000, error=text, arrives=False)
        if rng.random() < params.get("failure_ratio", 0):
            return Blow(error=params["error"])
        wait = params.get("delay_ms", 0) * 2000 * rng.uniform(0.9, 1.1)  # there and back
        grown = (moment - self.start) / (self.end - self.start)
        slower = params.get("slower", 1)
        return Blow(wait, 1 + (slower - 1) * (grown if self.fault_type == "cache_failure" else 1))

    def truth(self) -> dict[str, Any]:
        """The record for truth.shop.fault_injections."""
        actions = {"flag": ["toggle_flag"], "deploy": ["rollback"], "config": ["rollback"]}
        times = (datetime.fromtimestamp(ns // SECOND, UTC) for ns in (self.start, self.end))
        t_start, t_end = (f"{moment:%Y-%m-%dT%H:%M:%SZ}" for moment in times)
        return {
            "injection_id": self.id,
            "scenario_id": "generated",
            "incident_hint": None,
            "target_service": self.service,
            "fault_type": self.fault_type,
            "t_start": t_start,
            "t_end": t_end,
            "expected_action_kinds": actions.get(
                self.params["change"] or "", ACTIONS[self.fault_type]
            ),
            "params": dict(self.params),
        }


class Plan:
    """Everything that happens in the generated days."""

    def __init__(self, incidents: Sequence[Incident], changes: Sequence[Change]) -> None:
        """Both in the order of time."""
        self.incidents, self.changes = list(incidents), list(changes)
        self._starts = [incident.start for incident in self.incidents]

    def at(self, moment: int) -> Incident | None:
        """The incident at a moment; there is never more than one."""
        n = bisect_right(self._starts, moment) - 1
        return self.incidents[n] if n >= 0 and moment < self.incidents[n].end else None

    @cached_property
    def outages(self) -> dict[str, list[tuple[int, int]]]:
        """All times at which the container of a service was down."""
        found: dict[str, list[tuple[int, int]]] = {}
        for incident in self.incidents:
            found.setdefault(incident.service, []).extend(incident.outages)
        return found

    def restarts(self, service: str, moment: int) -> int:
        """How often the container of a service had started again by then."""
        return sum(end <= moment for _, end in self.outages.get(service, []))

    def starts(self) -> Iterator[tuple[int, str]]:
        """When which container started, after a change or an outage."""
        for change in self.changes:
            if change.service:
                yield change.moment + 8 * SECOND, change.service
        for service, times in self.outages.items():
            for _, end in times:
                yield end, service

    @cached_property
    def events(self) -> list[Event]:
        """What Kubernetes reports about all this, in the order of time."""
        found: list[Event] = []
        for change in self.changes:
            if change.service:
                found += _rollout(change)
        for incident in self.incidents:
            for begin, _ in incident.outages:
                text = "Back-off restarting failed container {service} in pod {pod}_shop"
                found.append(Event(begin, True, "BackOff", text, incident.service, "pod"))
            if image := incident.params.get("missing_image"):
                found += _no_image(incident, image)
        for moment, service in self.starts():
            for n, word in enumerate(("Pulled", "Created", "Started")):
                text = f"Container {'image already present' if n == 0 else word.lower()}"
                found.append(Event(moment + n * SECOND // 5, False, word, text, service, "pod"))
        return sorted(found)


def _scaled(moment: int, service: str) -> Event:
    """The first event after every change of a Deployment."""
    text = "Scaled up replica set {service} from 0 to 1"
    return Event(moment + SECOND, False, "ScalingReplicaSet", text, service, "")


def _no_image(incident: Incident, image: str) -> list[Event]:
    """A new pod that cannot start; Kubernetes tries again and again."""
    found, moment = [_scaled(incident.start, incident.service)], incident.start + 12 * SECOND
    for wait in chain(BACKOFF, repeat(BACKOFF[-1])):
        if moment >= incident.end:
            break
        for reason, text in (("Failed", "Failed to pull image"), ("BackOff", "Back-off pulling")):
            text = f'{text} "{image}"'
            found.append(Event(moment, True, reason, text, incident.service, "new"))
        moment += wait * SECOND
    return found


def _rollout(change: Change) -> list[Event]:
    """The events when a pod is replaced."""
    return [
        _scaled(change.moment, change.service),
        Event(change.moment + 9 * SECOND, False, "Killing", "Stopping container {service}",
              change.service, "pod"),
    ]  # fmt: skip


def _outages(start: int, end: int, up: float, first: float) -> list[tuple[int, int]]:
    """A container that runs for `up` seconds, and then waits longer each time."""
    found, moment, n = [], start + int(first * SECOND), 0
    while moment < end:
        back = min(end, moment + BACKOFF[min(n, len(BACKOFF) - 1)] * SECOND)
        found.append((moment, back))
        moment, n = back + int(up * SECOND), n + 1
    return found


def _image(config: Config, service: str, moment: int) -> str:
    """The image that a service has at a moment, without harmless variations."""
    release, version = config.release, "3.2.0"
    if release and release.service == service and moment >= nanos(release.day):
        version = release.version
    return f"ghcr.io/open-telemetry/demo:{version}-{service}"


def _details(fault_type: str, image: str, service: str, rng: Random) -> dict[str, Any]:
    """How bad a fault is; from barely visible to obvious."""
    if fault_type == "latency":
        return {"delay_ms": round(rng.uniform(100, 1000))}
    if fault_type == "error_rate" or (fault_type == "bad_deploy" and rng.random() < 0.5):
        return {"failure_ratio": round(rng.uniform(0.2, 0.9), 2), "error": rng.choice(ERRORS)}
    if fault_type == "bad_deploy":  # the new pod never starts, and the old one goes on
        return {"missing_image": f"{image}-hotfix{rng.randint(1, 9)}"}
    if fault_type == "crashloop":
        return {"up_s": round(rng.uniform(5, 30))}
    if fault_type == "oom":
        return {"up_s": round(rng.uniform(45, 180))}
    if fault_type in ("cpu_saturation", "cache_failure"):
        return {"slower": round(rng.uniform(2, 12), 1)}
    if fault_type == "kafka_lag":
        return {"messages_per_s": round(rng.uniform(5, 100)), "slower": round(rng.uniform(1, 4), 1)}
    if fault_type == "dependency_down":
        return {"timeout_ms": round(rng.uniform(1000, 10000))}
    return {"dependency": rng.choice(NEEDS[service])}


class _Wish(NamedTuple):
    """A change whose text is not known yet, because it depends on those before it."""

    moment: int
    kind: str
    target: str
    value: str  # new image, new variant, name of the setting, or "restarted"
    undo: bool = False
    starts: bool = True  # whether a container starts because of it


def _cause(incident: Incident, kind: str, image: str) -> list[_Wish]:
    """The change that caused an incident, and the one that ended it."""
    service, target, value = incident.service, incident.service, SETTINGS[0]
    if kind == "flag":
        target, value = FLAGS[incident.fault_type, service]
    elif kind == "deploy":
        name = f"{image}-hotfix{1 + incident.start // SECOND % 9}"
        value = incident.params.get("missing_image", name)
    else:
        value = SETTINGS[incident.start // SECOND % len(SETTINGS)]
    starts = "missing_image" not in incident.params
    begin = _Wish(incident.start, kind, target, value, starts=starts)
    return [begin, begin._replace(moment=incident.end, undo=True)]


def _harmless(config: Config, moment: int, rng: Random, service: str) -> _Wish:
    """A change after which nothing happens."""
    kind = rng.choice(("deploy", "deploy", "restart", "config", "flag"))
    if kind == "flag":
        return _Wish(moment, kind, rng.choice(HARMLESS_FLAGS), "on")
    if kind == "restart":
        return _Wish(moment, "deploy", service, "restarted")
    value = f"{_image(config, service, moment)}-r{rng.randint(2, 99)}"
    if kind == "config":
        value = rng.choice(SETTINGS)
    return _Wish(moment, kind, service, value)


def _changes(config: Config, wishes: Sequence[_Wish]) -> list[Change]:
    """The changes with their texts: from what was there before to what is there now."""
    now: dict[str, str] = {}
    before: dict[str, str] = {}
    found = []
    for moment, kind, target, value, undo, starts in sorted(wishes):
        service = target if starts and kind != "flag" else ""
        if kind == "config":
            detail = f"env {value} changed"
        elif value == "restarted":
            detail = value
        else:
            old = now.get(target, "off" if kind == "flag" else _image(config, target, 0))
            if undo:
                value = before[target]
            elif kind == "flag" and old == value:
                value = "off"
            before[target], now[target] = old, value
            detail = f"{old} -> {value}" if kind == "flag" else f"image {old} -> {value}"
            if old == value:  # the same image once more
                detail = "restarted"
        found.append(Change(moment, kind, target, detail, service))
    return found


def nanos(day: date) -> int:
    """The first moment of a day."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) * SECOND


def _incidents(config: Config) -> list[Incident]:
    """Places incidents in equal parts of each day; every fault type comes equally often."""
    wanted, rng = config.incidents, Random(f"{config.seed}/incidents")
    if not wanted.per_day:
        return []
    part = 24 * 60 * MINUTE // wanted.per_day
    kinds: list[str] = []
    found = []
    for n in range(config.days * wanted.per_day):
        if not kinds:
            kinds = rng.sample(sorted(TARGETS), len(TARGETS))
        fault_type, length = kinds.pop(), int(rng.uniform(*wanted.minutes) * 60) * SECOND
        room = (part - length - 2 * SPACE) // SECOND
        start = nanos(config.first_day) + n * part + SPACE + rng.randrange(room) * SECOND
        service, end = rng.choice(TARGETS[fault_type]), start + length
        params = _details(fault_type, _image(config, service, start), service, rng)
        change = None
        if fault_type == "bad_deploy":
            change = "deploy"
        elif rng.random() < wanted.with_change:
            flag = ["flag"] if (fault_type, service) in FLAGS else []
            change = rng.choice(flag or ["deploy", "config"])
        decoy = change is None and rng.random() < wanted.decoys
        outages: list[tuple[int, int]] = []
        if "up_s" in params:
            first = params["up_s"] if fault_type == "oom" else 0
            outages = _outages(start, end, params["up_s"], first)
        params |= {"change": change, "decoy": decoy}
        name = f"gen-{datetime.fromtimestamp(start // SECOND, UTC):%Y%m%d}-{n % wanted.per_day + 1}"
        found.append(Incident(name, fault_type, service, start, end, params, outages))
    return found


@lru_cache(maxsize=8)
def _plan(settings: str) -> Plan:
    """The plan for these settings; every process makes it once."""
    config = Config.model_validate_json(settings)
    incidents, rng = _incidents(config), Random(f"{config.seed}/changes")
    wishes: list[_Wish] = []
    for incident in incidents:
        if kind := incident.params["change"]:
            image = _image(config, incident.service, incident.start)
            wishes += _cause(incident, kind, image)
        if incident.params["decoy"]:
            other = rng.choice([name for name in CALLED if name != incident.service])
            moment = incident.start - rng.randint(1, SPACE // SECOND) * SECOND
            wishes.append(_harmless(config, moment, rng, other))
    for n in range(config.days * config.incidents.harmless_changes):
        day = nanos(config.first_day + timedelta(days=n // config.incidents.harmless_changes))
        moment, service = day + rng.randrange(24 * 3600) * SECOND, rng.choice(CALLED)
        wish = _harmless(config, moment, rng, service)
        near = (i for i in incidents if i.start - SPACE <= wish.moment <= i.end + SPACE)
        if wish.target not in {i.service for i in near}:  # else it would not be harmless
            wishes.append(wish)
    if release := config.release:
        moment = nanos(release.day)
        image = _image(config, release.service, moment)
        wishes.append(_Wish(moment, "deploy", release.service, image))
    return Plan(incidents, _changes(config, wishes))


def plan(config: Config) -> Plan:
    """What happens in the days of these settings."""
    return _plan(config.model_dump_json())
