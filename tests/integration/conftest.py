"""Fixtures for all integration tests."""

from collections.abc import Iterator

import pytest

from tests.integration.incidents import calm, end_silences, silence
from tests.integration.support import eventually, port_forward


@pytest.fixture(scope="module")
def no_commander() -> Iterator[None]:
    """Faults of this module do not start the commander, which would wait for approval.

    A silence also mutes the news that an alert ended, so wait until none fires.
    """
    with port_forward("observability", {"kps-alertmanager": 9093, "kps-prometheus": 9090}) as urls:
        eventually(lambda: calm(urls), timeout=600)
        end_silences(urls["kps-alertmanager"])
        silence(urls["kps-alertmanager"], minutes=60)
    yield
    with port_forward("observability", {"kps-alertmanager": 9093}) as urls:
        silence(urls["kps-alertmanager"], minutes=8)  # the last alerts still fire for a while
        end_silences(urls["kps-alertmanager"], longer_than=10)
