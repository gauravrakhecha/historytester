#!/usr/bin/env bash
# Prove that a host .env copied from .env.example does not block keys saved
# later in /app/userdata/.env (sidebar "Save to .env").
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORKDIR="${TMPDIR:-/tmp}/quantdesk-env-check-$$"
PROJECT="qd-env-check"
CONTAINER="quantdesk-env-check"
SAVED_KEY="saved-upstox-key-from-volume"
SAVED_SECRET="saved-upstox-secret-from-volume"
IMAGE="${QUANTDESK_CHECK_IMAGE:-quantdesk:local}"

cleanup() {
  docker compose -p "$PROJECT" -f "$WORKDIR/docker-compose.yml" --project-directory "$WORKDIR" down --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

mkdir -p "$WORKDIR"
cp "$ROOT/.env.example" "$WORKDIR/.env"
cp "$ROOT/docker-compose.yml" "$WORKDIR/docker-compose.yml"

if grep -E '^[[:space:]]*UPSTOX_API_KEY=' "$WORKDIR/.env" >/dev/null; then
  echo "[FAIL] .env.example still has an uncommented UPSTOX_API_KEY= line" >&2
  exit 1
fi
if grep -E '^[[:space:]]*UPSTOX_API_SECRET=' "$WORKDIR/.env" >/dev/null; then
  echo "[FAIL] .env.example still has an uncommented UPSTOX_API_SECRET= line" >&2
  exit 1
fi

python3 - "$WORKDIR/docker-compose.yml" "$CONTAINER" "$IMAGE" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
container = sys.argv[2]
image = sys.argv[3]
text = path.read_text(encoding="utf-8")
text = text.replace(
    "image: ${QUANTDESK_IMAGE:-ghcr.io/gauravrakhecha/quantdesk:latest}",
    f"image: {image}",
)
text = text.replace(
    "pull_policy: ${QUANTDESK_PULL_POLICY:-missing}",
    "pull_policy: never",
)
text = text.replace("container_name: quantdesk", f"container_name: {container}")
text = text.replace("127.0.0.1:${QUANTDESK_PORT:-8501}:8501", "127.0.0.1:18501:8501")
path.write_text(text, encoding="utf-8")
PY

docker compose -p "$PROJECT" -f "$WORKDIR/docker-compose.yml" --project-directory "$WORKDIR" up -d

wait_healthy() {
  local attempt
  for attempt in $(seq 1 40); do
    status="$(docker inspect --format '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null || true)"
    if [ "$status" = "healthy" ]; then
      return 0
    fi
    sleep 3
  done
  echo "[FAIL] $CONTAINER did not become healthy after ${attempt} checks" >&2
  docker logs "$CONTAINER" >&2 || true
  return 1
}

wait_healthy

if docker exec "$CONTAINER" printenv UPSTOX_API_KEY >/dev/null 2>&1; then
  echo "[FAIL] UPSTOX_API_KEY was injected into the container from host .env" >&2
  docker exec "$CONTAINER" printenv UPSTOX_API_KEY >&2 || true
  exit 1
fi

docker exec -e SAVED_KEY="$SAVED_KEY" -e SAVED_SECRET="$SAVED_SECRET" "$CONTAINER" python -c '
import os
from pathlib import Path
Path("/app/userdata/.env").write_text(
    "UPSTOX_API_KEY=\"{}\"\nUPSTOX_API_SECRET=\"{}\"\n".format(
        os.environ["SAVED_KEY"], os.environ["SAVED_SECRET"]
    ),
    encoding="utf-8",
)
print("wrote saved keys to /app/userdata/.env")
'

docker compose -p "$PROJECT" -f "$WORKDIR/docker-compose.yml" --project-directory "$WORKDIR" restart quantdesk
wait_healthy

docker exec -e SAVED_KEY="$SAVED_KEY" -e SAVED_SECRET="$SAVED_SECRET" "$CONTAINER" python -c '
import os
from quantdesk.config import UPSTOX_API_KEY, UPSTOX_API_SECRET
assert UPSTOX_API_KEY == os.environ["SAVED_KEY"], UPSTOX_API_KEY
assert UPSTOX_API_SECRET == os.environ["SAVED_SECRET"], UPSTOX_API_SECRET
print("saved keys loaded from /app/userdata/.env")
'

echo "[SUCCESS] keys saved in /app/userdata/.env load when host .env is copied from .env.example"
