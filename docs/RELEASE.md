# Release gate

Run every applicable check from a clean checkout before publishing mtrack.

## 1. Python package

Use a disposable Python environment for the release checks.

```bash
python -m pip install --upgrade -r .github/python-release-tools.txt
python -m pip install -e 'python[dev]'
python -m pip check
python -m pytest python/tests -q -p no:warnings
python scripts/method_snapshots.py --check
python scripts/truth_ceiling.py --check
python scripts/detector_evidence.py --check
python scripts/e2e_smoke.py --snapshot /tmp/mtrack-e2e-scores.json
python scripts/benchmark.py --pipeline mtrack \
  --out /tmp/mtrack-benchmark --gate
python scripts/benchmark.py --pipeline product \
  --out /tmp/mtrack-product-benchmark --tag product --gate
python scripts/benchmark.py --pipeline baseline \
  --out /tmp/mtrack-baseline-benchmark --tag baseline --gate
node viewer/check_projection.mjs --require-real-artifacts
node viewer/curation-stats-check.mjs --require-real-artifacts
python scripts/check_readme_numbers.py --against out/e2e/scores.json
pip-audit --strict --progress-spinner off python
python scripts/build_python_release.py
python -m twine check python/dist/*
python scripts/sdist_smoke.py
python scripts/wheel_smoke.py
```

Repeat the suite and package checks with Python 3.10 and the direct
dependency floors from `python/pyproject.toml`.

```bash
python3.10 -m venv /tmp/mtrack-minimum
/tmp/mtrack-minimum/bin/python -m pip install --upgrade \
  -r .github/python-minimum-tools.txt
/tmp/mtrack-minimum/bin/python -m pip install -e 'python[dev,video,synthmt-validation]' \
  -c .github/python-minimum-constraints.txt
/tmp/mtrack-minimum/bin/python -m pip check
npm --prefix connector ci
npm --prefix connector run notices
/tmp/mtrack-minimum/bin/python scripts/check_release_metadata.py
MTRACK_PYTHON=/tmp/mtrack-minimum/bin/python \
  npm --prefix connector run smoke:python-compat
/tmp/mtrack-minimum/bin/python -m pytest python/tests -q -p no:warnings
/tmp/mtrack-minimum/bin/python scripts/build_python_release.py
/tmp/mtrack-minimum/bin/python -m twine check python/dist/*
/tmp/mtrack-minimum/bin/python scripts/sdist_smoke.py
/tmp/mtrack-minimum/bin/python scripts/wheel_smoke.py
```

The suite, both archive installation smokes, and all three benchmarks must
pass. The package builder must report byte-identical clean builds. The sdist
smoke tests the shipped subset from the extracted archive. The wheel smoke
loads the installed dataset registry and selects a writable cache.

`detector_evidence.py --check` recomputes both committed detector tables and
compares their bytes. Allow about 15 minutes on one core. Use the numerical
libraries' default thread counts for this check. CI tests the cheapest preset
and seed of each table within a 2e-5 tolerance and checks the figures in
[Validation](VALIDATION.md) against the committed rows.

The end-to-end run must pass all seven stages and write `out/e2e/scores.json`
and the viewer artifacts. The projection and curation checks require those
artifacts. The README check compares the generated scores with
`examples/e2e_scores.json` and verifies the README's figures against that
snapshot.

When the canonical scores change, run `python scripts/e2e_smoke.py` without
`--snapshot` to refresh `examples/e2e_scores.json`. Set `MEASURED_ON` to the
date you record the new measurements before running the command. Update the
README figures with the snapshot. Keep the recorded date on verification runs.

The minimum-dependency check validates every direct pin against
`python/pyproject.toml`. The default-dependency job runs `pip-audit` because
`pip-audit` 2.10.0 requires `tomli>=2.2.1` on Python 3.10 and the development
floor is `tomli>=2`.

## 2. Viewer and connector

```bash
npm --prefix connector run test:onboarding
npm --prefix connector ci
MTRACK_PYTHON="${MTRACK_PYTHON:-$(command -v python)}" \
  npm --prefix connector run smoke:python-compat
node viewer/build-check.mjs
node kymograph-viewer/build-check.mjs
node connector/fixtures/make-bundle-fixture.mjs --check
node connector/fixtures/make-float-bundle-fixture.mjs --check
python connector/fixtures/make-curated-unknown-count-fixture.py --check
node viewer/build.mjs
node kymograph-viewer/build.mjs
npm --prefix connector run build
git diff --exit-code -- python/src/mtrack/_viewer_assets.py
git diff --exit-code -- python/src/mtrack/_kymograph_assets.py
python scripts/check_release_metadata.py
export MTRACK_PYTHON="${MTRACK_PYTHON:-$(command -v python)}"   # the regression runner needs it
npm --prefix connector run test:regressions
node connector/scripts/boundary-regressions.mjs
node connector/scripts/csv-overwrite-check.mjs
node connector/scripts/batch-folder-check.mjs
npm --prefix connector run doctor:unregistered
mkdir -p /tmp/mtrack-check-local
cat > /tmp/mtrack-check-local/local-mcp.json <<EOF
{
  "servers": [{
    "name": "mtrack-local",
    "command": "/bin/bash",
    "args": ["$PWD/connector/scripts/run-mtrack-mcp.sh"],
    "env": {
      "MTRACK_ROOT": "$PWD",
      "MTRACK_PYTHON": "$MTRACK_PYTHON"
    }
  }]
}
EOF
cat > /tmp/mtrack-check-local/config.toml <<EOF
[sandbox]
user_read_paths = ["$PWD"]
EOF
node connector/scripts/install-local.mjs --check \
  --config /tmp/mtrack-check-local/local-mcp.json \
  --toml /tmp/mtrack-check-local/config.toml
npm --prefix connector run smoke:app -- fixtures/float-bundle.v1.json
npm --prefix connector run smoke:identity
node connector/scripts/no-detections-caveat-check.mjs
node viewer/integrity-check.mjs
node viewer/smoke.mjs
node viewer/seam.mjs connector/fixtures/minimal-bundle.v1.json connector/fixtures/float-bundle.v1.json
node viewer/save-seam.mjs examples/viewer-demo.html
node viewer/palette-check.mjs
node viewer/precision-check.mjs
node viewer/fmtsig-twins-check.mjs
node viewer/plots-check.mjs examples/viewer-demo.html
node viewer/controls-check.mjs examples/viewer-demo.html
node viewer/marks-check.mjs --python "$(command -v python)" examples/viewer-demo.html
node --test viewer/marks-drawing-check.mjs
python -m mtrack synth --preset crowded --frame-interval-s 6 -o /tmp/mtrack-trust-crowded --html /tmp/mtrack-trust-withheld.html
python scripts/write_old_format_page.py /tmp/mtrack-trust-old.html
python -m mtrack synth --preset easy -o /tmp/mtrack-trust-easy
python scripts/write_trust_variant_page.py unreadable /tmp/mtrack-trust-easy/result.json /tmp/mtrack-trust-unreadable.html
python scripts/write_trust_variant_page.py eventswithheld /tmp/mtrack-trust-easy/result.json /tmp/mtrack-trust-eventswithheld.html
node viewer/trust-check.mjs usable:examples/viewer-demo.html withheld:/tmp/mtrack-trust-withheld.html old:/tmp/mtrack-trust-old.html unreadable:/tmp/mtrack-trust-unreadable.html eventswithheld:/tmp/mtrack-trust-eventswithheld.html
MTRACK_PYTHON="$(command -v python)" \
  node kymograph-viewer/smoke.mjs --fixtures /tmp/mtrack-kymograph-smoke
python -m mtrack synth --preset easy -o /tmp/mtrack-events-easy --html /tmp/mtrack-events-comet.html
node viewer/events-check.mjs comet:/tmp/mtrack-events-comet.html labelled:examples/viewer-demo.html --python "$(command -v python)"
node viewer/area-key-check.mjs /tmp/mtrack-events-comet.html
python -m mtrack kymograph /tmp/mtrack-events-easy/movie.tif --mode auto -o /tmp/mtrack-kymo-auto.json --html-output /tmp/mtrack-kymo-auto.html
node kymograph-viewer/lines-check.mjs /tmp/mtrack-kymo-auto.html
node kymograph-viewer/move-check.mjs /tmp/mtrack-kymo-auto.html
node kymograph-viewer/text-check.mjs /tmp/mtrack-kymo-auto.html
node connector/scripts/kymograph-reply-check.mjs /tmp/mtrack-kymo-auto.json auto
python scripts/e2e_smoke.py --out /tmp/mtrack-e2e-review
node viewer/assistant-review-check.mjs /tmp/mtrack-e2e-review/e2e_viewer.html
node viewer/new-track-check.mjs --python "$(command -v python)" /tmp/mtrack-e2e-review/e2e_viewer.html
node viewer/pixel-centre-check.mjs --python "$(command -v python)"
node viewer/comet-key-check.mjs --python "$(command -v python)"
node viewer/ring-label-check.mjs
node viewer/gallery-smoke.mjs --out /tmp/mtrack-gallery-check
node viewer/region-smoke.mjs examples/demo/region-context/region-context.html
node viewer/words-check.mjs
node viewer/canvas-text-check.mjs
npm --prefix connector audit --omit=dev --audit-level=moderate
npm --prefix .github/release-tools audit --omit=dev --audit-level=moderate
```

Run `test:onboarding` before installing dependencies. Build the assets and
the connector before running the browser and connector regressions. The
`git diff --exit-code` commands compare rebuilt assets with the tracked Python
modules. The fixture checks compare regenerated bytes with committed fixtures,
including the float fixture used to verify result identity in the viewer.

`install-local --check` uses the temporary registration and sandbox config
above. For an existing Claude Science installation, run it without flags to
check that host's registration.

Compare the generated artifacts' `source_tree_sha256` and
`parameter_profile_sha256` with the committed values on every stack. Both
must match. Two fresh builds must reproduce each other and pass the semantic
checks. Require the committed bytes to match on the recorded runtime stack
(Python version and implementation, platform, mtrack version, and dependency
versions).

For the synthetic tour, compare the source execution identity first, then
check the source HTML hash and byte count on the recorded stack. On a
different stack only the committed byte comparison may skip. If the tour
source changes, use the capture commands in its manifest to regenerate the
recordings and record the new hashes and execution identity.

The four curation screenshots that `docs/CURATION.md` embeds
(`docs/images/curation-help.png`, `curation-mode-on.png`,
`curation-merge-refused.png` and `curation-resume.png`) come from the same e2e
viewer. Regenerate them with
`node viewer/curation-shots.mjs out/e2e/e2e_viewer.html <outdir>` and copy
those four into `docs/images/`.

Two checks hold the viewer's growth population to the real control neuron and
need its movie, which a clean checkout does not have (`data/` is git-ignored).
The first command fetches it:

```bash
python scripts/fetch_demo_movies.py --movie DMSO_220412_cell0004_after.ome.tif
python -m mtrack track data/demo/neurons/DMSO_220412_cell0004_after.ome.tif \
  -o /tmp/mtrack-neuron.json --csv /tmp/mtrack-neuron \
  --viewer-bundle /tmp/mtrack-neuron.viewer.json
node viewer/ring-label-check.mjs --tracks /tmp/mtrack-neuron_tracks.csv \
  --segments /tmp/mtrack-neuron_segments.csv
node viewer/growth-population-check.mjs /tmp/mtrack-neuron.viewer.json
```

`ring-label-check.mjs` checks track counts in the viewer key. With no
arguments, it uses a fixture shaped like the control neuron.
`growth-population-check.mjs` checks that Stats, Plots, CSV exports and the
summary count the same growth segments.

The assistant review check must show that confirm and decline decisions
reach the saved curation log and ground truth. The gallery and region checks
open the committed examples. All browser runs must report zero external
requests. The kymograph smoke covers sampled, partially calibrated, comet and
Python-reviewed records, tamper rejection, and a 390-pixel Claude Science panel.
Production builds include both viewer assets, the tracking page template and
third-party licence notices.

## 3. Plugin artifact

```bash
npm --prefix .github/release-tools ci
.github/release-tools/node_modules/.bin/claude plugin validate --strict .claude-plugin/plugin.json
.github/release-tools/node_modules/.bin/claude plugin validate --strict .
python scripts/check_release_metadata.py
python scripts/build_plugin.py --verify-determinism
```

Use the pinned Claude Code 2.1.325 validator. Its version must match the runtime
minimum in `RELEASE_REQUIREMENTS.json`. The build uses the locked local
executable, an explicit absolute `MTRACK_CLAUDE_BIN`, or the same pinned
version on `PATH`.

`--verify-determinism` requires two independent scratch builds to match the
release ZIP byte for byte. Allow about 20 seconds for the additional builds.
The builder starts the packaged server and calls `mt_summarize` over MCP. It
also installs and verifies the plugin with temporary host settings. A passing
build writes `dist/mtrack-plugin/`, the versioned plugin ZIP, and its SHA-256
sidecar.

Verify the checksum from inside `dist/`.

```bash
(cd dist && shasum -a 256 -c mtrack-0.1.1.claude-plugin.zip.sha256)
```

If the archive or sidecar is missing after an interruption, rerun the build.

For local marketplace testing after the build:

```bash
claude plugin marketplace add ./dist/mtrack-plugin --scope local
claude plugin install mtrack@mtrack-tools --scope local --config python_path=auto
```

Reload plugins or open a new Claude session to verify tool discovery.
Verify the embedded viewer by opening an artifact in Claude Science.

## 4. Licence, attribution, and publication

Run the static and supply-chain gate before publication. `gitleaks` must be
8.30.1 and `shellcheck` must be 0.11.0; CI downloads those exact release
archives and verifies the SHA-256 digests embedded in
`.github/workflows/release-gates.yml`. Install the Python tools only in a
disposable environment:

```bash
STATIC_ENV=/tmp/mtrack-static-tools
python -m venv "$STATIC_ENV"
"$STATIC_ENV/bin/python" -m pip install \
  --disable-pip-version-check -r .github/static-tools.txt
test "$(gitleaks version)" = "8.30.1"
shellcheck --version | grep -F "version: 0.11.0"
test "$("$STATIC_ENV/bin/zizmor" --version)" = "zizmor 1.28.0"
test "$("$STATIC_ENV/bin/cffconvert" --version)" = "2.0.0"
"$STATIC_ENV/bin/python" scripts/check_structured_files.py
"$STATIC_ENV/bin/python" scripts/check_readme_numbers.py
# Not in $STATIC_ENV: this one imports mtrack.datasets, which needs numpy.
python scripts/check_dataset_sizes.py
"$STATIC_ENV/bin/python" scripts/check_release_doc.py
"$STATIC_ENV/bin/python" scripts/release_safety_smoke.py
"$STATIC_ENV/bin/cffconvert" --validate
git ls-files --cached --others --exclude-standard -z -- \
  '*.sh' '*.bash' '*.zsh' | xargs -0 shellcheck
"$STATIC_ENV/bin/zizmor" --offline --persona auditor \
  --strict-collection .github/workflows
gitleaks git --log-opts=--all --redact --no-banner --no-color --timeout=300 .
python scripts/gitleaks_worktree.py
git diff --check
```

- The wheel and plugin contain `LICENSE`, `NOTICE`, and applicable generated
  third-party bundle notices.
- No movie bytes from policy, non-commercial, unknown, private, or unpublished
  datasets are present.
- `THIRD_PARTY_DATA.md`, registry attribution, README captions, and demo
  manifests agree.
- The README's release-gate table matches the committed score snapshot.
- The PyPI long description gives the package install command and a quickstart
  that generates its own synthetic input.
- Secret scans and dependency audits pass.
- Package, plugin and changelog versions agree. Scientific results carry the
  version, source and parameter-profile digests, and dependency versions.
- The release commit has a clean checkout and a valid execution receipt.

```bash
python scripts/check_release_metadata.py --require-clean-source
```

Check the publication URLs and confirm that the repository, issue tracker,
private vulnerability reporting and PyPI project are reachable by the release
audience.

```bash
python scripts/check_release_metadata.py --require-publication-urls
```

Before tagging, push the intended release commit to `main` and confirm that
every job in `release-gates` passes. For 0.1.1, use the intended UTC tag date in
`CHANGELOG.md` and `CITATION.cff`. Set the citation message and README citation
paragraph to cite the released software version. Check the release metadata
together.

```bash
RELEASE_DATE=YYYY-MM-DD
grep -Fqx "## 0.1.1 — ${RELEASE_DATE}" CHANGELOG.md
test "$(python -c 'import yaml; print(yaml.safe_load(open("CITATION.cff"))["date-released"])')" = "${RELEASE_DATE}"
```

If the intended UTC tag date changes, update the release date and confirm CI
on the corrected commit before creating `v0.1.1`.
