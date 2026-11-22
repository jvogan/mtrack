# Security policy

## Reporting

Report a suspected vulnerability privately through GitHub: on the
repository's **Security** tab, choose **Report a vulnerability**. mtrack
publishes no maintainer email address.

Include the affected version or commit, the smallest safe reproduction, impact,
and whether untrusted files or a sandbox escape are required. Please do not
attach proprietary or unpublished movies; a synthetic fixture is preferred.

Do not open a public issue containing exploit details, private microscopy data,
credentials, or patient/research identifiers.

## Supported version

Until 1.0, the latest tagged release is supported. Untagged commits and older
tags receive fixes only when those fixes are included in the latest tag.
Before the first tag, fixes go to `main`.

## Security boundaries

The highest-risk surfaces are untrusted result/viewer/curation JSON, microscopy
container parsing, output-path replacement, MCP child-process execution,
browser sprite decoding, and plugin installation. The viewer is designed to
make no network requests. The connector must use argument-array process
spawning, bounded input/output, canonical result identities, and atomic
destination replacement. Connector-managed child-process destinations must
refuse symbolic-link leaves and pre-existing hard links before spawning,
because a direct writer could otherwise mutate every name for that inode. The
connector's child-process freshness checks and installer config commits bind
device/inode/size plus nanosecond mtime and ctime; millisecond mtime alone does
not reveal a same-size restored-time rewrite.

## Threat model and accepted limits

mtrack runs on your own machine with your permissions, and the connector runs
the commands an assistant chooses. Every movie, detections table, JSON
document, dataset download and dataset registry is treated as untrusted input.

### What mtrack defends against

- **A file that claims more than it holds.** A TIFF movie or label image is
  refused before decoding when the pixels it would decode exceed 512 MiB and
  4096 times the file's size in bytes, or exceed the decode budget below. A
  video is refused before any frame is decoded, by mtrack or by FFmpeg, when
  the frames its container holds times its frame size exceed the decode
  budget; both numbers come from the container's headers. A download stops at
  the size its registry entry records and at the download ceiling.
- **A file or archive that reaches outside its folder.** An archive member that
  leaves the extraction folder, or a link that resolves outside the dataset
  folder or `~/.claude-science`, is refused. An Olympus `.oif` whose plane
  folder is a link, or holds a plane or settings file that is a link, is
  refused before its reader opens anything.
- **An assistant steered by text in a file.** The connector replaces an
  existing file only when it is an mtrack output of the same kind, refuses
  link destinations and outputs that alias an input, and its JSON readers
  refuse a key repeated in one object. A dataset fetch leaves a file that
  fails verification as it is unless you pass `--force`.
- **Errors that repeat file contents.** The connector returns the tail of
  Python's error output to the assistant. The JSON readers in the connector and
  in Python report a parse failure by byte offset, a foreign `schema` by kind,
  and a repeated key by name only when the name is an mtrack field (the list in
  `python/src/mtrack/_data/document_keys.json`). A file that is not a TIFF is
  refused without quoting its first bytes. A TIFF whose metadata names other
  files is refused with at most three of those names, each cut to 80
  characters. A refused detections table is
  described by column and 0-based row, never by a cell. A refusal that quotes
  a file anywhere else is a bug; report it as above.

### What mtrack does not defend against

- **Another process that writes to the same folders during a run.** Each path
  check happens before the write it guards, so a process that swaps a folder
  for a link in between can redirect the write. Dataset extraction, the
  installer's config commit and the connector's outputs work this way. Run
  mtrack on folders only you can write to.
- **A dataset registry of your own, for what it names.** Its URLs and
  checksums are yours to vouch for. Every download is still held to the
  download ceiling, and a fetch still leaves an existing file that fails
  verification as it is.

### Where the connector writes

Without `MTRACK_OUTPUT_ROOTS`, the connector creates new files wherever your
account can write. Set it in the connector's launch environment to confine
outputs to the folders it lists; a tool call cannot change it. In either mode
the connector replaces only mtrack's own outputs: an existing file whose
content does not identify it as the same kind of mtrack output is left alone.
Two calls to one connector that name the same destination do not both write:
the second is refused while the first is running.

### TIFFs that name other files

A TIFF whose metadata places some planes in other files (multi-file OME,
Micro-Manager, NDTiff) is refused, because the result would record only the
file you named. So is an OME-TIFF whose OME-XML header cannot be parsed safely
(it declares a DTD, or it is not well-formed XML), because mtrack cannot tell
which files it names. Save the movie as one TIFF and load that file.

An Olympus `.oif` keeps its planes in the folder beside it named
`<file>.oif.files`, and mtrack reads them only from there: that folder must be
a real folder, and each `.tif` and `.pty` file in it a regular file, not a
link. The result's source SHA-256 covers the `.oif` file and every `.tif` and
`.pty` file of that folder, in name order (`params.load.source_files` states
the rule and the count), so a changed plane changes the digest.

### Limits and their overrides

Each row is a limit that can refuse an input, its default, and the setting that
changes it. "Largest honest input" is read on a 16 GB machine with the defaults.

| Limit | Default | Override | Largest honest input, and what to do when one is refused |
|---|---|---|---|
| Decode budget: the pixels one movie load decodes plus its float32 copy and one plane of a Z projection; for region labels, the labels plus 3 bytes a pixel and a copy of the labels, which region assignment makes | this machine's physical memory | `MTRACK_MAX_DECODE_BYTES` | 500 frames of a 2048 x 2048, 16-bit movie need 12.6 GB, which fits. Only the selected frames, channel and Z plane are read, so a longer movie loads in pieces with `--frames` or `--max-frames` (`frame_range` in Python). That holds for one page per plane (ImageJ hyperstacks, OME-TIFF) and for uncompressed stacks stored in one block (Fiji stacks over 4 GiB, MetaMorph `.stk`). A compressed stack stored in one block is decoded whole; save it again with one page per plane (Fiji: File > Save As > Tiff). |
| TIFF compression ratio, for decodes above 512 MiB | 4096 decoded bytes per file byte | none | Camera noise keeps a real movie far below it. A label image saved with zstd or LZMA can pass it; save the labels again uncompressed or with zlib (deflate) compression. |
| One JSON document read by Python (results, bundles, curation logs, region and gallery files) | 256 MiB and 25,000,000 JSON values | `MTRACK_MAX_INPUT_BYTES` and `MTRACK_MAX_JSON_VALUES` | A result for 2,000 frames with 150 comets each (300,000 detections, 270,000 linked points) is 105 MB and 5.1 million values. The bytes limit is reached first, near 760,000 detections. `write_result` warns when it writes a file over either default and names the setting that admits it. Writing the result without detections (`--no-detections`) removes about half of it. |
| One JSON document read by the connector | 256 MiB and 25,000,000 JSON values | `MTRACK_MAX_INPUT_BYTES`, at most 512 MiB, and `MTRACK_MAX_JSON_VALUES` | The same 105 MB result reads in about 7 s at 1.2 GB of memory. A read needs about 9.5 bytes of memory per file byte, so above about 400 MiB also raise Node's heap (`NODE_OPTIONS=--max-old-space-size=...`). Run `mt_track` with `omit_detections`, or raise the variables. |
| One dataset download | 4 GiB, whatever the entry declares | `MTRACK_MAX_DOWNLOAD_BYTES` | Set the variable to at least the file's size. The largest shipped download is 1.05 GB. |
| Kymograph record | 8,000,000 sampled cells per region, 12,000,000 in total | none | About 7,800 frames along a 1,024 px line reach the per-region limit. Shorten the line or the frame range. |
| Movie frames a gallery tile reads from one bundle | 2 GiB decoded | none | Export the bundle again with fewer frames (`max_frames`) or smaller tiles (`max_side_px`). |
| Supplied detections table | 5,000,000 rows, 1,600,000,000 bytes | none | Drop the columns mtrack does not read, or split the movie and its table into shorter runs. |

Set the variables in the environment that runs mtrack. For the connector, put
them in its registration's `env`. The connector reads `MTRACK_MAX_INPUT_BYTES`
and `MTRACK_MAX_JSON_VALUES` itself and passes them, `MTRACK_MAX_DECODE_BYTES`
and `MTRACK_MAX_DOWNLOAD_BYTES` to Python. When Python runs overlap, the
connector gives a run started beside others the decode budget divided by the
number running; a run alone gets all of it. Runs already started keep the
share they got, so the total can exceed the budget: two runs started one
after the other can claim 1.5 times it, three 1.83 times. Every Python child
counts, including short calls that decode no movie.

### Dataset checksums

Four of the five dataset checksums pinned on 2026-11-13 rest on one download
each: `ssbd-11740-venus-eb1`, `biostudies-jcbd-201412075-fig1e`,
`biostudies-jcbd-201412075-fig5a` and `fiji-faketracks`. The fifth,
`zenodo-15640817-filament-dataset`, matched a second download and the MD5 that
Zenodo publishes. Each entry's `notes` in the registry say which. A checksum
taken on first use proves the bytes have not changed since; it cannot prove
they were right then.
