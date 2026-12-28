"""The history of services and their owners (P2-05)."""

import json
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import NamedTuple

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pyspark.sql import DataFrame, SparkSession

from generator.days import PROFILE
from generator.profile import Profile
from lakehouse.spark.dim_service import CATALOGUE, DIM_SERVICE, changes_in, fill, versions

START = datetime(2026, 9, 1, tzinfo=UTC)


class Change(NamedTuple):
    """From `hour` on the service has this owner; None: there is no such service any more."""

    service: str
    owner: str | None
    hour: int


class Version(NamedTuple):
    """One row of the table, in hours."""

    service: str
    owner: str
    begin: int
    end: int | None


CHANGES = st.lists(
    st.builds(
        Change,
        st.sampled_from(["cart", "payment", "quote"]),
        st.sampled_from(["red", "blue", "green", None]),
        st.integers(0, 12),
    ),
    min_size=1,
    max_size=25,
    unique_by=lambda change: (change.service, change.hour),
)
few = settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


def frame(spark: SparkSession, changes: list[Change]) -> DataFrame:
    """The changes as Spark sees them."""
    rows = [(c.service, c.owner, START + timedelta(hours=c.hour)) for c in changes]
    return spark.createDataFrame(rows, "service string, owner string, at timestamp")


def hours(moment: datetime | None) -> int | None:
    """Back from a time in the local time zone, as Spark returns it."""
    return (
        None if moment is None else round((moment.astimezone(UTC) - START).total_seconds()) // 3600
    )


def read(rows: DataFrame) -> list[Version]:
    """The versions in order."""
    found = rows.select("service", "owner", "valid_from", "valid_to").collect()
    return sorted(
        Version(service, owner, hours(begin) or 0, hours(end))
        for service, owner, begin, end in found
    )


def owner_at(changes: list[Change], service: str, hour: int) -> str | None:
    """What the last change up to this hour says."""
    known = [c for c in changes if c.service == service and c.hour <= hour]
    return max(known, key=lambda c: c.hour).owner if known else None


@few
@given(changes=CHANGES)
def test_every_moment_has_the_owner_of_the_last_change(
    spark: SparkSession, changes: list[Change]
) -> None:
    """Exactly one version, or none before the service exists and after it was removed."""
    found = read(versions(frame(spark, changes)))
    for service in ("cart", "payment", "quote"):
        for hour in range(-1, 14):
            valid = [
                v.owner
                for v in found
                if v.service == service and v.begin <= hour and (v.end is None or hour < v.end)
            ]
            owner = owner_at(changes, service, hour)
            assert valid == ([owner] if owner else [])
    for one, following in pairwise(found):
        if one.service == following.service and one.end == following.begin:
            assert one.owner != following.owner  # nothing changed, so no new version


@few
@given(data=st.data(), changes=CHANGES)
def test_order_and_repeats_do_not_matter(
    spark: SparkSession, data: st.DataObject, changes: list[Change]
) -> None:
    """The same set of changes always gives the same history."""
    again = data.draw(st.lists(st.sampled_from(changes), max_size=10))
    mixed = data.draw(st.permutations([*changes, *again]))
    in_order = sorted(changes, key=lambda c: c.hour)
    assert read(versions(frame(spark, mixed))) == read(versions(frame(spark, in_order)))


def test_two_owners_at_the_same_moment_give_one_version(spark: SparkSession) -> None:
    """Always the same one, and a service with an owner is not removed."""
    tie = [Change("cart", "blue", 1), Change("cart", None, 1), Change("cart", "red", 1)]
    for changes in (tie, tie[::-1]):
        assert read(versions(frame(spark, changes))) == [("cart", "red", 1, None)]


def test_a_late_change_splits_a_version_in_the_table(spark: SparkSession) -> None:
    """The table is made from all changes again, so it does not matter when one arrives."""
    known = [Change("cart", "red", 0), Change("cart", "green", 8)]
    fill(spark, frame(spark, known))
    assert read(spark.table(DIM_SERVICE)) == [("cart", "green", 8, None), ("cart", "red", 0, 8)]
    late = [*known, Change("cart", "blue", 5)]
    for _ in range(2):
        assert fill(spark, frame(spark, late)) == {"services": 1, "versions": 3}
        assert read(spark.table(DIM_SERVICE)) == [
            ("cart", "blue", 5, 8),
            ("cart", "green", 8, None),
            ("cart", "red", 0, 5),
        ]


def test_the_file_knows_every_service_of_the_generator(spark: SparkSession) -> None:
    """From before its first day, with some changes of owner in between."""
    found = read(versions(changes_in(spark, CATALOGUE)))
    first: dict[str, int] = {}
    for version in found:
        first[version.service] = min(version.begin, first.get(version.service, version.begin))
    assert set(Profile.load(PROFILE).services) <= set(first) and max(first.values()) <= 0
    assert len(found) > len(first)


def test_the_file_has_no_two_changes_at_once() -> None:
    """Nobody could say which one came last."""
    rows = [json.loads(line) for line in CATALOGUE.read_text().splitlines()]
    assert all(row.keys() == {"service", "owner", "at"} for row in rows)
    keys = [(row["service"], row["at"]) for row in rows]
    assert len(keys) == len(set(keys))


def test_a_broken_line_stops_the_job(
    spark: SparkSession, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Better the old table than one without a service."""
    path = tmp_path_factory.mktemp("catalogue") / "services.jsonl"
    path.write_text(
        '{"service": "cart", "owner": "red", "at": "2026-09-01T00:00:00Z"}\n{"service":\n'
    )
    with pytest.raises(Exception, match=r"(?i)malformed"):
        changes_in(spark, path).collect()
