"""
Audio-to-Whiteboard Timing Alignment Helpers
=============================================
Builds and validates ``audio_timing`` payloads matching ALMA's Express/Frontend contract:

    {
        "version": 1,
        "duration_seconds": 12.34,
        "cues": [
            {
                "scene_id": "s2",          # optional when whiteboard_captions supplied
                "text": "First, store four in x.",
                "start_seconds": 0.04,
                "end_seconds": 2.18,
                "words": [
                    {"text": "First,", "start_seconds": 0.04, "end_seconds": 0.42},
                    ...
                ]
            }
        ]
    }

Strictly satisfies ``ALMA/src/Whiteboard/audioTiming.js`` (``normalizeNarrationTiming``)
and ``ALMA/alma_frontend/src/utils/narrationTiming.ts`` (``captionWordStarts``).
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _split_sentences(text: str) -> List[str]:
    clean = _plain(text)
    if not clean:
        return []
    parts = re.split(r"(?<=[.!?؟])\s+", clean)
    return [p.strip() for p in parts if p.strip()]


def _round_ts(val: float) -> float:
    return round(float(val), 4)


def _extract_word_spans(
    characters: Sequence[str],
    starts: Sequence[float],
    ends: Sequence[float],
) -> List[Dict[str, Any]]:
    """Collapse character-level timestamps into non-whitespace word tokens."""
    n = min(len(characters), len(starts), len(ends))
    words: List[Dict[str, Any]] = []
    buf: List[str] = []
    w_start: Optional[float] = None
    w_end: Optional[float] = None

    for i in range(n):
        ch = str(characters[i])
        st = float(starts[i])
        en = float(ends[i])
        if ch.isspace():
            if buf and w_start is not None and w_end is not None:
                words.append({
                    "text": "".join(buf),
                    "start_seconds": _round_ts(max(0.0, w_start)),
                    "end_seconds": _round_ts(max(w_start + 0.01, w_end)),
                })
                buf = []
                w_start = None
                w_end = None
        else:
            if not buf:
                w_start = st
            buf.append(ch)
            w_end = max(en, w_start + 0.01 if w_start is not None else en)

    if buf and w_start is not None and w_end is not None:
        words.append({
            "text": "".join(buf),
            "start_seconds": _round_ts(max(0.0, w_start)),
            "end_seconds": _round_ts(max(w_start + 0.01, w_end)),
        })

    return words


def _project_words_to_cues(
    word_timings: List[Dict[str, Any]],
    duration_seconds: float,
    full_text: str,
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Map an ordered stream of timed words onto whiteboard captions or sentences."""
    if not word_timings or duration_seconds <= 0:
        return None

    targets: List[Tuple[Optional[str], str]] = []
    if whiteboard_captions:
        for cap in whiteboard_captions:
            if not isinstance(cap, dict):
                continue
            cap_text = _plain(cap.get("text") or cap.get("content") or "")
            if not cap_text:
                continue
            sid = cap.get("scene_id") or cap.get("id")
            targets.append((str(sid) if sid else None, cap_text))

    if not targets:
        targets = [(None, s) for s in _split_sentences(full_text)]

    if not targets:
        return None

    total_timed_words = len(word_timings)
    cues: List[Dict[str, Any]] = []
    cursor = 0
    prev_end = 0.0

    target_word_lists = [t_text.split() for _, t_text in targets]
    total_target_words = sum(len(wl) for wl in target_word_lists) or 1

    for idx, ((scene_id, cue_text), cue_words) in enumerate(zip(targets, target_word_lists)):
        if idx == len(targets) - 1:
            end_idx = total_timed_words
        else:
            remaining_targets = len(targets) - idx - 1
            if total_timed_words == total_target_words:
                take = len(cue_words)
            else:
                take = max(1, round((len(cue_words) / total_target_words) * total_timed_words))
            end_idx = min(total_timed_words - remaining_targets, cursor + take)
            end_idx = max(cursor + 1, end_idx) if cursor < total_timed_words else total_timed_words

        slice_words = word_timings[cursor:end_idx]
        cursor = end_idx

        if slice_words:
            c_start = max(prev_end, float(slice_words[0]["start_seconds"]))
            c_end = max(c_start + 0.02, float(slice_words[-1]["end_seconds"]))
        else:
            c_start = prev_end
            c_end = min(duration_seconds, c_start + 0.05)

        if c_end > duration_seconds:
            duration_seconds = c_end

        aligned_words: List[Dict[str, Any]] = []
        if len(slice_words) == len(cue_words) and len(cue_words) <= 300:
            w_prev = c_start
            for raw_w, expected_tok in zip(slice_words, cue_words):
                ws = max(w_prev, float(raw_w["start_seconds"]))
                ws = min(ws, max(c_start, c_end - 0.01))
                we = max(ws + 0.005, float(raw_w["end_seconds"]))
                we = min(we, c_end)
                if we <= ws:
                    we = ws + 0.005
                    if we > c_end:
                        c_end = we
                        duration_seconds = max(duration_seconds, c_end)
                aligned_words.append({
                    "text": expected_tok,
                    "start_seconds": _round_ts(ws),
                    "end_seconds": _round_ts(we),
                })
                w_prev = we

        cue_obj: Dict[str, Any] = {
            "text": cue_text,
            "start_seconds": _round_ts(c_start),
            "end_seconds": _round_ts(c_end),
        }
        if scene_id:
            cue_obj["scene_id"] = scene_id
        if aligned_words:
            cue_obj["words"] = aligned_words

        cues.append(cue_obj)
        prev_end = c_end

    raw = {
        "version": 1,
        "duration_seconds": _round_ts(max(duration_seconds, prev_end)),
        "cues": cues[:500],
    }
    return normalize_and_validate_timing(raw)


def build_timing_from_char_alignment(
    text: str,
    characters: Sequence[str],
    character_start_times_seconds: Sequence[float],
    character_end_times_seconds: Sequence[float],
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Build ALMA audio_timing from ElevenLabs /with-timestamps alignment payload."""
    if not characters or not character_start_times_seconds or not character_end_times_seconds:
        return None
    words = _extract_word_spans(
        characters=characters,
        starts=character_start_times_seconds,
        ends=character_end_times_seconds,
    )
    if not words:
        return None
    duration = max(float(character_end_times_seconds[-1]), float(words[-1]["end_seconds"]))
    return _project_words_to_cues(
        word_timings=words,
        duration_seconds=duration,
        full_text=text,
        whiteboard_captions=whiteboard_captions,
    )


def build_timing_from_word_boundaries(
    text: str,
    word_boundaries: Sequence[Dict[str, Any]],
    duration_seconds: Optional[float] = None,
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Build ALMA audio_timing from Edge TTS WordBoundary events (100ns ticks or seconds)."""
    words: List[Dict[str, Any]] = []
    for item in word_boundaries:
        w_text = _plain(item.get("text", ""))
        if not w_text:
            continue
        if "start_seconds" in item and "end_seconds" in item:
            st = float(item["start_seconds"])
            en = float(item["end_seconds"])
        else:
            st = float(item.get("offset", 0.0)) / 10_000_000.0
            dur = float(item.get("duration", 0.0)) / 10_000_000.0
            en = st + max(dur, 0.01)
        words.append({
            "text": w_text,
            "start_seconds": _round_ts(max(0.0, st)),
            "end_seconds": _round_ts(max(st + 0.01, en)),
        })

    if not words:
        return None

    inferred_dur = max(float(words[-1]["end_seconds"]), float(duration_seconds or 0.0))
    return _project_words_to_cues(
        word_timings=words,
        duration_seconds=inferred_dur,
        full_text=text,
        whiteboard_captions=whiteboard_captions,
    )


def reproject_timing_for_captions(
    cached_timing: Optional[Dict[str, Any]],
    full_text: str,
    whiteboard_captions: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Attach scene_ids from whiteboard_captions onto an already-cached audio_timing object."""
    valid = normalize_and_validate_timing(cached_timing)
    if valid is None:
        return None
    if not whiteboard_captions:
        return valid

    flat_words: List[Dict[str, Any]] = []
    for cue in valid["cues"]:
        for w in cue.get("words") or []:
            flat_words.append(w)

    if flat_words:
        reprojected = _project_words_to_cues(
            word_timings=flat_words,
            duration_seconds=float(valid["duration_seconds"]),
            full_text=full_text,
            whiteboard_captions=whiteboard_captions,
        )
        if reprojected is not None:
            return reprojected

    new_cues = [dict(c) for c in valid["cues"]]
    cap_cursor = 0
    for cue in new_cues:
        c_plain = _plain(cue.get("text", ""))
        for idx in range(cap_cursor, len(whiteboard_captions)):
            cap = whiteboard_captions[idx]
            if _plain(cap.get("text") or cap.get("content") or "") == c_plain:
                sid = cap.get("scene_id") or cap.get("id")
                if sid:
                    cue["scene_id"] = str(sid)
                cap_cursor = idx + 1
                break

    return normalize_and_validate_timing({
        "version": 1,
        "duration_seconds": valid["duration_seconds"],
        "cues": new_cues,
    })


def normalize_and_validate_timing(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Validate audio_timing against the exact invariants in ALMA/src/Whiteboard/audioTiming.js."""
    if not isinstance(raw, dict):
        return None

    def _finite(val: Any) -> bool:
        return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)

    dur = raw.get("duration_seconds")
    raw_cues = raw.get("cues")
    if not _finite(dur) or dur <= 0 or dur > 7200:
        return None
    if not isinstance(raw_cues, list) or not raw_cues or len(raw_cues) > 500:
        return None

    cues: List[Dict[str, Any]] = []
    last_end = 0.0
    for cue in raw_cues:
        if not isinstance(cue, dict):
            return None
        st = cue.get("start_seconds")
        en = cue.get("end_seconds")
        if (
            not _finite(st)
            or not _finite(en)
            or st < last_end - 0.02
            or st < 0
            or en <= st
            or en > dur + 0.05
        ):
            return None

        words: List[Dict[str, Any]] = []
        raw_words = cue.get("words")
        if isinstance(raw_words, list) and len(raw_words) <= 300:
            last_w = float(st)
            for w in raw_words:
                if (
                    not isinstance(w, dict)
                    or not isinstance(w.get("text"), str)
                    or not _finite(w.get("start_seconds"))
                    or not _finite(w.get("end_seconds"))
                    or w["start_seconds"] < last_w - 0.02
                    or w["start_seconds"] < st
                    or w["end_seconds"] <= w["start_seconds"]
                    or w["end_seconds"] > en + 0.02
                ):
                    words = []
                    break
                words.append({
                    "text": w["text"],
                    "start_seconds": _round_ts(w["start_seconds"]),
                    "end_seconds": _round_ts(w["end_seconds"]),
                })
                last_w = float(w["end_seconds"])

        out_cue: Dict[str, Any] = {
            "start_seconds": _round_ts(st),
            "end_seconds": _round_ts(en),
        }
        if isinstance(cue.get("scene_id"), str) and cue["scene_id"]:
            out_cue["scene_id"] = cue["scene_id"]
        if isinstance(cue.get("text"), str):
            out_cue["text"] = cue["text"]
        if words:
            out_cue["words"] = words

        cues.append(out_cue)
        last_end = float(en)

    return {
        "version": 1,
        "duration_seconds": _round_ts(dur),
        "cues": cues,
    }
