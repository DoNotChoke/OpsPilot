"""What the commands do: learn from the shop, make days, compare them with it."""

import json
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from functools import cache, partial
from pathlib import Path

from generator.config import load_config
from generator.kafka import messages
from generator.profile import Profile, Service, calls, measure, summary
from generator.storage import Bucket, Folder, Store, pack, unpack
from generator.telemetry import generate_hour

PROFILE = Path(__file__).with_name("profile.json.gz")
LIMIT = 0.10  # of P2-03: how far rates and latencies may be off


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


def make_hour(place: tuple[str, ...], size: str, slot: tuple[date, int]) -> Counter[str]:
    """Make and store one hour; returns bytes and lines per topic."""
    day, hour = slot
    config, done = load_config(), Counter[str]()
    made = generate_hour(_profile(), config, config.sizes[size], day, hour)
    for topic, lines in made.items():
        content = pack(lines)
        _store(place).write(file_name(topic, day, hour), content)
        done.update({topic: len(content), f"{topic} lines": len(lines)})
    return done


def run(place: tuple[str, ...], size: str, days: Sequence[date], workers: int) -> None:
    """Make all hours of some days, several at a time."""
    begin, total = time.monotonic(), Counter[str]()
    slots = [(day, hour) for day in days for hour in range(24)]
    with ProcessPoolExecutor(workers) as pool:
        for done in pool.map(partial(make_hour, place, size), slots):
            total.update(done)
    for topic in ("otel.spans", "otel.logs", "otel.metrics"):
        per_day = total[topic] / len(days) / 1e6
        print(f"{topic:13} {total[f'{topic} lines']:>9} lines {per_day:7.1f} MB per day")
    every = sum(total[topic] for topic in total if " " not in topic)
    print(f"{len(days)} days: {every / 1e9:.2f} GB in {time.monotonic() - begin:.0f} s")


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


def read_hour(place: tuple[str, ...], slot: tuple[date, int]) -> dict[str, list[float]]:
    """Durations of the calls per service in one stored hour."""
    lines = unpack(_store(place).read(file_name("otel.spans", *slot)))
    return calls(json.loads(line) for line in lines)


def check(place: tuple[str, ...], size: str, days: Sequence[date], workers: int) -> int:
    """Compare stored days with the measured shop; exit 1 if something is off."""
    config, found = load_config(), dict[str, list[float]]()
    slots = [(day, hour) for day in days for hour in range(24)]
    with ProcessPoolExecutor(workers) as pool:
        for hour in pool.map(partial(read_hour, place), slots):
            for service, lengths in hour.items():
                found.setdefault(service, []).extend(lengths)
    load = sum(config.load(day, hour) for day, hour in slots) / len(slots)
    share = config.sizes[size].scale * load
    rows = compare(_profile().services, summary(found, len(slots) * 60), share)
    print(f"{len(days)} days from {days[0]}, {share:.3f} of the shop's traffic")
    print("in each pair the shop is left, the generated days are right")
    print("\n".join(rows))
    return 1 if any("!" in row for row in rows) else 0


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
