#!/usr/bin/env bash
# Install and start vLLM on a rented Linux machine with an NVIDIA GPU. Safe to run again.
#   LLM_API_KEY=... bash setup.sh
# With Docker it uses the official image, otherwise (the machine is itself a container) uv.
set -euo pipefail

VLLM_VERSION=0.35.0
UV_VERSION=0.13.13
MODEL=${LLM_MODEL:-Qwen/Qwen3-8B-AWQ}
REVISION=${LLM_REVISION-4da05a8edb55c6046cce958586c33b61da07bb79}   # of the default model
CONTEXT=${LLM_CONTEXT:-32768}   # what the model was trained for
THINKING=${LLM_THINKING:-false}  # the agents are faster and better without (docs/evidence/P1-07)
PORT=${LLM_PORT:-8000}
WAIT_SECONDS=${LLM_WAIT_SECONDS:-900}
MIN_GPU_MIB=15000
MIN_DRIVER=580   # runs every CUDA 13.x
NAME=opspilot-vllm
HOME_DIR=${LLM_HOME:-$HOME/.opspilot}

fail() { echo "ERROR: $*" >&2; exit 1; }

[ -n "${LLM_API_KEY:-}" ] || fail "set LLM_API_KEY, for example to the output of: openssl rand -hex 32"
[ "${#LLM_API_KEY}" -ge 32 ] || fail "LLM_API_KEY is too short, use at least 32 characters"
[ "$MODEL" = Qwen/Qwen3-8B-AWQ ] || [ -n "${LLM_REVISION+set}" ] || REVISION=main
command -v nvidia-smi >/dev/null || fail "nvidia-smi not found: this needs an NVIDIA GPU"
memory=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n 1)
[ "$memory" -ge "$MIN_GPU_MIB" ] || fail "the GPU has $memory MiB, at least $MIN_GPU_MIB are needed"
driver=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -n 1)
[ "${driver%%.*}" -ge "$MIN_DRIVER" ] || fail "driver $driver is too old, at least $MIN_DRIVER is needed"

# The key goes in as a variable, so that it does not show up in the list of processes.
export VLLM_API_KEY=$LLM_API_KEY
args=(
  "$MODEL" --revision "$REVISION" --served-model-name "$MODEL"
  --max-model-len "$CONTEXT" --gpu-memory-utilization 0.90
  --enable-auto-tool-choice --tool-call-parser hermes   # the format Qwen3 writes
  --reasoning-parser qwen3
  --default-chat-template-kwargs "{\"enable_thinking\": $THINKING}"
)

# The API key protects only paths such as /v1. Others, such as /pause, are open to anyone who
# reaches the port. So it listens on this machine only; see tunnel.md for the way in.
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  if ! command -v nvidia-ctk >/dev/null; then   # Docker needs it to pass on the GPU
    [ -z "$(docker ps -q)" ] ||
      fail "nvidia-container-toolkit is missing; installing it would stop other containers"
    apt-get update -q </dev/null || true
    DEBIAN_FRONTEND=noninteractive apt-get install -yq -o DPkg::Lock::Timeout=300 \
      nvidia-container-toolkit </dev/null || fail "cannot install nvidia-container-toolkit"
    nvidia-ctk runtime configure --runtime=docker
    systemctl restart docker
  fi
  # The image asks for CUDA 13.2 and does not know that driver 580 is enough on a GeForce too.
  docker run -d --quiet --name "$NAME" --restart unless-stopped --gpus all --ipc=host \
    -p "127.0.0.1:$PORT:8000" -e VLLM_API_KEY -e NVIDIA_DISABLE_REQUIRE=1 \
    -v opspilot-hf:/root/.cache/huggingface -v opspilot-vllm:/root/.cache/vllm \
    "vllm/vllm-openai:v$VLLM_VERSION" "${args[@]}" >/dev/null
  running() { [ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$NAME")" = "true 0" ]; }
  logs() { docker logs --tail 40 "$NAME" 2>&1; }
else
  mkdir -p "$HOME_DIR"
  export PATH="$HOME/.local/bin:$PATH"
  command -v uv >/dev/null || curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | sh
  [ -x "$HOME_DIR/venv/bin/python" ] || uv venv --python 3.12 --seed --managed-python "$HOME_DIR/venv"
  uv pip install --python "$HOME_DIR/venv/bin/python" "vllm==$VLLM_VERSION" --torch-backend=auto
  if old=$(cat "$HOME_DIR/pid" 2>/dev/null) && [[ $(ps -p "$old" -o args=) == *vllm* ]]; then
    kill "$old" && sleep 10
  fi
  nohup "$HOME_DIR/venv/bin/vllm" serve "${args[@]}" --host 127.0.0.1 --port "$PORT" \
    >"$HOME_DIR/vllm.log" 2>&1 </dev/null &
  echo $! >"$HOME_DIR/pid"
  running() { kill -0 "$(cat "$HOME_DIR/pid")" 2>/dev/null; }
  logs() { tail -n 40 "$HOME_DIR/vllm.log"; }
fi

echo "waiting for the model; the first start downloads 6 GB"
until curl -sf -o /dev/null "http://127.0.0.1:$PORT/health"; do
  running || { logs; fail "vLLM stopped"; }
  [ "$SECONDS" -lt "$WAIT_SECONDS" ] || { logs; fail "not ready after $WAIT_SECONDS s"; }
  sleep 5
done
status=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/v1/models")
[ "$status" = 401 ] || fail "a request without a key got status $status instead of 401"
echo "ready after $SECONDS s: $MODEL on 127.0.0.1:$PORT"
