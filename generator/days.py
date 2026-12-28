"""What the commands do: learn from the shop, make days, store the truth, check it all."""

import json
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from functools import cache, partial
from pathlib import Path
from typing import NamedTuple

from generator import defects
from generator.config import load_config
from generator.incidents import MINUTE, Incident, nanos, plan
from generator.kafka import messages
from generator.profile import Message, Profile, Service, calls, measure, summary
from generator.storage import Bucket, Folder, Store, pack, unpack
from generator.telemetry import generate_hour
from lakehouse.trino import connect
from target import truth_sync

PROFILE = Path(__file__).with_name("profile.json.gz")
LIMIT = 0.10  # of P2-03: how far rates and latencies may be off
TOPICS = ("otel.spans", "otel.logs", "otel.metrics", "k8s.events", "change.events")
Slot = tuple[date, int]


@cache
def _profile() -> Profile:
    """The measured shop; every process reads it once."""
    return Profile.load(PROFILE)


@cache
def _store(place: tuple[str, ...]) -> Store:
    """A folder for one name, a bucket for address and key."""
    return Folder(*place) if len(place) == 1 else Bucket(*place)


def file_name(topic: str, day: date, hour: int) -> str:
    """Name of the file with one hour of a topic."""
    return f"{topic}/day={day.isoformat()}/hour={hour:02d}.jsonl.gz"


def late_name(day: date, hour: int) -> str:
    """Name of the file with the spans of this hour that arrive in the next one."""
    after = datetime(day.year, day.month, day.day, hour) + timedelta(hours=1)
    return file_name("otel.spans", after.date(), after.hour).replace(
        ".jsonl", f".from-{hour:02d}.jsonl"
    )


def make_hour(place: tuple[str, ...], size: str, slot: Slot) -> Counter[str]:
    """Make and store one hour; returns bytes and lines per topic and the number of defects."""
    day, hour = slot
    config, done = load_config(), Counter[str]()
    made = generate_hour(_profile(), config, config.sizes[size], day, hour)
    files = [(topic, file_name(topic, *slot), lines) for topic, lines in made.lines.items()]
    files.append(("otel.spans", late_name(*slot), made.late))
    files.append(("", file_name("defects", *slot), [json.dumps(made.defects, sort_keys=True)]))
    for topic, name, lines in files:
        content = pack(lines)
        _store(place).write(name, content)
        done.update({topic: len(content), f"{topic} lines": len(lines)})
    return done


def run(place: tuple[str, ...], size: str, days: Sequence[date], workers: int) -> None:
    """Make all hours of some days, several at a time."""
    begin, total = time.monotonic(), Counter[str]()
    slots = [(day, hour) for day in days for hour in range(24)]
    with ProcessPoolExecutor(workers) as pool:
        for done in pool.map(partial(make_hour, place, size), slots):
            total.update(done)
    for topic in TOPICS:
        per_day = total[topic] / len(days) / 1e6
        print(f"{topic:13} {total[f'{topic} lines']:>9} lines {per_day:7.2f} MB per day")
    every = sum(total[topic] for topic in TOPICS)
    print(f"{len(days)} days: {every / 1e9:.2f} GB in {time.monotonic() - begin:.0f} s")


def incidents(days: Sequence[date]) -> list[Incident]:
    """What breaks in these days."""
    begin, end = nanos(days[0]), nanos(days[-1] + timedelta(days=1))
    return [i for i in plan(load_config()).incidents if begin <= i.start < end]


def tell(days: Sequence[date]) -> None:
    """Replace the generated truth of these days in the lakehouse."""
    records = [incident.truth() for incident in incidents(days)]
    with connect() as sql:
        truth_sync.replace(sql, records, "gen-", days[0], days[-1] + timedelta(days=1))
    changed = sum(record["params"]["change"] is not None for record in records)
    print(f"{len(records)} incidents, {changed} of them after a change of the broken service")


def compare(real: dict[str, Service], made: dict[str, Service], share: float) -> list[str]:
    """A table of both, with `!` where a number is off by more than the limit."""
    rows = [f"{'':17}{'calls/min':>19}{'p50 ms':>21}{'p99 ms':>21}"]
    for name, shop in real.items():
        row = f"{name:17}"
        ours = made.get(name) or Service(per_minute=0, p50_ms=0, p99_ms=0)
        for expected, found in (
            (shop.per_minute, ours.per_minute / share),
            (shop.p50_ms, ours.p50_ms),
            (shop.p99_ms, ours.p99_ms),
        ):
            mark = "!" if abs(found / expected - 1) > LIMIT else " "
            row += f"{expected:9.2f} {found:9.2f}{mark}"
        rows.append(row)
    return rows


class Read(NamedTuple):
    """What the files of one hour tell."""

    lengths: dict[str, list[float]]  # duration of the calls per service, without incidents
    made: Counter[str]
    found: Counter[str]


def _begin(message: Message) -> int:
    """Start of the first span of a message."""
    return int(message["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["startTimeUnixNano"])


def read_hour(place: tuple[str, ...], slot: Slot) -> Read:
    """Read one stored hour again, with its spans that came later."""
    names = [file_name("otel.spans", *slot), late_name(*slot)]
    names += [file_name("otel.logs", *slot), file_name("defects", *slot)]
    spans, late, logs, [made] = (
        [json.loads(line) for line in unpack(_store(place).read(name))] for name in names
    )
    found, happened = defects.measure(spans, late, logs), plan(load_config())
    single = (m for m in defects.once([*spans, *late]) if happened.at(_begin(m)) is None)
    return Read(calls(single), Counter(made), found)


def calm(day: date, hour: int) -> float:
    """Share of an hour without an incident."""
    begin = nanos(day) + hour * 60 * MINUTE
    end = begin + 60 * MINUTE
    broken = sum(
        max(0, min(end, i.end) - max(begin, i.start)) for i in plan(load_config()).incidents
    )
    return 1 - broken / (end - begin)


def check(place: tuple[str, ...], size: str, days: Sequence[date], workers: int) -> int:
    """Compare stored days with the measured shop and the settings; exit 1 if something is off."""
    config, made, seen = load_config(), Counter[str](), Counter[str]()
    release = config.release
    slots = [(day, hour) for day in days for hour in range(24)]
    old: dict[str, list[float]] = {}
    new: dict[str, list[float]] = {}
    with ProcessPoolExecutor(workers) as pool:
        for (day, _), hour in zip(slots, pool.map(partial(read_hour, place), slots), strict=True):
            made.update(hour.made)
            seen.update(hour.found)
            for service, lengths in hour.lengths.items():
                since = new if release and day >= release.day else old
                since.setdefault(service, []).extend(lengths)
    print(table := defects.report(config, days, made, seen))
    if old:  # a release changes what is normal, so only the days before it are compared
        quiet = [
            (calm(*slot), config.load(*slot))
            for slot in slots
            if not release or slot[0] < release.day
        ]
        hours = sum(share for share, _ in quiet)
        share = config.sizes[size].scale * sum(a * b for a, b in quiet) / hours
        rows = compare(_profile().services, summary(old, hours * 60), share)
        print(f"\n{len(quiet) // 24} days without incidents, {share:.3f} of the shop's traffic")
        print("in each pair the shop is left, the generated days are right")
        print("\n".join(rows))
        table += "".join(rows)
    if release and new:
        both = [summary(side, 1).get(release.service) for side in (old, new)]
        texts = [f"{side.p50_ms:.2f}" if side else "?" for side in both]
        print(f"\n{release.service} {release.version}: p50 {' -> '.join(texts)} ms", end="")
        print(f" since {release.day}")
    return 1 if "!" in table else 0


def learn(minutes: int, until: datetime) -> None:
    """Measure whole minutes of the running shop and replace the profile."""
    end = until.replace(second=0, microsecond=0)
    start, margin = end - timedelta(minutes=minutes), timedelta(minutes=1)
    # a minute more on both sides: parts of a trace arrive one after the other
    spans, logs, metrics = (
        messages(topic, start - margin, end + margin)
        for topic in ("otel.spans", "otel.logs", "otel.metrics")
    )
    found = measure(spans, logs, metrics, start, minutes)
    found.save(PROFILE)
    traces = sum(group.per_minute for group in found.groups) * minutes
    print(f"{minutes} minutes from {start:%Y-%m-%d %H:%M} UTC: {traces:.0f} traces of ", end="")
    print(f"{len(found.groups)} kinds, {len(found.services)} services -> {PROFILE.name}")
