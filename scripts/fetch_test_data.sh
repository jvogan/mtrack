#!/usr/bin/env bash
#
# Fetch the registered test data into data/.
#
# This is a thin wrapper over `python -m mtrack.datasets fetch`, which is the
# real implementation. The registry — data/registry.json — is the single source
# of truth for URLs, byte counts, hashes and licences; nothing is hard-coded
# here. The registry controls which datasets each mode selects.
#
# With no options, this command selects the EB1 and ISBI benchmark archives.
# Both require --allow-noncommercial. Without it, the command prints their
# licence terms and downloads neither archive. Keep both in ignored folders.
# --all-permissive selects permissively licensed entries. The CCR5 and
# lysosome entries share REAL.zip with the non-commercial EB1 movie.
#
# Every download is verified by byte count, by SHA-256 where the registry
# records one, and by magic number — because BioStudies answers a wrong path
# with HTTP 200 and an HTML error page, so a status code proves nothing.
#
# Sizes are downloads, not extracted bytes, and several registry entries share
# one archive — so they do not sum from `--list`. scripts/check_dataset_sizes.py
# recomputes them from this file's own selection and fails if these drift.
#   bash scripts/fetch_test_data.sh --allow-noncommercial   # the benchmark set, 112 MB
#   bash scripts/fetch_test_data.sh --all-permissive # + loader traps, 125 MB total
#   bash scripts/fetch_test_data.sh --all-permissive --heavy   # 1.47 GB total
#   bash scripts/fetch_test_data.sh --list           # what is registered, and what is here
#   bash scripts/fetch_test_data.sh --allow-noncommercial <id>…
#   bash scripts/fetch_test_data.sh <id> [<id>…]     # named datasets
#
# `--all-permissive` skips datasets tagged `heavy` unless `--heavy` is given:
# the two LLC-PK1 stacks and the 1 GB in-vitro TIRF stream are together 1.3 GB
# and none of them carries ground truth, so they are opt-in. Naming a dataset
# explicitly always fetches it regardless of its tags.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$ROOT/python/src${PYTHONPATH:+:$PYTHONPATH}"

PY="${PYTHON:-}"
if [[ -z "$PY" ]]; then
  for cand in "$ROOT/.venv/bin/python" \
              "$HOME/.claude-science/conda/envs/mt-track/bin/python" \
              python3; do
    if [[ -x "$cand" ]] || command -v "$cand" >/dev/null 2>&1; then
      PY="$cand"
      break
    fi
  done
fi
if [[ -z "$PY" ]]; then
  echo "No python interpreter found. Set PYTHON=/path/to/python." >&2
  exit 1
fi

MODE="benchmark"
ALLOW_NC=0
WANT_HEAVY=0
IDS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)                "$PY" -m mtrack.datasets list; exit 0 ;;
    --all-permissive)      MODE="permissive" ;;
    --heavy)               WANT_HEAVY=1 ;;
    --allow-noncommercial) ALLOW_NC=1 ;;
    -h|--help)
      awk 'NR == 1 { next } /^set -euo pipefail$/ { exit } /^#/ { sub(/^# ?/, ""); print }' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    -*)                    echo "Unknown option: $1" >&2; exit 2 ;;
    *)                     IDS+=("$1") ;;
  esac
  shift
done

# The default set is what the standing benchmark needs: everything flagged
# `benchmark` in the registry, whatever its tier. The fetch below refuses a
# non-commercial dataset unless --allow-noncommercial was given. --all-permissive
# selects the CC0 and CC-BY files instead: the loader traps and face-validity files.
if [[ ${#IDS[@]} -eq 0 ]]; then
  # `while read` rather than `mapfile`, which macOS's system bash 3.2 lacks.
  while IFS= read -r line; do
    [[ -n "$line" ]] && IDS+=("$line")
  done < <(MTRACK_FETCH_MODE="$MODE" MTRACK_FETCH_HEAVY="$WANT_HEAVY" "$PY" - <<'PYEOF'
import os
from mtrack import datasets as ds

permissive = os.environ.get("MTRACK_FETCH_MODE") == "permissive"
heavy_ok = os.environ.get("MTRACK_FETCH_HEAVY") == "1"

rows = (ds.list_datasets(tier="permissive") if permissive
        else ds.list_datasets(benchmark=True))
rows = [e for e in rows if e.get("url")]
if permissive and not heavy_ok:
    # A `heavy` dataset in the benchmark set is still fetched — it shares its
    # download with a light one. It is only the extra, ground-truth-less bulk
    # that --all-permissive pulls in that needs the opt-in.
    rows = [e for e in rows
            if "heavy" not in (e.get("tags") or []) or e.get("benchmark")]
seen = set()
for e in rows:
    key = (e["filename"], (e.get("archive") or {}).get("extract_dir"))
    if key not in seen:        # one download can serve several datasets
        seen.add(key)
        print(e["id"])
PYEOF
  )
fi

if [[ ${#IDS[@]} -eq 0 ]]; then
  echo "Nothing to fetch."
  exit 0
fi

ARGS=(-m mtrack.datasets fetch "${IDS[@]}")
[[ $ALLOW_NC -eq 1 ]] && ARGS+=(--allow-noncommercial)

echo "Fetching into $ROOT/data (registry: data/registry.json)"
status=0
"$PY" "${ARGS[@]}" || status=$?

echo
if [[ $status -eq 0 ]]; then
  echo "Done. Keep downloaded movies in ignored data folders."
  echo
  echo "  bash scripts/fetch_test_data.sh --list             what is registered"
  echo "  bash scripts/fetch_test_data.sh --all-permissive   the loader-trap files too"
  echo "  bash scripts/fetch_test_data.sh --all-permissive --heavy   + 1.3 GB of bulk"
  echo "  PYTHONPATH=python/src python scripts/benchmark_real.py --table-thresholds"
else
  if [[ $ALLOW_NC -eq 0 ]]; then
    echo "For local non-commercial use, add --allow-noncommercial."
  fi
  echo "Fetch incomplete. See docs/DATA_WORKFLOW.md for licence and archive details."
fi
exit $status
