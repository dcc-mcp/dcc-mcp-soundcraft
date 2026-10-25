---
name: soundcraft-core
description: Discover official SoundCraft MCP schemas and operate a bounded audio-only headless session with native project and PCM WAV readback.
metadata:
  dcc-mcp:
    dcc: soundcraft
    layer: application
    version: "0.1.0.dev0"
    requires_in_process: true
    tools: tools.yaml
    tags: [audio, pipeline]
---

Use this Skill in its selected SoundCraft standalone Core service. It owns a
fresh native CLI/private workspace, with no GUI, audio device or plug-in scan.
Discover native_tools and native_describe before native_call. The reviewed
subset is inspect_session, new_session (blank), import_audio (staged WAV at
sample zero), save_session, open_session (staged audio-only native bundle),
and bounce_mix (explicit sample-zero range, unnormalized32f WAV).

Paths are logical basenames. Operator-selected WAV inputs are bounded mono or
stereo PCM16/float32 at44.1/48/96kHz, at most120seconds. Save handoff.scraft
publishes a new handoff.session/ directory containing editable native JSON
and relative Audio Files/*.wav. Reopen the .scraft and media together in a
fresh process; require missing=[] and independent source/audio sample checks.
Never copy only the JSON and claim the session is portable.

Writes require POSIX no-follow/create-new support. Windows native mutations
are unavailable. Official roots do not provide an OS sandbox. Completed
native errors remain explicit; timeout/EOF/failed publication revoke reuse.
Retain artifacts and never automatically replay edits.

Use Core asset revisions for cross-tool handoffs. Materialized WAV does not
prove FilmCraft/live DCC consumption. Native qualification, desktop acceptance,
broader mixing/plug-ins and binary compatibility remain separate evidence.
