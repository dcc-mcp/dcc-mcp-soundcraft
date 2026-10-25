"""The native .scraft resource contract for a small audio-only session profile."""

from __future__ import annotations

import json
import re

from .audio import SAMPLE_RATES

MAX_PROJECT_BYTES = 4 * 1024 * 1024
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
_MEDIA = re.compile(r"Audio Files/[A-Za-z0-9][A-Za-z0-9 _.-]{0,120}\.wav\Z")
_ROOT = set(
    (
        "format_version name sample_rate bit_depth frame_rate timecode_start tempo key_signatures "
        "tracks sources videos busses outputs markers groups auto_names edit next_id comments midi_originals"
    ).split()
)
_TRACK = set(
    (
        "id name kind format color height playlists active_playlist mixer automation view hidden inactive frozen "
        "comments folder folder_open instrument ticks_timebase elastic pinned"
    ).split()
)
_MIXER = set(
    (
        "volume_db pan mute solo solo_safe record_arm input_monitor phase_invert input output inserts sends "
        "automation_mode trim_db vca surround"
    ).split()
)
_SOURCE = set("id name path channels frames sample_rate format time_reference unsaved".split())
_CLIP = set(
    (
        "id name start length content gain_db gain_env fade_in fade_out muted edit_locked time_locked "
        "rating sync_point color auto_name stretch group loop_id"
    ).split()
)


def _object(value, allowed, label):
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(label + " has unreviewed fields")


def _integer(value, minimum, maximum, label):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(label + " is outside the reviewed bound")


def parse_project(data: bytes) -> tuple[dict, list[str]]:
    if not 1 <= len(data) <= MAX_PROJECT_BYTES:
        raise ValueError("session JSON must be at most 4 MiB")

    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise ValueError("duplicate session JSON key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("nonfinite session JSON is refused")

    try:
        project = json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid bounded UTF-8 session JSON") from exc
    _object(project, _ROOT, "session")
    if project.get("format_version") != 1 or project.get("sample_rate") not in SAMPLE_RATES:
        raise ValueError("only reviewed format_version1/sample rates are admitted")
    outputs = project.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != 1:
        raise ValueError("one stereo main output is required by this profile")
    _object(outputs[0], {"name", "first_channel", "format"}, "main output")
    if outputs[0].get("format") != "Stereo" or outputs[0].get("first_channel") != 0:
        raise ValueError("only the default stereo main output is admitted")
    for key in ("videos", "busses", "midi_originals"):
        if project.get(key):
            raise ValueError("video, bus and MIDI resources are outside the audio-only profile")
    tracks, sources = project.get("tracks"), project.get("sources")
    if not isinstance(tracks, list) or len(tracks) > 16 or not isinstance(sources, list) or len(sources) > 16:
        raise ValueError("at most16 audio tracks/sources are admitted")
    refs, source_frames = [], {}
    for source in sources:
        _object(source, _SOURCE, "source")
        path = source.get("path")
        if not isinstance(path, str) or not _MEDIA.fullmatch(path) or ".." in path.split("/"):
            raise ValueError("media must be a relative Audio Files/*.wav regular file")
        if source.get("sample_rate") not in SAMPLE_RATES or source.get("channels") not in {1, 2}:
            raise ValueError("source rate/channel count is outside the reviewed profile")
        _integer(source.get("frames"), 1, source["sample_rate"] * 120, "source frames")
        if source.get("format") != "Wav" or source.get("unsaved", False):
            raise ValueError("only persisted Wav media is admitted")
        identifier = source.get("id")
        _integer(identifier, 1, 2**63 - 1, "source id")
        if identifier in source_frames:
            raise ValueError("duplicate source ids are refused")
        source_frames[identifier] = source["frames"]
        if path not in refs:
            refs.append(path)
    for track in tracks:
        _object(track, _TRACK, "track")
        if track.get("kind") not in {"Audio", "Master"} or track.get("format") not in {"Mono", "Stereo"}:
            raise ValueError("only mono/stereo audio/master tracks are admitted")
        if track.get("instrument") is not None or track.get("elastic") is not None or track.get("automation"):
            raise ValueError("instrument, elastic audio and automation are outside the profile")
        mixer = track.get("mixer")
        _object(mixer, _MIXER, "mixer")
        for key in ("inserts", "sends"):
            slots = mixer.get(key)
            if not isinstance(slots, list) or len(slots) > 10 or any(slot is not None for slot in slots):
                raise ValueError("plug-ins and sends are not admitted, even when bypassed")
        if mixer.get("record_arm") or mixer.get("input_monitor") or mixer.get("surround") is not None:
            raise ValueError("recording, monitoring and surround are outside the profile")
        if mixer.get("input") not in ("None", "Main") or mixer.get("output") not in ("None", "Main"):
            raise ValueError("hardware and bus routes are not admitted")
        playlists = track.get("playlists")
        if not isinstance(playlists, list) or len(playlists) > 8:
            raise ValueError("playlist count exceeds the reviewed profile")
        if any(
            not isinstance(row, dict) or not isinstance(row.get("clips"), list) or len(row["clips"]) > 128
            for row in playlists
        ):
            raise ValueError("clip count exceeds the reviewed profile")
        for playlist in playlists:
            _object(playlist, {"name", "clips"}, "playlist")
            for clip in playlist["clips"]:
                _object(clip, _CLIP, "clip")
                content = clip.get("content")
                if not isinstance(content, dict) or set(content) != {"Audio"}:
                    raise ValueError("only audio clips are admitted")
                audio = content["Audio"]
                _object(audio, {"source", "offset"}, "audio clip")
                identifier = audio.get("source")
                if isinstance(identifier, bool) or not isinstance(identifier, int) or identifier not in source_frames:
                    raise ValueError("audio clip must reference an admitted source")
                _integer(clip.get("start"), 0, project["sample_rate"] * 120, "clip start")
                _integer(clip.get("length"), 1, project["sample_rate"] * 120, "clip length")
                _integer(audio.get("offset"), 0, source_frames[identifier], "audio clip offset")
                if clip.get("stretch", 1) != 1 or clip.get("gain_env"):
                    raise ValueError("time stretching and gain envelopes are outside the profile")
    return project, refs
