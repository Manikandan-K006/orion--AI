"""Tests for AI analysis modules using text-only fallback (no audio)."""

from backend.ai.grammar import analyze_grammar
from backend.ai.fluency import analyze_fluency
from backend.ai.confidence import analyze_confidence
from backend.ai.vocabulary import analyze_vocabulary
from backend.ai.emotion import detect_emotion
from backend.ai.pronunciation import analyze_pronunciation
from backend.ai.evaluation import evaluate_transcript


class TestGrammar:
    def test_returns_float_score(self):
        result = analyze_grammar("I built a project and solved many problems.")
        assert isinstance(result["score"], float)
        assert 0 <= result["score"] <= 100

    def test_clear_grammar_high_score(self):
        result = analyze_grammar("I designed the backend and improved performance.")
        assert result["score"] >= 40

    def test_repeated_words_lower_score(self):
        clean = analyze_grammar("The project was good.")
        repeated = analyze_grammar("The the project was good good.")
        assert repeated["score"] <= clean["score"]


class TestFluency:
    def test_returns_float_score(self):
        result = analyze_fluency("I worked on a team project.")
        assert isinstance(result["score"], float)
        assert 0 <= result["score"] <= 100

    def test_fillers_reduce_score(self):
        no_fillers = analyze_fluency("I led the team effectively.")
        with_fillers = analyze_fluency("Like, um, I led the team, like, effectively.")
        assert with_fillers["score"] <= no_fillers["score"]


class TestConfidence:
    def test_returns_float_score(self):
        result = analyze_confidence("I built a project.")
        assert isinstance(result["score"], float)

    def test_confident_terms_increase_score(self):
        low = analyze_confidence("Maybe I guess I think I did something.")
        high = analyze_confidence("I built and designed and managed the project.")
        assert high["score"] >= low["score"]


class TestVocabulary:
    def test_returns_float_score(self):
        result = analyze_vocabulary("This is a sample transcript.")
        assert isinstance(result["score"], float)

    def test_diverse_words_score(self):
        diverse = analyze_vocabulary("The quick brown fox jumps over the lazy dog near the river bank.")
        assert diverse["score"] > 0


class TestEmotion:
    def test_positive_keywords(self):
        result = detect_emotion("I feel excited and confident about this.")
        assert result["emotion"] == "positive"

    def test_negative_keywords(self):
        result = detect_emotion("I am nervous and worried.")
        assert result["emotion"] == "anxious"

    def test_neutral_fallback(self):
        result = detect_emotion("The sky is blue and the grass is green.")
        assert result["emotion"] in ("neutral",)


class TestPronunciationFallback:
    def test_returns_float_score(self):
        result = analyze_pronunciation("A sample transcript with enough words to measure.")
        assert isinstance(result["score"], float)


class TestEvaluateTranscript:
    def test_returns_analysis_result(self):
        result = evaluate_transcript("I built a final year project where I designed the backend and improved queries.")
        assert hasattr(result, "overall_score")
        assert hasattr(result, "grammar_score")
        assert hasattr(result, "fluency_score")
        assert hasattr(result, "confidence_score")
        assert hasattr(result, "vocabulary_score")
        assert hasattr(result, "pronunciation_score")
        assert hasattr(result, "emotion")
        assert hasattr(result, "feedback")
        assert 0 <= result.overall_score <= 100

    def test_empty_transcript_still_returns(self):
        result = evaluate_transcript("")
        assert result.overall_score >= 0


class TestTopicRelevanceStrictness:
    def test_off_topic_penalized_strictly(self):
        topic = "Impact of Artificial Intelligence in Healthcare and Clinical Diagnosis"
        off_topic_speech = "Yesterday the cricket team played exceptionally well, scoring centuries and winning the trophy in the stadium."
        result = evaluate_transcript(off_topic_speech, topic=topic)
        # Strict relevance must be very low
        assert result.topic_relevance_score <= 20.0
        # Gating must cap overall score at or below 25
        assert result.overall_score <= 25.0
        assert "off_topic" in result.relevance_status

    def test_boilerplate_cliche_penalized(self):
        topic = "Impact of Artificial Intelligence in Healthcare and Clinical Diagnosis"
        cliche_speech = "Good morning friends. Today our topic is very important. Everything has two sides of a coin and advantages and disadvantages. As we all know, we should take necessary steps."
        result = evaluate_transcript(cliche_speech, topic=topic)
        assert result.topic_relevance_score <= 35.0
        assert "clichés" in result.feedback.lower() or "padding" in result.feedback.lower() or "drifts" in result.feedback.lower()

    def test_on_topic_substantive_scores_high(self):
        topic = "Impact of Artificial Intelligence in Healthcare and Clinical Diagnosis"
        on_topic_speech = (
            "Artificial intelligence is transforming healthcare through automated diagnostic imaging and neural networks. "
            "For example, deep learning models can detect early-stage diabetic retinopathy and lung nodules faster than conventional radiology. "
            "However, data privacy and algorithmic bias remain significant ethical challenges. "
            "In conclusion, integrating AI into hospitals enhances clinical decision-making while requiring strict regulatory oversight."
        )
        result = evaluate_transcript(on_topic_speech, topic=topic)
        assert result.topic_relevance_score >= 70.0
        assert result.overall_score >= 70.0
        assert result.relevance_status in ("relevant", "highly_relevant")


class TestTopicRelevanceFallbackAndAudioMetrics:
    def test_tfidf_fallback_explicit(self, monkeypatch):
        from backend.ai import topic_relevance

        monkeypatch.setattr(topic_relevance, "_get_sentence_model", lambda: None)
        topic = "Artificial Intelligence in Healthcare"
        on_topic = (
            "Artificial intelligence improves healthcare through medical imaging and early disease diagnosis. "
            "For example, clinical algorithms assist doctors in hospitals."
        )
        off_topic = "Yesterday the cricket stadium hosted a thrilling match with many spectators."

        on_res = topic_relevance.analyze_topic_relevance(on_topic, topic)
        off_res = topic_relevance.analyze_topic_relevance(off_topic, topic)
        assert on_res["relevance_score"] >= 65.0
        assert off_res["relevance_score"] <= 20.0

    def test_acoustic_wav_metrics_and_evaluation(self, tmp_path):
        import array
        import math
        import wave
        from backend.ai.audio_metrics import extract_audio_metrics

        sample_rate = 16000
        # 1.0s active signal + 1.0s silence pause + 1.0s active signal = 3.0s WAV
        active = [int(12000 * math.sin(2 * math.pi * 440 * i / sample_rate)) for i in range(sample_rate)]
        silence = [0] * sample_rate
        pcm = array.array("h", active + silence + active)

        wav_path = tmp_path / "sample.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm.tobytes())

        metrics = extract_audio_metrics(str(wav_path))
        assert metrics is not None
        assert 2.9 <= metrics["duration_sec"] <= 3.1
        assert metrics["long_pause_count"] >= 1
        assert 0.5 <= metrics["speech_ratio"] <= 0.8

        result = evaluate_transcript(
            "Artificial intelligence helps doctors diagnose patients quickly.",
            audio_path=str(wav_path),
            topic="Artificial Intelligence in Healthcare",
        )
        assert result.speech_duration_sec == 3.0
        assert result.long_pause_count >= 1
        assert result.pronunciation_status == "ok"


