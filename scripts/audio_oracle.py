"""Independent, deterministic PCM fixture and full-frame RIFF sample oracle.

No application/adapter code participates in this oracle. The original waveform
is MIT-licensed acceptance material, not a final promotional soundtrack.
"""

from __future__ import annotations

import hashlib
import math
import struct
import wave
from pathlib import Path

RATE = 48_000
FRAMES = 48_000
CHANNELS = 2
GUARD_FRAMES = 512
MAX_SAMPLE_ERROR = 1e-6
MAX_WAV_BYTES = 8 * 1024 * 1024


def pcm_frame(index):
    """400/600 Hz integer triangle tones, hard L/R, with silent boundaries."""
    if index < GUARD_FRAMES or index >= FRAMES - GUARD_FRAMES:
        return (0, 0)

    def triangle(period, amplitude):
        position = index % period
        return (
            -amplitude + (4 * amplitude * position) // period
            if position < period // 2
            else 3 * amplitude - (4 * amplitude * position) // period
        )

    return triangle(120, 8192), triangle(80, 4096)


def write_original(path):
    path = Path(path)
    data = b"".join(struct.pack("<hh", *pcm_frame(index)) for index in range(FRAMES))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(CHANNELS)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(data)
    return {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "frames": FRAMES,
        "channels": CHANNELS,
        "rate": RATE,
        "duration_seconds": FRAMES / RATE,
        "license": "MIT; original integer triangle test signal authored for this case",
    }


def decode_wav(path):
    """Read bounded PCM16 or IEEE-float32 RIFF, including extensible headers."""
    raw = Path(path).read_bytes()
    if not 44 <= len(raw) <= MAX_WAV_BYTES or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError("bounded little-endian RIFF/WAVE required")
    if struct.unpack_from("<I", raw, 4)[0] + 8 != len(raw):
        raise ValueError("RIFF length differs from the physical file")
    fmt, pcm = None, None
    offset = 12
    while offset < len(raw):
        if offset + 8 > len(raw):
            raise ValueError("truncated RIFF chunk header")
        chunk, size = raw[offset : offset + 4], struct.unpack_from("<I", raw, offset + 4)[0]
        start, end = offset + 8, offset + 8 + size
        if end > len(raw):
            raise ValueError("truncated RIFF chunk")
        if chunk == b"fmt ":
            if fmt is not None or size < 16:
                raise ValueError("one complete format chunk is required")
            encoding, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", raw, start)
            if encoding == 0xFFFE:
                if size < 40 or struct.unpack_from("<H", raw, start + 16)[0] < 22:
                    raise ValueError("truncated extensible WAV format")
                guid = raw[start + 24 : start + 40]
                if guid[2:] != bytes.fromhex("000000001000800000aa00389b71"):
                    raise ValueError("unknown extensible WAV subformat")
                encoding = struct.unpack_from("<H", guid)[0]
            fmt = {"encoding": encoding, "channels": channels, "rate": rate, "bits": bits}
            if not channels or align != channels * (bits // 8) or byte_rate != rate * align:
                raise ValueError("inconsistent WAV frame geometry")
        elif chunk == b"data":
            if pcm is not None:
                raise ValueError("multiple WAV data chunks are outside this case")
            pcm = raw[start:end]
        offset = end + (size & 1)
    if offset != len(raw) or fmt is None or pcm is None:
        raise ValueError("complete format/data chunks required")
    if (fmt["encoding"], fmt["bits"]) == (1, 16):
        samples = [row[0] / 32768.0 for row in struct.iter_unpack("<h", pcm)]
    elif (fmt["encoding"], fmt["bits"]) == (3, 32):
        samples = [row[0] for row in struct.iter_unpack("<f", pcm)]
    else:
        raise ValueError("only PCM16/IEEE-float32 belongs to this acceptance contract")
    if len(samples) % fmt["channels"] or not all(math.isfinite(value) for value in samples):
        raise ValueError("partial or nonfinite audio frames")
    fmt.update(frames=len(samples) // fmt["channels"], bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    return fmt, samples


def inspect_authored_audio(path, *, require_float=False):
    info, samples = decode_wav(path)
    if (info["rate"], info["channels"], info["frames"]) != (RATE, CHANNELS, FRAMES):
        raise ValueError("authored one-second 48kHz stereo frame geometry differs")
    if require_float and (info["encoding"], info["bits"]) != (3, 32):
        raise ValueError("this native bounce must retain IEEE-float32 samples")
    expected = [sample / 32768.0 for index in range(FRAMES) for sample in pcm_frame(index)]
    differences = [abs(actual - wanted) for actual, wanted in zip(samples, expected, strict=True)]
    maximum = max(differences, default=0.0)
    if maximum > MAX_SAMPLE_ERROR:
        raise ValueError(f"full-frame sample error {maximum} exceeds predeclared {MAX_SAMPLE_ERROR}")
    peaks = [max(abs(value) for value in samples[channel::CHANNELS]) for channel in range(CHANNELS)]
    return dict(
        info,
        sample_count=len(samples),
        maximum_sample_error=maximum,
        maximum_allowed_sample_error=MAX_SAMPLE_ERROR,
        rms_error=math.sqrt(sum(error * error for error in differences) / len(differences)),
        channel_peaks=peaks,
        peak_dbfs=20 * math.log10(max(peaks)),
        all_samples_compared=True,
        silent_boundary_frames=GUARD_FRAMES,
    )
