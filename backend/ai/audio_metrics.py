"""Lightweight acoustic feature extraction using stdlib wave/array and ffmpeg.

Extracts real audio duration, active speech ratio, pause counts, and vocal energy
metrics without requiring heavy C-extension audio libraries.
"""

from __future__ import annotations

import array
import logging
import math
import os
import subprocess
import wave
from typing import Any

logger = logging.getLogger("speaksense.audio_metrics")

_FRAME_MS = 50
_TARGET_SAMPLE_RATE = 16000


def _decode_pcm_via_ffmpeg(audio_path: str) -> tuple[array.array, int] | None:
    """Decode any audio file into 16kHz mono signed 16-bit PCM using ffmpeg."""
    from backend.ai.speech_recognition import _get_ffmpeg_path

    ffmpeg = _get_ffmpeg_path()
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                audio_path,
                "-ac",
                "1",
                "-ar",
                str(_TARGET_SAMPLE_RATE),
                "-f",
                "s16le",
                "pipe:1",
            ],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        samples = array.array("h")
        usable_bytes = len(proc.stdout) - (len(proc.stdout) % 2)
        samples.frombytes(proc.stdout[:usable_bytes])
        return samples, _TARGET_SAMPLE_RATE
    except Exception as exc:
        logger.debug("ffmpeg PCM decode skipped for %s: %s", audio_path, exc)
        return None


def _read_wav_pcm(audio_path: str) -> tuple[array.array, int, str] | None:
    """Read uncompressed 16-bit mono WAV directly without spawning ffmpeg."""
    try:
        with wave.open(audio_path, "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            nframes = wf.getnframes()
            if sampwidth != 2 or channels != 1 or framerate <= 0 or nframes <= 0:
                return None
            raw = wf.readframes(nframes)
        samples = array.array("h")
        samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
        return samples, framerate, "wave"
    except Exception:
        return None


def extract_audio_metrics(audio_path: str | None) -> dict[str, Any] | None:
    """Extract duration, pause counts, speech ratio, and energy metrics from audio.

    Returns None when audio_path is missing, unreadable, or empty so callers
    can fall back cleanly to transcript-only heuristics.
    """
    if not audio_path or not os.path.isfile(audio_path) or os.path.getsize(audio_path) == 0:
        return None

    source = "wave"
    decoded = _read_wav_pcm(audio_path) if audio_path.lower().endswith(".wav") else None
    if decoded is not None:
        samples, sample_rate, source = decoded
    else:
        ffmpeg_res = _decode_pcm_via_ffmpeg(audio_path)
        if ffmpeg_res is None:
            return None
        samples, sample_rate = ffmpeg_res
        source = "ffmpeg"

    total_samples = len(samples)
    if total_samples == 0 or sample_rate <= 0:
        return None

    duration_sec = total_samples / float(sample_rate)
    frame_size = max(1, int(sample_rate * (_FRAME_MS / 1000.0)))

    frame_rms: list[float] = []
    for start in range(0, total_samples, frame_size):
        chunk = samples[start : start + frame_size]
        if not chunk:
            continue
        sq_sum = sum(s * s for s in chunk)
        rms = math.sqrt(sq_sum / len(chunk)) / 32768.0
        frame_rms.append(rms)

    if not frame_rms:
        return None

    sorted_rms = sorted(frame_rms)
    peak_rms = sorted_rms[int(0.95 * (len(sorted_rms) - 1))]
    noise_floor = sorted_rms[int(0.10 * (len(sorted_rms) - 1))]
    # Adaptive speech activity threshold above ambient noise floor
    speech_threshold = max(0.012, noise_floor * 2.5, peak_rms * 0.15)

    active_flags = [r >= speech_threshold for r in frame_rms]
    active_count = sum(1 for a in active_flags if a)
    speech_ratio = active_count / len(active_flags)

    # Trim leading and trailing silence before counting internal pauses
    first_active = next((i for i, a in enumerate(active_flags) if a), None)
    last_active = next((i for i in range(len(active_flags) - 1, -1, -1) if active_flags[i]), None)

    short_pauses = 0
    long_pauses = 0
    if first_active is not None and last_active is not None and last_active > first_active:
        silent_run = 0
        for is_active in active_flags[first_active : last_active + 1]:
            if not is_active:
                silent_run += 1
            else:
                if silent_run > 0:
                    pause_sec = silent_run * (_FRAME_MS / 1000.0)
                    if pause_sec >= 0.70:
                        long_pauses += 1
                    elif pause_sec >= 0.30:
                        short_pauses += 1
                    silent_run = 0

    active_rms = [r for r, a in zip(frame_rms, active_flags) if a]
    mean_rms = sum(active_rms) / len(active_rms) if active_rms else 0.0
    if len(active_rms) > 1 and mean_rms > 0:
        variance = sum((r - mean_rms) ** 2 for r in active_rms) / len(active_rms)
        cv = math.sqrt(variance) / mean_rms
        # Healthy expressive speech has moderate modulation (CV ~0.2-0.7)
        energy_stability = max(0.0, min(1.0, 1.0 - abs(cv - 0.40)))
    else:
        energy_stability = 0.0

    return {
        "duration_sec": round(duration_sec, 2),
        "speech_ratio": round(speech_ratio, 3),
        "short_pause_count": short_pauses,
        "long_pause_count": long_pauses,
        "total_pause_count": short_pauses + long_pauses,
        "mean_rms": round(mean_rms, 4),
        "energy_stability": round(energy_stability, 3),
        "source": source,
    }
