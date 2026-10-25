"""Bounded RIFF PCM admission; no decoder, devices, plug-ins or network access."""

from __future__ import annotations

import math
import struct

MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_SECONDS = 120
SAMPLE_RATES = {44100, 48000, 96000}


def inspect_wave(data: bytes) -> dict:
    if not 44 <= len(data) <= MAX_AUDIO_BYTES or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("only bounded little-endian RIFF WAVE is admitted")
    if struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
        raise ValueError("RIFF length must match the complete regular file")
    offset, fmt, payload = 12, None, None
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("truncated RIFF chunk")
        kind, size = data[offset : offset + 4], struct.unpack_from("<I", data, offset + 4)[0]
        start, end = offset + 8, offset + 8 + size
        if end > len(data):
            raise ValueError("RIFF chunk escapes the file")
        if kind == b"fmt ":
            if fmt is not None or size < 16 or size > 64:
                raise ValueError("one bounded PCM fmt chunk is required")
            fmt = struct.unpack_from("<HHIIHH", data, start)
            if fmt[0] == 0xFFFE:
                # The audited native writer emits WAVE_FORMAT_EXTENSIBLE for
                # every32-bit file. Admit only its exact IEEE-float32 subtype,
                # valid-bit count and mono/stereo channel layout; no decoder
                # or foreign/ambisonic/compressed subtype is selected.
                float_guid = bytes.fromhex("0300000000001000800000aa00389b71")
                if size != 40 or struct.unpack_from("<H", data, start + 16)[0] != 22:
                    raise ValueError("one complete reviewed extensible WAV format is required")
                valid_bits, mask = struct.unpack_from("<HI", data, start + 18)
                if fmt[5] != 32 or valid_bits != 32 or data[start + 24 : start + 40] != float_guid:
                    raise ValueError("extensible WAV must identify exact IEEE-float32 samples")
                if mask not in {0, 4 if fmt[1] == 1 else 3}:
                    raise ValueError("extensible WAV channel mask is outside the mono/stereo profile")
                fmt = (3, *fmt[1:])
        elif kind == b"data":
            if payload is not None:
                raise ValueError("one data chunk is required")
            payload = memoryview(data)[start:end]
        offset = end + (size & 1)
    if offset != len(data) or fmt is None or payload is None:
        raise ValueError("complete fmt/data chunks are required")
    code, channels, rate, byte_rate, align, bits = fmt
    if (code, bits) not in {(1, 16), (3, 32)} or channels not in {1, 2} or rate not in SAMPLE_RATES:
        raise ValueError("only mono/stereo 16-bit PCM or 32-bit float at reviewed rates is admitted")
    if align != channels * bits // 8 or byte_rate != rate * align or len(payload) % align:
        raise ValueError("inconsistent PCM alignment/rate")
    frames = len(payload) // align
    if not 0 < frames <= rate * MAX_SECONDS:
        raise ValueError("audio must contain at most 120 seconds")
    if code == 3:
        for (sample,) in struct.iter_unpack("<f", payload):
            if not math.isfinite(sample) or abs(sample) > 1:
                raise ValueError("float PCM must be finite and inside [-1,1]")
    return {
        "format": "pcm16" if code == 1 else "float32",
        "channels": channels,
        "sample_rate": rate,
        "frames": frames,
        "bits": bits,
    }
