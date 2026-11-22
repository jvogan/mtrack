# Any MCP host

mtrack's `mt_*` tools run as a local MCP server over stdio, so any host that
starts a stdio server can use them: Claude Code, Codex, or another MCP client.

## What you need

- macOS or Linux with `/bin/bash`
- Python 3.10 or newer
- Node.js 22.12 or newer
- A writable checkout: the install writes `python/src/mtrack.egg-info` into it

## Build once

From the repository root:

```bash
python3.12 -m venv .venv    # or the python3.X of any Python 3.10 or newer
.venv/bin/python -m pip install -e 'python[microscope]'
node viewer/build.mjs
npm --prefix connector ci
npm --prefix connector run build
```

## Register the server

Give the host this entry, with `/abs/mtrack` replaced by the checkout's
absolute path (`pwd -P` in the repository root prints it):

```json
{
  "mcpServers": {
    "mtrack": {
      "command": "/bin/bash",
      "args": ["/abs/mtrack/connector/scripts/run-mtrack-mcp.sh"],
      "env": {
        "MTRACK_ROOT": "/abs/mtrack",
        "MTRACK_PYTHON": "/abs/mtrack/.venv/bin/python"
      }
    }
  }
}
```

### Claude Code

Save the entry as a JSON file outside the checkout, for example
`/abs/mtrack-mcp.json`, and start Claude Code from the repository root:

```bash
claude --mcp-config /abs/mtrack-mcp.json --strict-mcp-config --plugin-dir "$(pwd)"
```

`--plugin-dir` loads the skill from the checkout, and `--strict-mcp-config`
limits Claude Code to the servers in that file. To install mtrack as a plugin
instead, build the plugin ZIP ([INSTALL.md](INSTALL.md) §2.0).

### Codex

Run `node scripts/setup_codex.mjs --codex-home "$HOME/.codex" --install`, which
adds this server to Codex's `config.toml`. Without `--install` it prints the
entry and writes nothing ([CODEX_QUICKSTART.md](CODEX_QUICKSTART.md)).

### Claude Science

Run `node scripts/setup_claude_science.mjs`
([CLAUDE_SCIENCE_QUICKSTART.md](CLAUDE_SCIENCE_QUICKSTART.md)).

## Give the assistant the skill

The server sends short instructions when the host connects. The full guide is
`skills/microtubule-tracking/SKILL.md`. Claude Code loads it with
`--plugin-dir`, and Codex started in the checkout reads `AGENTS.md`, which
points to it. For any other host, paste that file, without its `---` header,
as the system prompt or the first message.

## How you know it worked

Ask the assistant:

```text
Call mt_dataset_catalog.
```

The reply begins `18 of 18 datasets match; showing 1–8.`

## The first thing to ask

Fetch one demo neuron movie into `data/demo` (a 45 MB download):

```bash
.venv/bin/python scripts/fetch_demo_movies.py \
  --movie DMSO_220412_cell0004_after.ome.tif
```

Without `--movie` the script fetches all twelve neuron movies and the z-stack
(625 MB); `--only neurons` or `--only zstack` fetches one set. Sizes and times
are in [the install guide](INSTALL.md#demo-movies).

Then ask:

```text
Track the EB3 comets in data/demo/neurons/DMSO_220412_cell0004_after.ome.tif and tell me the growth rate.
```

Expect 19.8 µm/min ±4%, usable. For your own movie, give its absolute path,
the marker, and the pixel size and frame interval when the file does not
record them.

## Where results are saved

Each run writes a folder under `out/mtrack-results/` in the checkout, and the
reply lists its files. To keep results elsewhere, add `MTRACK_DATA_HOME` to the
entry's `env` with an absolute folder the server can write; results then go to
its `results` subfolder. Ask for the viewer to see the tracks:
`mt_export_viewer` writes a self-contained `.html` page and names it.

## When it fails

- **Every call fails, and the host's log shows
  `[mtrack] Missing or unsafe built file: …`.** A build step was skipped: run
  "Build once" again and restart the host.
- **The install stops with `could not create 'src/mtrack.egg-info'`.** The
  checkout is read-only. [INSTALL.md](INSTALL.md#6-troubleshooting) gives the
  copy to install from.
- **`[mtrack] MTRACK_ROOT (…) does not match this checkout (…)`.** The
  checkout moved, or `MTRACK_ROOT` holds another path. Put the checkout's
  absolute path in `args` and `MTRACK_ROOT`.
- **`The results folder … is not safe to use; set MTRACK_DATA_HOME to choose
  another.`** mtrack writes only to a folder that you own and no other user
  can open. Set `MTRACK_DATA_HOME` to such a folder. With `MTRACK_DATA_HOME`
  or `MTRACK_OUTPUT_ROOTS` set, mtrack never falls back to a temporary
  folder.
- **A reply names a results folder in the system's temporary space.** The
  checkout cannot be written, so mtrack saved there. A restart of the computer
  can empty that folder: copy the runs you need, or set `MTRACK_DATA_HOME`.
