#!/usr/bin/env bash
# End-to-end agent->server loop (Makefile `make e2e`).
#   1. starts a real server (scratch DB, bearer token) on :8900
#   2. starts the real agent daemon (heartbeat + spool delivery)
#   3. runs one PASSING job and one job killed with SIGKILL (exit 137) whose
#      journal evidence shows an OOM kill; a fake `journalctl` on PATH makes
#      the OOM line deterministic on any machine
#   4. asserts the API shows: ok job ok, OOM job failing with kind=oom
set -euo pipefail
cd "$(dirname "$0")/.."

PORT=${E2E_PORT:-8900}
TOKEN=e2e-token
WORK=$(mktemp -d /tmp/jobbeat-e2e.XXXXXX)
cleanup() { kill "${SERVER_PID:-}" "${DAEMON_PID:-}" 2>/dev/null || true; rm -rf "$WORK"; }
trap cleanup EXIT

echo "== building agent =="
cargo build --release --manifest-path agent/Cargo.toml -q
AGENT=agent/target/release/jobbeat-agent

echo "== starting server on :$PORT =="
JOBBEAT_DB="$WORK/server.db" JOBBEAT_TOKEN="$TOKEN" \
    .venv/bin/uvicorn app.main:app --app-dir server --port "$PORT" >/dev/null 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 50); do
    curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null && break
    sleep 0.2
done

# A journalctl stand-in: the OOM line must land inside the wrapper's forensic
# window, so timestamp "now" works regardless of the machine's real journal.
mkdir -p "$WORK/bin"
cat >"$WORK/bin/journalctl" <<'EOF'
#!/usr/bin/env bash
echo "$(date -Is) $(hostname) Out of memory: Killed process 4121 (pg_dump) anon-rss:4404019kB"
exit 0
EOF
chmod +x "$WORK/bin/journalctl"

echo "== starting agent daemon (heartbeat + spool drain) =="
JOBBEAT_SERVER_URL="http://127.0.0.1:$PORT" JOBBEAT_TOKEN="$TOKEN" \
JOBBEAT_HOST_ID=e2e-host JOBBEAT_HEARTBEAT_S=1 JOBBEAT_SPOOL_DIR="$WORK/spool" \
    "$AGENT" daemon >/dev/null 2>&1 &
DAEMON_PID=$!

echo "== job 1: passing job (exit 0) =="
set +e
JOBBEAT_HOST_ID=e2e-host JOBBEAT_SPOOL_DIR="$WORK/spool" \
    "$AGENT" run --name ok-job --schedule '* * * * *' -- /bin/true
rc1=$?
set -e
[ "$rc1" -eq 0 ] || { echo "FAIL: passing job exited $rc1"; exit 1; }

echo "== job 2: killed with SIGKILL (exit 137) + OOM journal evidence =="
set +e
PATH="$WORK/bin:$PATH" JOBBEAT_HOST_ID=e2e-host JOBBEAT_SPOOL_DIR="$WORK/spool" \
    "$AGENT" run --name oom-job --schedule '0 2 * * *' -- sh -c 'kill -9 $$'
rc2=$?
set -e
[ "$rc2" -eq 137 ] || { echo "FAIL: oom job exited $rc2, want 137"; exit 1; }

echo "== waiting for spool delivery =="
for _ in $(seq 1 20); do
    [ -z "$(ls -A "$WORK/spool" 2>/dev/null)" ] && break
    sleep 1
done

echo "== asserting via the API =="
python3 - "$PORT" "$TOKEN" <<'EOF'
import json, sys, urllib.request

port, token = sys.argv[1], sys.argv[2]
base = f"http://127.0.0.1:{port}"
hdr = {"Authorization": f"Bearer {token}"}

fleet = json.load(urllib.request.urlopen(f"{base}/api/v1/fleet"))
jobs = {j["name"]: j for j in fleet["jobs"]}
assert jobs["ok-job"]["status"] == "ok", jobs["ok-job"]
assert jobs["oom-job"]["status"] == "failing", jobs["oom-job"]
assert fleet["summary"]["hosts_total"] == 1 and fleet["hosts"][0]["online"], fleet["summary"]

detail = json.load(urllib.request.urlopen(f"{base}/api/v1/jobs/e2e-host%3Aoom-job"))
run = detail["runs"][0]
assert run["exit_code"] == 137, run
diag = run["diagnosis"]
assert diag and diag["kind"] == "oom", diag
assert "RSS" in diag["summary"], diag
assert diag["evidence"], diag
print(f"OK: oom diagnosis -> {diag['summary']}")
EOF

echo "== e2e PASS =="
