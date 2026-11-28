import re
from typing import Any


def analyze_pronunciation(
    transcript: str,
    audio_path: str | None = None,
    audio_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    text = transcript.strip()
    if not text:
        return {
            "score": 0.0,
            "message": "No speech content detected.",
            "status": "no_speech",
        }

    words = re.findall(r'\b\w+\b', text.lower())
    if not words:
        return {
            "score": 0.0,
            "message": "No speech content detected.",
            "status": "no_speech",
        }

    total_words = len(words)
    sentence_count = max(1, len(re.findall(r'[.!?]', text)))
    words_per_sentence = total_words / sentence_count
    long_word_count = sum(1 for w in words if len(w) > 6)

    sentence_score = min(25.0, words_per_sentence * 1.5) if words_per_sentence < 17 else max(10.0, 25.0 - (words_per_sentence - 17) * 0.8)
    vocab_complexity = min(20.0, (long_word_count / max(1, total_words)) * 80)
    length_score = min(15.0, total_words * 0.3)

    if audio_metrics is None and audio_path:
        from backend.ai.audio_metrics import extract_audio_metrics
        audio_metrics = extract_audio_metrics(audio_path)

    pronunciation_score = 20.0 + sentence_score + vocab_complexity + length_score
    status = "text_fallback"

    if audio_metrics and audio_metrics.get("duration_sec", 0) > 0:
        speech_ratio = float(audio_metrics.get("speech_ratio", 0.0))
        energy_stability = float(audio_metrics.get("energy_stability", 0.0))
        # Blend lexical articulation complexity with real acoustic voice activity & clarity
        acoustic_bonus = (min(1.0, speech_ratio / 0.65) * 10.0) + (energy_stability * 10.0) - 5.0
        pronunciation_score += acoustic_bonus
        status = "ok"

    pronunciation_score = max(0.0, min(95.0, pronunciation_score))

    if pronunciation_score >= 75:
        message = "Good articulation and sentence variety."
    elif pronunciation_score >= 50:
        message = "Moderate articulation complexity. Consider varied sentence structures."
    else:
        message = "Limited vocabulary complexity. Use more polysyllabic words."

    if status == "text_fallback":
        message += " (Text-only approximation; no audio analysis available.)"

    return {
        "score": round(pronunciation_score, 1),
        "message": message,
        "status": status,
    }
