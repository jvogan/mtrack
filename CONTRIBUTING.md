# Contributing to mtrack

Scientific correctness and release integrity are the same requirement here. A
change is not complete when only the implementation passes: its contract,
scientific meaning, ground-truth score, and human-facing units must still agree.

## Development setup

The Claude Science `mt-track` conda environment is owned by the running
application. Do not install into it. This repository's `.venv` may use that
interpreter while keeping development-only packages in its own site-packages.
Otherwise create it with a named interpreter. On macOS the tested versions
are Python 3.10 and 3.12; on Linux the suite passed on 3.10 to 3.14
([`docs/INSTALL.md`](docs/INSTALL.md), Requirements).

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e 'python[dev]'
PYTHONPATH=python/src .venv/bin/python -m pytest python/tests -q
PYTHONPATH=python/src .venv/bin/python scripts/e2e_smoke.py --snapshot "${TMPDIR:-/tmp}/e2e_scores.json"
PYTHONPATH=python/src .venv/bin/python scripts/benchmark.py
node viewer/build.mjs
npm --prefix connector ci
npm --prefix connector run build
export MTRACK_PYTHON="${MTRACK_PYTHON:-$PWD/.venv/bin/python}"   # the regression runner needs it
npm --prefix connector run test:regressions
npm --prefix connector run doctor:unregistered
node viewer/integrity-check.mjs

# the kymograph page: build it, then confirm the tracked copy did not change
node kymograph-viewer/build.mjs
git diff --exit-code -- python/src/mtrack/_kymograph_assets.py
node kymograph-viewer/build-check.mjs
node kymograph-viewer/smoke.mjs
```

`AGENTS.md` holds the rules for changing the code.

## What every change keeps

- Change `docs/CONTRACT.md` and `python/src/mtrack/types.py` with any wire or
  object-model change.
- Justify defaults that affect published quantities in `docs/SCIENCE.md`.
- Score detector, linker, segmentation, and dynamics changes against
  `mtrack.synth` before and after.
- Preserve physical-unit honesty. Missing calibration stays missing.
- Keep comet disappearance explicitly distinct from directly observed
  catastrophe.
- Preserve deterministic output apart from `generated_at`.
- Keep the viewer self-contained and offline. Dynamic data must never enter
  `innerHTML`, evaluated code, or an external request.
- Add each new file in `python/tests` to `PYTHON_TEST_FILES` in
  `scripts/release_files.py`; `scripts/build_python_release.py` refuses the
  checkout until you do.
- Regenerate the committed demos in the same commit as any change under
  `python/src/mtrack/` or `viewer/src/`. `AGENTS.md` sections 3 to 5 list the
  files each kind of change touches and the commands that regenerate the
  demos.

## Licence and data rules

Do not add GPL, non-commercial, commercial, gated, or provenance-unknown code
or weights to the MIT distribution. A failed licence lookup means
unresolved, not absent. Movie bytes keep their own terms and usually belong in
the gitignored `data/` cache. Derived CC-BY media must retain creator, source,
licence, and modification notices.

## Before review

Run `python -m pip install -r .github/python-release-tools.txt` and
`npm --prefix .github/release-tools ci`, then
`python scripts/build_plugin.py` from a clean checkout. The locked release tool
validates the native plugin and matches its machine-readable minimum supported
version. The builder then builds the viewer and connector, launches the
packaged MCP server, and produces a hashed archive under `dist/`. The separate
release gate
extracts and tests the source distribution through `scripts/sdist_smoke.py`,
then installs and exercises the wheel through `scripts/wheel_smoke.py`. Report
exact command summaries and any gate that was not reproduced.

Python release artifacts are emitted only by
`scripts/build_python_release.py`. It uses the pinned release frontend/backend,
builds twice from separate exact-manifest source copies, canonically repacks the
sdist, and refuses to emit either artifact unless both pairs are byte-identical.
The complete pre-release checklist in `docs/RELEASE.md` also pins the workflow
auditor and CFF/YAML parsers, verifies downloaded gitleaks and ShellCheck
binaries by digest, scans both Git history and the current tree, and rejects
malformed structured metadata.

## Where to report

Send bugs, questions and proposals to
[the issue tracker](https://github.com/jvogan/mtrack/issues). Suspected
**security** vulnerabilities never go in a public issue: see
[`SECURITY.md`](SECURITY.md).
