#!/usr/bin/env bash
# Pre-deploy gate of a planning poker image: a stage of a UNIQUE name (its own network, MongoDB and port, destroyed after), the
# e2e (4 browsers, 360/390/768/1280 px, French and English) and the read-only home probe, with the unit tests of this checkout;
# on a full pass writes the stamp ~/.local/state/planningpoker-gates/<image id>.pass that the prod script requires.
#   deploy/predeploy_gates.sh localhost/planningpoker:v0.1.1.1
# PYTHON: an interpreter with playwright (default python3); POKER_E2E_CHROMIUM: an installed browser (optional).
set -euo pipefail
IMAGE=${1:?image}; PY=${PYTHON:-python3}
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "${OPS_DEPLOY:-${WORKSPACE:-/home/yaiba/Documents/yblues}/ops/deploy}/lib/gates_scope.sh" && gates_log_start || exit 2   # the run log the stamp proves itself with
ID=$(podman image inspect --format '{{.Id}}' "$IMAGE" | cut -c1-12)
N=ppgate-$ID-$$; PORT=$((20000 + RANDOM % 5000)); PROXY=$((PORT + 1)); WORK=$(mktemp -d)
cleanup() { podman rm -f "$N-app" "$N-mongo" >/dev/null 2>&1 || true; podman network rm "$N-net" >/dev/null 2>&1 || true
            [ -n "${PROXY_PID:-}" ] && kill "$PROXY_PID" 2>/dev/null || true; rm -rf "$WORK"; }
trap cleanup EXIT
podman network create "$N-net" >/dev/null
podman run -d --name "$N-mongo" --network "$N-net" --network-alias mongo docker.io/library/mongo:7 >/dev/null
podman run -d --name "$N-app" --network "$N-net" -p "127.0.0.1:$PORT:8080" -e MONGO_URI=mongodb://mongo:27017 -e MONGO_DB_NAME=gate \
  -e PUBLIC_PATH=/planningpoker -e "WS_ALLOWED_ORIGINS=http://localhost:$PROXY" "$IMAGE" >/dev/null
"$PY" "$ROOT/scripts/e2e/stage_proxy.py" "$PROXY" "$PORT" & PROXY_PID=$!
BASE=http://localhost:$PROXY/planningpoker/
for _ in $(seq 1 60); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE" || true)" = 200 ] && break; sleep 2; done
echo "== unit tests"; (cd "$ROOT" && gates_tests "$PY" -m unittest discover -s src/unittest/python | tail -3)
echo "== read-only home probe"; "$PY" "$ROOT/scripts/e2e/probe_home.py" "$BASE" 30
echo "== e2e"; POKER_E2E_BASE=$BASE "$PY" "$ROOT/scripts/e2e/e2e_poker.py" "$WORK" | tee "$WORK/e2e.log" | tail -3
if grep -q '^FAIL' "$WORK/e2e.log"; then echo "NO STAMP: the e2e has a failed check" >&2; exit 1; fi   # `! grep` alone never stops under set -e
checks=$(grep -c '^PASS' "$WORK/e2e.log" || true); [ "$checks" -gt 0 ] || { echo "NO STAMP: the e2e ran no check" >&2; exit 1; }
mkdir -p ~/.local/state/planningpoker-gates
note="$(gates_log_note)" || exit 1
echo "$(date +%F) gates passed on $IMAGE: unit, probe_home, e2e $checks checks $note" > ~/.local/state/planningpoker-gates/$ID.pass
echo "OK : stamp written for $ID"
