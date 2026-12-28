"""Generated history in the bucket `landing` on the real cluster (P2-03)."""

from collections.abc import Iterator
from datetime import date

import pytest

from generator.days import file_name, make_hour
from generator.storage import Bucket, landing
from tests.integration.support import kubectl_json, port_forward, s3_status

pytestmark = pytest.mark.integration
SLOT = (date(2026, 9, 21), 0)


@pytest.fixture(scope="module")
def place() -> Iterator[tuple[str, str, str]]:
    """Address and key of the bucket."""
    if not kubectl_json("lakehouse", "get", "pods", "-l", "app.kubernetes.io/name=trino")["items"]:
        pytest.skip("the lakehouse is not deployed; run make up PROFILE=data")
    with landing() as found:
        yield found


def test_an_hour_made_twice_is_the_same_object(place: tuple[str, str, str]) -> None:
    """Byte for byte, so a day can always be made again."""
    contents = []
    for _ in range(2):
        make_hour(place, "small", SLOT)
        contents.append(Bucket(*place).read(file_name("otel.spans", *SLOT)))
    assert contents[0] == contents[1] and len(contents[0]) > 100_000


def test_the_generator_reaches_only_its_own_bucket() -> None:
    """Its history must never overwrite tables, and it must not read the truth."""
    with port_forward("lakehouse", {"seaweedfs-all-in-one": 8333}) as urls:
        s3 = urls["seaweedfs-all-in-one"]
        assert s3_status(s3, "landing?list-type=2", "generator") == 200
        for bucket in ("lake", "truth"):
            assert s3_status(s3, f"{bucket}?list-type=2", "generator") == 403
        assert s3_status(s3, "landing?list-type=2", None) == 403
