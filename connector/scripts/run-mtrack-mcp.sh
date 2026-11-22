#!/usr/bin/env bash
# Stable launch path for the mtrack Claude Science connector.
#
# The connector registry stores a command, not a build. Pointing it at this
# script means the registration stays valid across rebuilds, and it gives us a
# place to fail with a readable message instead of letting the host report an
# opaque "server exited".
set -euo pipefail

CONNECTOR_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
REPO_ROOT="$(cd "$CONNECTOR_ROOT/.." && pwd -P)"
SERVER="$CONNECTOR_ROOT/dist/mtrack-mcp-server.mjs"
APP_HTML="$CONNECTOR_ROOT/dist/mtrack-mcp-app.html"
ARTIFACT_HTML="$CONNECTOR_ROOT/dist/mtrack-viewer-artifact.html"

if [[ -n "${MTRACK_ROOT:-}" && "$MTRACK_ROOT" != "$REPO_ROOT" ]]; then
  echo "[mtrack] MTRACK_ROOT ($MTRACK_ROOT) does not match this checkout ($REPO_ROOT)." >&2
  echo "[mtrack] Re-run: node connector/scripts/install-local.mjs" >&2
  exit 1
fi

for required in "$SERVER" "$APP_HTML" "$ARTIFACT_HTML"; do
  if [[ ! -f "$required" || -L "$required" ]]; then
    echo "[mtrack] Missing or unsafe built file: $required" >&2
    echo "[mtrack] Run 'npm run build' inside $CONNECTOR_ROOT, then reconnect the connector." >&2
    exit 1
  fi
done

if ! grep -q 'data-mtrack-viewer="present"' "$APP_HTML" \
  || ! grep -q 'data-mtrack-viewer-bundle' "$APP_HTML" \
  || ! grep -q 'data-mtrack-bridge' "$APP_HTML"; then
  echo "[mtrack] The MCP App build is incomplete: $APP_HTML" >&2
  echo "[mtrack] Build the viewer, run 'npm run build' inside $CONNECTOR_ROOT, then reconnect." >&2
  exit 1
fi

if ! grep -Eq 'name="mtrack-artifact-build" content="[0-9a-f]{64}"' "$ARTIFACT_HTML" \
  || ! grep -q 'id="mtrack-bundle"' "$ARTIFACT_HTML" \
  || ! grep -q 'id="mtrack-root"' "$ARTIFACT_HTML"; then
  echo "[mtrack] The standalone artifact build is incomplete: $ARTIFACT_HTML" >&2
  echo "[mtrack] Build the viewer, run 'npm run build' inside $CONNECTOR_ROOT, then reconnect." >&2
  exit 1
fi

NODE_BIN="${MTRACK_NODE_BIN:-}"
if [[ -n "$NODE_BIN" ]]; then
  if [[ "$NODE_BIN" != /* || ! -x "$NODE_BIN" ]]; then
    echo "[mtrack] MTRACK_NODE_BIN must be an absolute path to an executable." >&2
    exit 1
  fi
else
  for candidate in \
    "$(command -v node 2>/dev/null || true)" \
    /opt/homebrew/bin/node \
    /usr/local/bin/node; do
    if [[ -n "$candidate" && "$candidate" = /* && -x "$candidate" ]]; then
      NODE_BIN="$candidate"
      break
    fi
  done
fi

if [[ -z "$NODE_BIN" ]]; then
  echo "[mtrack] Node.js was not found. Set MTRACK_NODE_BIN to an absolute executable path." >&2
  exit 1
fi

NODE_OK="$("$NODE_BIN" -p 'const [a,b]=process.versions.node.split(".").map(Number); Number(a>22||(a===22&&b>=12))' 2>/dev/null || true)"
if [[ "$NODE_OK" != "1" ]]; then
  echo "[mtrack] Node.js 22.12 or newer is required." >&2
  exit 1
fi

export MTRACK_ROOT="$REPO_ROOT"
# The launcher may run from a read-only installed plugin tree. Python children
# already receive this through childEnvironment; exporting it here also covers
# staged smoke imports and any interpreter probe before a tool invocation.
export PYTHONDONTWRITEBYTECODE=1
cd "$REPO_ROOT"
exec "$NODE_BIN" "$SERVER"
