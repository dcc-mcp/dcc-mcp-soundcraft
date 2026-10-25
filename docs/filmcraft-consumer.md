# SoundCraft WAV consumer qualification

This optional case adds a real FilmCraft consumer to the already qualified
SoundCraft result. It uses the existing `dcc-mcp/dcc-mcp-filmcraft` adapter at
`b2109ba45833438aadea935401e536dc6f74bc0e`, not a second implementation. The adapter
repository is public; this independent SoundCraft candidate repository is private.
No private SoundCraft source or evidence needs to be pushed to FilmCraft.

The producer's delivered commit `d9bb1aeeae4e925e86dbf9752c62c8326eaa98a8`, original
input, audio oracle and qualification report remain unchanged. The new case
accepts only the retained 384,116-byte native bounce with SHA-256
`dc860b5c61659e920d84a004ac14d374a7afa728be293c03fa8519917cf3c093`.
It is original MIT-licensed acceptance audio, not a promotional soundtrack.

## Declared scope and acceptance

`scripts/filmcraft_consumer.py` first checks the exact adapter commit, unchanged
tracked source, official CLI hash and the input's complete 96,000-sample oracle.
It then publishes a Core AssetSync revision, rejects a stale revision, materializes
the exact bytes, and launches the existing FilmCraft MCP adapter with an explicit
`--mode native`. The official MCP SDK transports every consumer operation through
FilmCraft's existing typed Core registry. No direct upstream call, generic command,
browser, desktop, Playwright, FFmpeg or audio device is part of this case.

The actual workflow imports the WAV, creates an audio sequence, inspects its
item/clip IDs and source/timeline range, saves `.fcproj`, reopens it in the same
owned process and independently checks the persisted sequence. Schema 15 project
readback must identify one online, proxy-free, audio-only Float32 48 kHz stereo
source of exactly one second, one audio clip at sample zero, unity gain, forward
playback, no video clip and no extra media item. FilmCraft's reviewed
`Project::make_track_item` snaps audio placement to the default sequence's
24000/1001 frame grid: 24 frames last 1.001 seconds, so the exported WAV must have
exactly 48,048 frames with 48 trailing frames of exact silence. The source's
48,000 frames are never rewritten or resampled. Both source/timeline ranges and
this padding are checked explicitly. The underlying imported media must retain
the exact producer file hash.

The [machine contract](filmcraft-consumer-contract.json) records the source file
hashes and the actual Rust integer operations. A second is 254,016,000,000 ticks.
`frame_index` floors to 23; ceiling frame boundaries are 243,675,432,000 and
254,270,016,000 ticks. `snap_nearest` chooses the upper boundary because its
254,016,000-tick distance is smaller than the lower boundary's 10,340,568,000
ticks. `AudioOut` then floors `254270016000 * 48000 / 254016000000` to 48,048
sample frames. These values are calculated before execution; no floating-point
time calculation or post-result duration tolerance is used.

The actual v0.12.0 migration table in `crates/format/src/lib.rs` writes schema 15;
its own `schema_version_matches_table` test asserts 15. The upstream project-file
documentation still illustrates schema 13. This qualification pins the code's
actual schema, not that stale documentation example.

FilmCraft's existing WAV exporter defaults to PCM16. The case independently
compares every original decoded sample and every declared silent padding sample
with the unchanged `1e-6` maximum sample error ceiling; it does not compare the PCM16
container hash against the Float32 input or claim a general bit-depth guarantee.
This low-peak integer-authored fixture is deliberately suitable for that
comparison. No H.264/AAC or perceptual/lossy acceptance is declared.

Every native operation records an attempted call and its raw result before
assertions. Unknown outcomes are retained and never replayed. Reports explicitly
separate same-process results from cross-process support.

## Remaining cross-process gap

FilmCraft b210's `reopen_project` accepts only its current `NativeSession._saved`
handles. Its `start()` creates a new private directory and `close()` permanently
revokes that native session. The CLI exposes no operator startup-project option
through this adapter. Therefore the present case reports
`fresh_process_reopen.run=false` and
`complete_fresh_process_chain_passed=false`, even if its declared same-process
scope passes. It must not be described as cross-restart media relinking.

A smaller future adapter change than arbitrary bundle import is an explicit
owned-save restart operation: require a clean project, a current `_saved` handle,
unchanged project/media hashes and no active jobs; close and prove the original
child exited; initialize a fresh child in that same operator-owned private
workspace; then open only that previously verified save. Failure or uncertainty
must revoke the operation without retry. This proposal belongs to FilmCraft's
owner and is not implemented by bypassing its adapter in this test.

## Run only in audited Linux CI

The native CI job runs the unchanged SoundCraft nine-call qualification first,
then consumes that same run's `fresh-reopen/reopened-mix.wav` after its exact hash
check. It needs no cross-run artifact, expiry-sensitive fixture, new credential,
private cross-repository permission or committed binary fixture. The existing
public FilmCraft adapter is checked out at its reviewed commit with persisted
checkout credentials disabled. The job remains CLI-only throughout.

Install this adapter's ordinary dependencies and FilmCraft's base Python package,
without FilmCraft's `browser` or `dev` extras. Check out the existing FilmCraft
repository at the exact commit above, fetch its already pinned official Linux
v0.12.0 CLI using `scripts/fetch_filmcraft_consumer_runtime.py --output runtime/filmcraft-consumer`, and supply the
preserved SoundCraft WAV from the prior verified evidence artifact:

```sh
python scripts/filmcraft_consumer.py \
  --input-wav /operator-owned/prior-evidence/create/original-mix.wav \
  --filmcraft-source /operator-owned/filmcraft-exact-checkout \
  --filmcraft-cli /operator-owned/runtime/filmcraft-consumer/filmcraft-cli \
  --output evidence/filmcraft-consumer
```

The CLI must hash to
`05982fe44214f6174ffb54166d100e2362cf90811f2480235f3ecbaa0a3a75c2`.
The vendor is official `storytold/filmcraft` v0.12.0, source
`274c4cf85ba638d4b6f867d97ca3f6478a993c8d`, archive SHA-256
`ddff0a2ec0d89e5e9e65644ed724b5b79959600b1602fd4ea6653b5a54bf88fd`.
Root code is MIT OR Apache-2.0; NOTICE, embedded fonts, trademarks and component
terms remain separate. This case packages no vendor executable or font, creates
no publisher/credential and makes no release or redistribution claim.

The fetcher uses only `gh api` and `gh release download` for GitHub access. It
checks the tag commit and original source license/NOTICE bytes, exact archive
length/hash and official checksum-file length/hash before extracting only the
single bounded regular CLI member. The CLI hash is checked again by the consumer
before execution. The GitHub token is scoped to the fetch step; the FilmCraft
adapter subprocess receives a separate environment without that token.
