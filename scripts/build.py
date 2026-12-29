"""`make build SVC=...`: build an image for both platforms and load it into kind.

There is no registry: the cluster only runs images that were built on this machine.
"""

import argparse
import json
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = "linux/arm64,linux/amd64"
NAMESPACE = "opspilot"
SPARK = "spark"  # not a service: pods that `make spark` starts
SPARK_POD = ROOT / "lakehouse/spark/pod.yaml"
FLINK = "flink"  # the Flink cluster with its jobs
FLINK_CLUSTER = ROOT / "infra/k8s/flink/cluster.yaml"
OTHERS = {SPARK: "lakehouse", FLINK: "streaming"}  # folder of the Dockerfile


def services() -> list[str]:
    """Folders in services/ that have a chart."""
    return sorted(chart.parent.name for chart in (ROOT / "services").glob("*/chart"))


def find_service(name: str) -> str:
    """Folder of a service given as opsdata_mcp or opsdata-mcp."""
    folder = name.replace("-", "_")
    if folder not in (*services(), *OTHERS):
        raise ValueError(f"no service {name!r}; have: {', '.join([*services(), *OTHERS])}")
    return folder


def image_of(service: str) -> str:
    """Image name and tag, from the service's pyproject.toml or the manifest that runs it."""
    if service == SPARK:
        return str(yaml.safe_load(SPARK_POD.read_text())["spec"]["containers"][0]["image"])
    if service == FLINK:
        found = yaml.safe_load_all(FLINK_CLUSTER.read_text())
        [cluster] = [doc for doc in found if doc["kind"] == "FlinkDeployment"]
        return str(cluster["spec"]["image"])
    project = tomllib.loads((ROOT / "services" / service / "pyproject.toml").read_text())["project"]
    return f"{project['name']}:{project['version']}"


def _docker_build(service: str) -> list[str]:
    """The part of the build command that both builds share."""
    folder = OTHERS.get(service, "services")
    args = [] if service in OTHERS else ["--build-arg", f"SERVICE={service}"]
    dockerfile = str(ROOT / folder / "Dockerfile")
    return ["docker", "buildx", "build", "-f", dockerfile, *args, "--provenance=false"]


def platform_check(service: str) -> list[str]:
    """Build for both platforms and keep only the cache."""
    return [*_docker_build(service), "--platform", PLATFORMS, "-o", "type=cacheonly", str(ROOT)]


def load_commands(service: str, cluster: str) -> list[list[str]]:
    """Build for this machine, then copy the image into the kind node."""
    image = image_of(service)
    build = [*_docker_build(service), "--load", "-t", image, str(ROOT)]
    return [build, ["kind", "load", "docker-image", image, "--name", cluster]]


def run(command: Sequence[str]) -> None:
    """Run a command, showing it and its output."""
    print(f"$ {' '.join(command)}", flush=True)
    subprocess.run(command, check=True)


def images_in(cluster: str) -> set[str]:
    """Names of the images on the kind node, without a registry prefix."""
    command = ["docker", "exec", f"{cluster}-control-plane", "crictl", "images", "-o", "json"]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    tags = [tag for image in json.loads(out)["images"] for tag in image["repoTags"]]
    return {tag.rsplit("/", 1)[-1] for tag in tags}


def restart(service: str, cluster: str) -> None:
    """Restart a running service, since a rebuilt image keeps its tag."""
    name = image_of(service).split(":")[0]
    kubectl = ["kubectl", "--context", f"kind-{cluster}", "-n", NAMESPACE]
    get = [*kubectl, "get", "deployment", name, "--ignore-not-found", "-o", "name"]
    if subprocess.run(get, capture_output=True, text=True, check=True).stdout.strip():
        run([*kubectl, "rollout", "restart", f"deployment/{name}"])
        run([*kubectl, "rollout", "status", f"deployment/{name}", "--timeout=120s"])


def main(argv: Sequence[str] | None = None) -> int:
    """Build services; with --missing only those whose image the cluster lacks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", nargs="*")
    parser.add_argument("--missing", action="store_true")
    parser.add_argument("--cluster", default="opspilot")
    args = parser.parse_args(argv)
    try:
        chosen = [find_service(name) for name in args.service]
        if args.missing:
            present = images_in(args.cluster)
            for service in chosen or services():
                if image_of(service) not in present:
                    for command in load_commands(service, args.cluster):
                        run(command)
            return 0
        if not chosen:
            raise ValueError(
                f"usage: make build SVC=<name>; have: {', '.join([*services(), *OTHERS])}"
            )
        for service in chosen:
            for command in [platform_check(service), *load_commands(service, args.cluster)]:
                run(command)
            restart(service, args.cluster)
        return 0
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(f"command failed: {' '.join(err.cmd)}\n{err.stderr or ''}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
