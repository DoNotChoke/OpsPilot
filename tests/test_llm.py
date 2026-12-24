"""The checks and the setup script in llm/, against the stub model and fake commands."""

import json
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from llm import bench, smoke
from tests.stub_llm.server import Handler, reply_to

SETUP = Path(__file__).resolve().parents[1] / "llm/setup.sh"
KEY = "k" * 32
GOOD = {"service": "payment", "window": "15m"}


def call(arguments: Any = None, name: str = "get_service_health") -> dict[str, Any]:
    """A message with one tool call."""
    text = json.dumps(GOOD) if arguments is None else arguments
    return {"content": None, "tool_calls": [{"function": {"name": name, "arguments": text}}]}


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """Serve a model on a free port and point LLM_* to it."""
    monkeypatch.chdir(tmp_path)  # away from a real .env
    servers: list[ThreadingHTTPServer] = []

    def start(handler: type[Handler] = Handler) -> None:
        """Start one handler."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
        monkeypatch.setenv("LLM_API_KEY", KEY)

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_stub_passes(serve: Any, capsys: pytest.CaptureFixture[str]) -> None:
    """Chat and tool calls. The key is sent, but never shown."""
    keys = []

    class Listening(Handler):
        """Remembers the key."""

        def do_POST(self) -> None:
            """Note the header, then answer."""
            keys.append(self.headers["Authorization"])
            super().do_POST()

    serve(Listening)
    assert smoke.main(["--calls", "3"]) == 0
    out = capsys.readouterr().out
    assert "3/3 valid" in out and KEY not in out
    assert keys == [f"Bearer {KEY}"] * 4


@pytest.mark.parametrize("check", [smoke.main, bench.main])
def test_no_endpoint_is_skipped_with_a_message(
    check: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLAUDE.md section 4: never silently."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert check([]) == 0
    monkeypatch.setenv("LLM_BASE_URL", "")
    assert check([]) == 0
    assert capsys.readouterr().err.count("SKIPPED: LLM_BASE_URL is not set") == 2


@pytest.mark.parametrize("check", [smoke.main, bench.main])
def test_an_endpoint_that_is_down_is_a_failure(
    check: Any, serve: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """It was configured, so somebody expects it to work."""
    serve()
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    assert check([]) == 1
    assert "FAILED" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (call('{"service": "payment", '), "not JSON"),
        (call(""), "not JSON"),
        (call({"service": "payment", "window": "15m"}), "not JSON"),  # an object, not a string
        (call("[]"), "break the schema"),
        (call('{"service": "payment"}'), "break the schema"),
        (call('{"service": "payment", "window": "a while"}'), "break the schema"),
        (call('{"service": "cart", "window": "15m"}'), "wrong arguments"),
        (call(name="get_weather"), "get_weather"),
        ({"content": '<tool_call>\n{"name": "x"}\n</tool_call>'}, "came as text"),
        ({"content": "It is healthy."}, "no tool call"),
        ({"content": None, "tool_calls": call()["tool_calls"] * 2}, "2 tool calls"),
    ],
)
def test_a_malformed_tool_call_fails(
    message: dict[str, Any], reason: str, serve: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reason is printed, and one bad call is enough."""
    assert reason in (smoke.problem(message, GOOD) or "")

    class Broken(Handler):
        """Answers every request for a tool with this message."""

        def do_POST(self) -> None:
            """Chat still works."""
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = message if request.get("tools") else reply_to(request)
            self._reply({"choices": [{"message": answer}]})

    serve(Broken)
    assert smoke.main([]) == 1
    assert reason in capsys.readouterr().out


def test_a_valid_call_has_no_problem() -> None:
    """The counterpart to the list above."""
    assert smoke.problem(call(), GOOD) is None


@pytest.mark.parametrize("check", [smoke.main, bench.main])
def test_a_refused_key_is_reported(
    check: Any, serve: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the status, not with a traceback."""

    class Closed(Handler):
        """Wants another key."""

        def do_POST(self) -> None:
            """Refuse."""
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_error(401)

    serve(Closed)
    assert check([]) == 1
    assert "status 401" in capsys.readouterr().out


def test_the_benchmark_has_a_row_per_level(serve: Any, capsys: pytest.CaptureFixture[str]) -> None:
    """1, 4 and 8 at a time, streamed. Every prompt is new, or the cache would answer."""
    prompts = []

    class Listening(Handler):
        """Remembers the prompts."""

        def do_POST(self) -> None:
            """Answer, then look at what was asked."""
            super().do_POST()
            prompts.append(Handler.last["messages"][0]["content"].splitlines()[0])

    serve(Listening)
    assert bench.main([]) == 0
    rows = [line.split("|")[1:3] for line in capsys.readouterr().out.splitlines() if "|" in line]
    assert [(int(a), int(b)) for a, b in rows[2:]] == [(1, 16), (4, 16), (8, 32)]
    assert len(prompts) == 65
    assert len(set(prompts)) > 1


COMMANDS = {
    "nvidia-smi": """
case "$*" in
  *driver_version*) echo "${DRIVER:-580.95.05}" ;;
  *) echo "${GPU_MIB:-24576}" ;;
esac""",
    "docker": """
[ "$1" = info ] && exit "${DOCKER_DOWN:-0}"
echo "docker $*" >>"$CALLS"
[ "$1" = run ] && echo "env ${VLLM_API_KEY:-none}" >>"$CALLS"
[ "$1" = inspect ] && echo "${STATE:-true 0}"
[ "$1" = logs ] && echo "log of vllm"
[ "$1" = ps ] && echo "${RUNNING:-}"
exit 0""",
    "nvidia-ctk": 'echo "nvidia-ctk $*" >>"$CALLS"',
    "systemctl": 'echo "systemctl $*" >>"$CALLS"',
    "apt-get": """
echo "apt-get $*" >>"$CALLS"
[ "$1" != install ] || cp "$(dirname "$0")/systemctl" "$(dirname "$0")/nvidia-ctk"
exit "${APT:-0}"
""",
    "curl": """
case "$*" in
  *health*) grep -qE "docker run|vllm serve" "$CALLS" && exit "${HEALTH:-0}"; exit 7 ;;
  *models*) printf %s "${STATUS:-401}" ;;
esac""",
    "uv": """
echo "uv $*" >>"$CALLS"
if [ "$1" = venv ]; then
  for target; do :; done
  mkdir -p "$target/bin"
  cp "$(dirname "$0")/vllm" "$target/bin/vllm"
  touch "$target/bin/python"
  chmod +x "$target/bin/python"
fi""",
    "vllm": """
echo "vllm $*" >>"$CALLS"
echo "env $VLLM_API_KEY" >>"$CALLS"
/bin/sleep 3""",
    "sleep": "exec /bin/sleep 0.05",
}


@pytest.fixture
def setup(tmp_path: Path) -> Any:
    """Run setup.sh with fake commands; returns the result and the calls they got."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, script in COMMANDS.items():
        (folder / name).write_text(f"#!/bin/bash\n{script}\n")
        (folder / name).chmod(0o755)
    calls = tmp_path / "calls"

    def run(**env: str) -> tuple[subprocess.CompletedProcess[str], str]:
        """Run it once."""
        calls.write_text("")
        base = {
            "PATH": f"{folder}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CALLS": str(calls),
            "LLM_API_KEY": KEY,
        }
        result = subprocess.run(
            ["bash", str(SETUP)], env=base | env, capture_output=True, text=True, timeout=30
        )
        return result, calls.read_text()

    return run


def test_setup_starts_the_pinned_image_on_localhost_only(setup: Any) -> None:
    """The API key does not protect all paths, so the port must not be open to others."""
    result, calls = setup()
    assert result.returncode == 0, result.stderr
    assert "ready after" in result.stdout
    [run] = [line for line in calls.splitlines() if line.startswith("docker run")]
    assert "-p 127.0.0.1:8000:8000" in run
    assert "-e NVIDIA_DISABLE_REQUIRE=1" in run  # the image refuses GeForce with driver 580
    assert "vllm/vllm-openai:v0.35.0 Qwen/Qwen3-8B-AWQ --revision 4da05a8e" in run
    assert "--enable-auto-tool-choice --tool-call-parser hermes" in run
    assert '{"enable_thinking": true}' in run


def test_setup_connects_docker_to_the_gpu_once(setup: Any, tmp_path: Path) -> None:
    """Rented machines can have the driver and Docker, but not the part between them."""
    _, calls = setup()
    assert "apt-get" not in calls and "restart docker" not in calls
    (tmp_path / "bin/nvidia-ctk").unlink()
    result, calls = setup()
    assert result.returncode == 0, result.stderr
    names = ["install", "nvidia-container-toolkit", "runtime configure", "restart docker"]
    places = [calls.index(name) for name in [*names, "docker run"]]
    assert places == sorted(places)


@pytest.mark.parametrize(
    ("env", "message"),
    [({"RUNNING": "abc"}, "other containers"), ({"APT": "1"}, "cannot install")],
)
def test_docker_is_not_restarted_blindly(
    setup: Any, tmp_path: Path, env: dict[str, str], message: str
) -> None:
    """A restart stops the containers of others."""
    (tmp_path / "bin/nvidia-ctk").unlink()
    result, calls = setup(**env)
    assert result.returncode == 1
    assert message in result.stderr and "restart docker" not in calls


def test_the_key_is_passed_on_but_never_shown(setup: Any) -> None:
    """Command lines are visible to every process of the machine."""
    result, calls = setup()
    assert f"env {KEY}" in calls
    assert KEY not in calls.replace(f"env {KEY}", "")
    assert KEY not in result.stdout + result.stderr


def test_without_docker_it_installs_the_same_version(setup: Any) -> None:
    """Many rented machines are containers themselves."""
    result, calls = setup(DOCKER_DOWN="1")
    assert result.returncode == 0, result.stderr
    assert "vllm==0.35.0" in calls and "docker run" not in calls
    [serve] = [line for line in calls.splitlines() if line.startswith("vllm serve")]
    assert "--host 127.0.0.1 --port 8000" in serve
    assert KEY not in serve


def test_running_it_again_replaces_the_old_server(setup: Any, tmp_path: Path) -> None:
    """Two servers do not fit on one GPU. Nothing is installed twice."""
    pid = tmp_path / ".opspilot/pid"
    setup(DOCKER_DOWN="1")
    first = pid.read_text().strip()
    result, calls = setup(DOCKER_DOWN="1")
    assert result.returncode == 0, result.stderr
    assert "uv venv" not in calls
    assert pid.read_text().strip() != first
    old = subprocess.run(["ps", "-p", first, "-o", "stat="], capture_output=True, text=True)
    assert old.stdout.strip() in ("", "Z")


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"LLM_API_KEY": ""}, "set LLM_API_KEY"),
        ({"LLM_API_KEY": "short"}, "too short"),
        ({"GPU_MIB": "8192"}, "8192 MiB"),
        ({"DRIVER": "575.57.08"}, "driver 575.57.08"),
        ({"HEALTH": "7", "STATE": "false 0"}, "vLLM stopped"),
        ({"HEALTH": "7", "STATE": "true 2"}, "vLLM stopped"),
        ({"HEALTH": "7", "LLM_WAIT_SECONDS": "0"}, "not ready"),
        ({"STATUS": "200"}, "instead of 401"),
    ],
)
def test_setup_stops_with_a_reason(setup: Any, env: dict[str, str], message: str) -> None:
    """On a machine that costs money by the hour, waiting for nothing is expensive."""
    result, _ = setup(**env)
    assert result.returncode == 1
    assert message in result.stderr


def test_another_model_has_no_pinned_revision(setup: Any) -> None:
    """The pin belongs to the default model."""
    _, calls = setup(LLM_MODEL="Qwen/Qwen3-14B-AWQ", LLM_THINKING="false")
    assert "Qwen/Qwen3-14B-AWQ --revision main" in calls
    assert '{"enable_thinking": false}' in calls


def test_no_key_is_written_into_the_repo_files() -> None:
    """The script gets the key from outside."""
    assert "LLM_API_KEY=..." in SETUP.read_text()
    assert os.access(SETUP, os.X_OK)
