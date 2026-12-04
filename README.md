# DCC-MCP SoundCraft adapter candidate

An independent, unpublished Python package for a bounded SoundCraft audio
workstation workflow. SoundCraft officially targets Avid Pro Tools; this is
an ArtCraft ecosystem audio integration, not a claim of Audition compatibility.
The package reuses released DCC-MCP Core and the official Python MCP SDK.
It does not depend on the paused dcc-mcp-craft package or other product adapters.

## Contents

- [Installation and enablement](#installation-and-enablement)
- [Runtime and service](#runtime-and-service)
- [Reviewed workflow and boundaries](#reviewed-workflow-and-boundaries)
- [Qualification](#qualification)
- [Licensing and publication](#licensing-and-publication)

## Installation and enablement

Use `dccmcp` as the standard command-line entry point for discovering,
installing and enabling DCC-MCP adapters. `dcc-mcp-cli` remains the
compatibility alias for older installations; no manual package copy,
host plug-in registration or shared Runtime modification is the primary path.

```sh
dccmcp dcc-types
dccmcp install --dcc-type soundcraft
dccmcp verify --dcc-type soundcraft --python /path/to/target/python
```

`dccmcp install` builds an auditable plan; add `-x/--execute` only when the
operator accepts that plan. `dcc-mcp-cli` is the compatibility alias for the
same commands. Because this package is unpublished, the catalog does not yet
offer a SoundCraft artifact; the direct qualification commands below are the
current path for reviewers.

SoundCraft is an unpublished review candidate. Its package-level commands
remain available for direct qualification of this adapter:

```sh
python -m pip install -e '.[dev]'
dcc-mcp-soundcraft doctor --cli /audited/path/soundcraft-cli
dcc-mcp-soundcraft serve --cli /audited/path/soundcraft-cli --workspace /owned/audio-output
```

## Runtime and service

Python3.10+ is needed by the official MCP SDK. Reuse the approved shared DCC-MCP
Runtime; no interpreter, daemon or per-product framework is installed here.

```sh
python -m pip install -e '.[dev]'
dcc-mcp-soundcraft doctor --cli /audited/path/soundcraft-cli
dcc-mcp-soundcraft serve --cli /audited/path/soundcraft-cli --workspace /owned/audio-output
```

Doctor only locates a file. It does not start a host or prove executable
provenance. Explicit invalid configuration fails closed. SOUNDCRAFT_CLI and
PATH are independent of other product settings. Optional Launcher installed.json
hints use bounded no-follow/nonblocking reads where supported; they never
install/update or attach. On platforms lacking that read contract use an
explicit CLI instead. Upstream retains its installation/update ownership.

The server is a standalone Core instance, owns a fresh headless native CLI,
and advertises readiness only after the official SoundCraft MCP identity and
live schema handshake. The package registers one soundcraft adapter entry
point and soundcraft-core Skill, with product-namespaced tools. Core owns its
HTTP service, routing, resources and asset revision storage. The official engine
owns editing, rendering and native formats.

## Reviewed workflow and boundaries

Discover/describe live native schemas, then call only inspect_session,
new_session (blank), import_audio, save_session, open_session or bounce_mix.
Generic execute/batch, desktop binding, audio-device playback/recording,
plug-in scan/loading, video and remote services are not exposed.

Inputs are explicit staged logical names: mono/stereo PCM16 or float32 WAV at
44.1/48/96kHz, at most120seconds. Import starts at sample zero. Bounce requires
an explicit bounded sample end and produces a new unnormalized32f WAV.

A native song.scraft save writes adjacent Audio Files media. The adapter
snapshots the audio-only JSON and all admitted relative WAV resources into a
new song.session directory. Reopening stages both JSON and its media into a
fresh owned workspace. Absolute/escaping media, links, special files, missing
or inconsistent media, video, MIDI, instruments, inserts, sends, hardware routes,
elastic audio and automation are outside this first profile. Existing output
names are never replaced. A partial failed publication is retained for diagnosis
and cannot be automatically replayed.

Files require actual POSIX descriptor-relative no-follow/create-new support;
Windows native mutations intentionally fail closed. Official automation roots
are file access restrictions rather than an OS sandbox against other processes.
The SDK is the only protocol reader. A completed native error stays explicit;
timeout, EOF or unverifiable write results revoke reuse without reconnect/replay.

## Qualification

Unit tests use real stdio fixture children and actual Core HTTP/Skills. They
prove adapter behavior, not vendor or GUI behavior. The separate opt-in Linux
case pins SoundCraft v0.13.1 and audits the exact source/licenses/archive/CLI.
It creates an original stereo PCM signal, imports/saves the native project and
media, reopens in a fresh Core/native process, requires missing=[], and compares
every native bounce sample to an independent oracle. Core AssetSync revision,
conflict rejection and materialization are checked using the resulting WAV.
See docs/native-acceptance.md for the explicit case and runtime provenance.

Until that native job actually passes, vendor qualification is pending. No
FilmCraft/live DCC consumer, GUI acceptance, complete mixing surface or binary
format parity is inferred. The next cross-tool consumer must validate the actual
sample/channel/rate/time contract rather than merely receiving a file.

An optional [FilmCraft consumer case](docs/filmcraft-consumer.md) now follows the
same job's exact native bounce through Core AssetSync and the existing FilmCraft
adapter. Its declared scope is same-process project save/reopen and independent
complete PCM readback, including the explicitly calculated 48-frame silent tail
from FilmCraft's default 24000/1001 frame grid. It is pending its own native run
and does not implement cross-process FilmCraft restoration. The original
SoundCraft input, sample error ceiling and producer oracle are unchanged.

## Licensing and publication

Adapter code is MIT. Upstream SoundCraft license/NOTICE and source hashes are
recorded separately; fonts, marks, component codecs and media retain their terms.
No vendor runtime/font/sample library is shipped. The synthetic audio is original.

Version0.1.0.dev0 is a private review candidate. No publisher, credential,
PyPI project, release workflow, upload, release tag or merge is created by this
implementation. Publication and source visibility remain separate review actions.
