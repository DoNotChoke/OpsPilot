import json
from typing import Any

import pytest

from scripts.check_arm64 import (
    ARM64,
    NO_ARM64,
    UNKNOWN,
    ImageRef,
    check_ref,
    parse_image_list,
    platform_from_config,
    platforms_from_manifest,
    render_table,
    verdict,
)

DOCKER_LIST_WITH_ARM64: dict[str, Any] = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.docker.distribution.manifest.list.v2+json",
    "manifests": [
        {"digest": "sha256:a", "platform": {"architecture": "amd64", "os": "linux"}},
        {
            "digest": "sha256:b",
            "platform": {"architecture": "arm64", "os": "linux", "variant": "v8"},
        },
    ],
}

OCI_INDEX_AMD64_ONLY: dict[str, Any] = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "manifests": [
        {"digest": "sha256:a", "platform": {"architecture": "amd64", "os": "linux"}},
        {
            "digest": "sha256:att",
            "platform": {"architecture": "unknown", "os": "unknown"},
            "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
        },
    ],
}

SINGLE_MANIFEST: dict[str, Any] = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.oci.image.manifest.v1+json",
    "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": "sha256:c"},
    "layers": [],
}


def test_docker_manifest_list_reports_all_platforms() -> None:
    """A Docker manifest list yields every os/arch[/variant] it contains."""
    assert platforms_from_manifest(DOCKER_LIST_WITH_ARM64) == ["linux/amd64", "linux/arm64/v8"]


def test_oci_index_skips_attestation_entries() -> None:
    """unknown/unknown attestation manifests are not reported as platforms."""
    assert platforms_from_manifest(OCI_INDEX_AMD64_ONLY) == ["linux/amd64"]


def test_single_manifest_has_no_platform_list() -> None:
    """A single-arch manifest returns None so the caller must read the image config."""
    assert platforms_from_manifest(SINGLE_MANIFEST) is None


def test_platform_from_config_reads_os_and_arch() -> None:
    """The image config's os/architecture/variant become one platform string."""
    cfg = {"os": "linux", "architecture": "arm64", "variant": "v8"}
    assert platform_from_config(cfg) == "linux/arm64/v8"


def test_platform_from_config_without_arch_is_none() -> None:
    """A config missing architecture cannot be classified."""
    assert platform_from_config({"os": "linux"}) is None


@pytest.mark.parametrize(
    ("platforms", "expected"),
    [
        (["linux/amd64", "linux/arm64"], ARM64),
        (["linux/arm64/v8"], ARM64),
        (["linux/amd64"], NO_ARM64),
        (["linux/amd64", "linux/arm/v7"], NO_ARM64),
        ([], UNKNOWN),
        (None, UNKNOWN),
    ],
)
def test_verdict_maps_platforms_to_vietnamese_label(
    platforms: list[str] | None, expected: str
) -> None:
    """linux/arm64 present → yes, absent → no, nothing known → unknown."""
    assert verdict(platforms) == expected


def test_parse_image_list_skips_comments_and_blank_lines() -> None:
    """The data file is `<component> <image-ref>` per line with # comments."""
    text = (
        "# header\n\nkind kindest/node:v1.37.0  # inline\nargocd quay.io/argoproj/argocd:v3.6.7\n"
    )
    assert parse_image_list(text) == [
        ImageRef("kind", "kindest/node:v1.37.0"),
        ImageRef("argocd", "quay.io/argoproj/argocd:v3.6.7"),
    ]


def test_parse_image_list_rejects_malformed_line() -> None:
    """A line without both component and ref fails loudly with its line number."""
    with pytest.raises(ValueError, match="line 2"):
        parse_image_list("ok a:b\nlonely\n")


def test_check_ref_uses_index_platforms() -> None:
    """An index is classified from its own manifest list without a second call."""
    calls: list[list[str]] = []

    def runner(args: list[str]) -> str:
        """Fake docker CLI returning a manifest list."""
        calls.append(args)
        return json.dumps(DOCKER_LIST_WITH_ARM64)

    result = check_ref(ImageRef("x", "img:1"), runner)
    assert result.verdict == ARM64
    assert len(calls) == 1


def test_check_ref_falls_back_to_config_for_single_manifest() -> None:
    """A single manifest triggers a config lookup to learn its architecture."""
    responses = [json.dumps(SINGLE_MANIFEST), json.dumps({"os": "linux", "architecture": "amd64"})]

    def runner(args: list[str]) -> str:
        """Fake docker CLI: raw manifest first, then image config."""
        return responses.pop(0)

    result = check_ref(ImageRef("x", "img:1"), runner)
    assert result.platforms == ["linux/amd64"]
    assert result.verdict == NO_ARM64


def test_check_ref_reports_unknown_on_registry_error() -> None:
    """A registry error (401, not found) becomes unknown with the error kept."""

    def runner(args: list[str]) -> str:
        """Fake docker CLI that always fails."""
        raise RuntimeError("401 Unauthorized")

    result = check_ref(ImageRef("minio", "quay.io/minio/minio:latest"), runner)
    assert result.verdict == UNKNOWN
    assert "401" in result.error


def test_render_table_has_header_and_one_row_per_result() -> None:
    """The markdown table lists component, image, platforms and verdict."""

    def runner(args: list[str]) -> str:
        """Fake docker CLI returning an amd64-only index."""
        return json.dumps(OCI_INDEX_AMD64_ONLY)

    table = render_table([check_ref(ImageRef("c", "img:1"), runner)])
    lines = table.splitlines()
    assert lines[0].startswith("| Component | Image |")
    assert lines[2] == "| c | `img:1` | linux/amd64 | no |"
