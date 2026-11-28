"""Strict and high-efficiency topic relevance and content quality analysis.

Evaluates whether a student's speech semantically and rigorously addresses
the assigned GD topic, presenting structured arguments, concrete evidence,
and domain-specific reasoning while penalizing off-topic drift and generic boilerplate.

Powered by:
- sentence-transformers all-MiniLM-L6-v2 with normalized tensor dot products
- In-memory topic embedding cache for sub-millisecond repeated evaluations
- Calibrated non-linear semantic scoring curve (zero tolerance for unrelated text)
- Core topic entity coverage analysis
- Generic fluff and cliché penalty
"""

import re
import math
import logging
from typing import Any

logger = logging.getLogger("speaksense.relevance")

_SENTENCE_MODEL = None
_SENTENCE_MODEL_FAILED = False
_TOPIC_EMB_CACHE: dict[str, Any] = {}


def _get_sentence_model():
    """Lazy load all-MiniLM-L6-v2 model with offline priority for sub-second startup."""
    global _SENTENCE_MODEL, _SENTENCE_MODEL_FAILED
    if _SENTENCE_MODEL_FAILED:
        return None
    if _SENTENCE_MODEL is None:
        try:
            from sentence_transformers import SentenceTransformer
            # Try offline local files first to prevent HF Hub network timeouts
            try:
                _SENTENCE_MODEL = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
                logger.info("Loaded cached sentence-transformers all-MiniLM-L6-v2.")
            except Exception:
                logger.info("Downloading/loading all-MiniLM-L6-v2...")
                _SENTENCE_MODEL = SentenceTransformer("all-MiniLM-L6-v2")
                logger.info("Loaded sentence-transformers all-MiniLM-L6-v2 successfully.")
        except Exception as exc:
            _SENTENCE_MODEL_FAILED = True
            logger.warning("sentence-transformers not available (%s). Using TF-IDF fallback.", exc)
            return None
    return _SENTENCE_MODEL


STOP_WORDS = frozenset({
    "the", "is", "at", "which", "on", "a", "an", "and", "or", "in", "of", "to",
    "for", "with", "vs", "are", "be", "what", "how", "why", "do", "does", "did",
    "have", "has", "had", "will", "would", "could", "should", "may", "might",
    "shall", "can", "need", "dare", "ought", "used", "this", "that", "these",
    "those", "i", "you", "he", "she", "it", "we", "they", "me", "him", "her",
    "us", "them", "my", "your", "his", "its", "our", "their", "mine", "yours",
    "hers", "ours", "theirs", "am", "was", "were", "been", "being", "from",
    "by", "as", "into", "through", "during", "before", "after", "above", "below",
    "between", "out", "off", "over", "under", "again", "further", "then", "once",
    "here", "there", "when", "where", "also", "even", "well", "back",
    "much", "many", "get", "got", "go", "going", "went", "come", "came",
    "know", "knew", "think", "thought", "see", "saw", "make", "made",
    "take", "took", "give", "gave", "say", "said", "tell", "told",
    "use", "used", "find", "found", "want", "wanted", "let", "keep",
    "try", "tried", "put", "set", "run", "move", "like",
    "look", "turn", "start", "show", "just", "still", "only",
    "don", "now", "about", "up", "but", "if", "because", "until",
    "while", "although", "though", "since", "unless", "except",
    "whether", "so", "too", "very", "own", "same", "than",
    "some", "such", "no", "nor", "not", "more", "most", "other",
    "few", "each", "both", "all", "any", "every",
})

DOMAIN_CONCEPTS: dict[str, set[str]] = {
    "education": {"student", "learning", "classroom", "pedagogy", "school", "university", "academic", "knowledge", "study", "curriculum", "skills", "tutoring", "assessment", "teaching", "teacher", "educator", "exam", "grade"},
    "technology": {"algorithm", "machine", "automation", "digital", "data", "computation", "software", "neural", "computing", "model", "processor", "ai", "deep learning", "artificial intelligence", "robot", "computer", "code", "programming", "innovation"},
    "health": {"doctor", "healthcare", "disease", "imaging", "treatment", "diagnosis", "medicine", "patient", "clinical", "hospitals", "medical", "therapy", "surgery", "symptom", "cure", "wellness"},
    "economy": {"finance", "industry", "workers", "jobs", "employment", "growth", "regulatory", "business", "market", "displacement", "income", "investment", "gdp", "inflation", "trade", "policy"},
    "environment": {"climate", "pollution", "sustainability", "renewable", "carbon", "emission", "ecosystem", "biodiversity", "conservation", "recycle", "energy", "green"},
    "society": {"culture", "community", "social", "equality", "diversity", "inclusion", "rights", "justice", "democracy", "governance", "policy", "welfare"},
}

_REASONING_PATTERNS = [
    (r'\b(because|since|therefore|consequently|thus|hence|as a result|reason is)\b', "reasoning"),
    (r'\b(for example|for instance|such as|specifically|to illustrate|e\.g\.|consider)\b', "examples"),
    (r'\b(however|although|on the other hand|nevertheless|despite|conversely|whereas|in contrast)\b', "counterpoint"),
    (r'\b(in conclusion|to summarize|overall|in summary|to sum up|ultimately|concluding)\b', "conclusion"),
    (r'\b(i believe|i think|in my opinion|from my perspective|i argue|i contend|in my view)\b', "opinion"),
    (r'\b(data|research|evidence|statistics|studies|reports|findings|according to)\b', "evidence"),
    (r'\b(first|second|third|firstly|secondly|thirdly|additionally|furthermore|moreover)\b', "structure"),
    (r'\b(should|must|need to|have to|ought to|important|essential|crucial|vital)\b', "recommendation"),
]

# Strict cliché / fluff expressions frequently memorized to fill time
_BOILERPLATE_PATTERNS = [
    r'\b(two sides of (a|the) coin)\b',
    r'\b(advantages and disadvantages)\b',
    r'\b(pros and cons)\b',
    r'\b(as we all know)\b',
    r'\b(good morning (to one and all|everyone|friends|all|respected))\b',
    r'\b(today (i am going to|our topic is|we are gathered to|we are here to))\b',
    r'\b(everything has (its)? (good and bad|advantages|pros))\b',
    r'\b(we should take (proper|necessary) (steps|actions))\b',
    r'\b(it is a very (important|big|serious) (topic|issue))\b',
    r'\b(in my humble opinion)\b',
]

RELEVANCE_THRESHOLDS = {
    "highly_relevant": 75,
    "relevant": 55,
    "partially_relevant": 35,
    "mostly_off_topic": 15,
}


def _tokenize(text: str) -> list[str]:
    return [w for w in re.findall(r'\b[a-z]{3,}\b', text.lower()) if w not in STOP_WORDS]


def _tfidf_cosine(text_a: str, text_b: str) -> float:
    words_a = _tokenize(text_a)
    words_b = _tokenize(text_b)
    if not words_a or not words_b:
        return 0.0

    vocab = list(set(words_a + words_b))
    idx = {w: i for i, w in enumerate(vocab)}
    n = len(vocab)

    def _tf(words: list[str]) -> list[float]:
        vec = [0.0] * n
        for w in words:
            vec[idx[w]] += 1
        length = len(words)
        return [v / length for v in vec]

    def _idf(word: str) -> float:
        doc_count = (1 if word in words_a else 0) + (1 if word in words_b else 0)
        return math.log(2.0 / max(1, doc_count)) + 1.0

    tf_a = _tf(words_a)
    tf_b = _tf(words_b)
    idf_vec = [_idf(w) for w in vocab]

    vec_a = [t * i for t, i in zip(tf_a, idf_vec)]
    vec_b = [t * i for t, i in zip(tf_b, idf_vec)]

    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _tokens_match(a: str, b: str) -> bool:
    """Match identical tokens or close morphological variants sharing a 5+ char stem."""
    if a == b:
        return True
    if len(a) >= 5 and len(b) >= 5:
        prefix = 6 if (len(a) >= 6 and len(b) >= 6) else 5
        return a[:prefix] == b[:prefix]
    return False


def _matched_domains(topic_text: str) -> list[str]:
    """Deterministically detect which DOMAIN_CONCEPTS categories apply to the topic."""
    topic_lower = topic_text.lower()
    topic_tokens = set(_tokenize(topic_text))
    matched: list[str] = []
    for domain, concepts in DOMAIN_CONCEPTS.items():
        if domain in topic_lower:
            matched.append(domain)
            continue
        for kw in concepts:
            if " " in kw:
                if kw in topic_lower:
                    matched.append(domain)
                    break
            elif kw in topic_tokens:
                matched.append(domain)
                break
    return matched


def _domain_concept_score(text_words: list[str], topic_text: str, raw_text: str = "") -> float:
    domains = _matched_domains(topic_text)
    if not domains:
        return 0.0
    text_lower = raw_text.lower() if raw_text else " ".join(text_words)
    matched = 0
    expected = 0
    for domain in domains:
        concepts = DOMAIN_CONCEPTS[domain]
        single_matches = sum(1 for w in text_words if w in concepts)
        phrase_matches = sum(1 for c in concepts if " " in c and c in text_lower)
        matched += single_matches + phrase_matches
        expected += min(5, max(1, len(concepts) // 4))
    return min(100.0, (matched / max(1, expected)) * 100.0)


def _score_tfidf_fallback(
    text: str,
    topic_text: str,
    sentences: list[str],
    topic_words_set: set[str],
    speech_words_set: set[str],
) -> tuple[float, list[str], list[str]]:
    """Lexical + domain-aware fallback when sentence-transformers is unavailable."""
    raw_sim = _tfidf_cosine(text, topic_text)

    domains = _matched_domains(topic_text)
    domain_single_terms: set[str] = set()
    for d in domains:
        for c in DOMAIN_CONCEPTS[d]:
            if " " not in c:
                domain_single_terms.add(c)

    stem_hits = sum(
        1 for tw in topic_words_set if any(_tokens_match(tw, sw) for sw in speech_words_set)
    )
    stem_coverage = stem_hits / max(1, len(topic_words_set))
    domain_hits = len(speech_words_set.intersection(domain_single_terms))

    relevant_sentences: list[str] = []
    irrelevant_sentences: list[str] = []
    for s in sentences:
        s_words = set(_tokenize(s))
        has_topic_match = any(
            _tokens_match(tw, sw) for tw in topic_words_set for sw in s_words
        )
        has_domain_match = bool(s_words.intersection(domain_single_terms))
        if has_topic_match or has_domain_match:
            relevant_sentences.append(s)
        else:
            irrelevant_sentences.append(s)

    if raw_sim < 0.05 and stem_hits == 0:
        semantic_score = 0.0
    else:
        tfidf_scaled = min(100.0, (raw_sim / 0.25) * 100.0)
        semantic_score = min(100.0, 0.55 * tfidf_scaled + 0.45 * (stem_coverage * 100.0))

    if len(topic_words_set) >= 2 and stem_hits == 0 and domain_hits == 0:
        semantic_score = min(semantic_score, 15.0)

    return semantic_score, relevant_sentences, irrelevant_sentences


def _get_or_encode_topic(model, topic_text: str):
    """Cache topic embedding tensor to make subsequent speaker evaluations instant."""
    key = topic_text.strip().lower()
    if key in _TOPIC_EMB_CACHE:
        return _TOPIC_EMB_CACHE[key]
    try:
        import torch
        with torch.inference_mode():
            emb = model.encode(topic_text, convert_to_tensor=True, normalize_embeddings=True)
            if len(_TOPIC_EMB_CACHE) > 128:
                _TOPIC_EMB_CACHE.clear()
            _TOPIC_EMB_CACHE[key] = emb
            return emb
    except Exception:
        return None


def analyze_topic_relevance(transcript: str, topic: str) -> dict[str, Any]:
    text = transcript.strip()
    topic_text = topic.strip()

    if not text or len(text.split()) < 3:
        return {
            "relevance_score": 0.0,
            "content_quality_score": 0.0,
            "off_topic_percentage": 100.0,
            "relevant_points": [],
            "irrelevant_points": [],
            "reasoning_quality": 0.0,
            "feedback": "No usable speech content detected.",
            "classification": "off_topic",
            "topic_coverage_percent": 0.0,
            "missing_key_concepts": [],
        }

    if not topic_text:
        return {
            "relevance_score": 30.0,
            "content_quality_score": 30.0,
            "off_topic_percentage": 70.0,
            "relevant_points": [],
            "irrelevant_points": [],
            "reasoning_quality": 30.0,
            "feedback": "No topic provided for relevance analysis.",
            "classification": "partially_relevant",
            "topic_coverage_percent": 50.0,
            "missing_key_concepts": [],
        }

    sentences = [s.strip() for s in re.split(r'[.!?]+', text) if len(s.strip()) > 5]
    topic_tokens = _tokenize(topic_text)
    speech_tokens = _tokenize(text)
    all_words = speech_tokens

    # 1. Topic Keyword Coverage & Specificity
    topic_words_set = set(topic_tokens)
    speech_words_set = set(speech_tokens)
    matched_topic_words = topic_words_set.intersection(speech_words_set)
    missing_key_concepts = list(topic_words_set - speech_words_set)

    if topic_words_set:
        topic_coverage = (len(matched_topic_words) / len(topic_words_set)) * 100.0
    else:
        topic_coverage = 50.0

    # 2. Dense Semantic Embedding Analysis (all-MiniLM-L6-v2) with TF-IDF fallback
    model = _get_sentence_model()
    raw_sim = 0.0
    used_dense_model = False
    relevant_sentences: list[str] = []
    irrelevant_sentences: list[str] = []

    if model is not None:
        try:
            import torch
            with torch.inference_mode():
                topic_emb = _get_or_encode_topic(model, topic_text)
                text_emb = model.encode(text, convert_to_tensor=True, normalize_embeddings=True)
                raw_sim = float(torch.dot(topic_emb.squeeze(), text_emb.squeeze()))

                # Efficient batched sentence alignment in single tensor operation
                if sentences:
                    sent_embs = model.encode(sentences, convert_to_tensor=True, normalize_embeddings=True)
                    sent_sims = torch.mv(sent_embs, topic_emb.squeeze())
                    for s, sim in zip(sentences, sent_sims.tolist()):
                        # Strict sentence alignment threshold (0.40)
                        if sim >= 0.40:
                            relevant_sentences.append(s)
                        else:
                            irrelevant_sentences.append(s)
                used_dense_model = True
        except Exception as exc:
            logger.warning("Vectorized embedding comparison failed: %s. Using TF-IDF fallback.", exc)

    # 3. Calibrated Semantic Scoring Curve
    if used_dense_model:
        # Unrelated texts average ~0.20-0.28 cosine similarity with all-MiniLM-L6-v2.
        # We calibrate strictly: < 0.28 yields 0.0 score. 0.28-0.76 maps linearly to 0..100.
        if raw_sim < 0.28:
            semantic_score = 0.0
        else:
            semantic_score = min(100.0, ((raw_sim - 0.28) / 0.48) * 100.0)

        # If the speaker mentioned ZERO core topic entities, strictly clamp semantic score.
        if len(topic_words_set) >= 2 and len(matched_topic_words) == 0:
            semantic_score = min(semantic_score, 15.0)
    else:
        semantic_score, relevant_sentences, irrelevant_sentences = _score_tfidf_fallback(
            text, topic_text, sentences, topic_words_set, speech_words_set
        )

    sentence_relevance = (len(relevant_sentences) / max(1, len(sentences))) * 100.0

    # 4. Cliché / Boilerplate Detection and Penalty
    boilerplate_matches = 0
    for pat in _BOILERPLATE_PATTERNS:
        boilerplate_matches += len(re.findall(pat, text.lower()))
    
    boilerplate_penalty = min(25.0, boilerplate_matches * 6.0)

    # 5. Reasoning Quality (Gated strictly by Topic Relevance)
    reasoning_hits: dict[str, int] = {}
    for pattern, category in _REASONING_PATTERNS:
        count = len(re.findall(pattern, text.lower()))
        if count > 0:
            reasoning_hits[category] = count

    reasoning_categories_hit = len(reasoning_hits)
    reasoning_total = sum(reasoning_hits.values())
    raw_reasoning_quality = min(100.0, (reasoning_categories_hit / 4.0) * 60 + min(40, reasoning_total * 5))

    # CRITICAL STRICTNESS: A speaker discussing an off-topic subject cannot earn reasoning points!
    # Scale reasoning by semantic alignment factor:
    relevance_scale = min(1.0, max(0.15, semantic_score / 60.0))
    reasoning_quality = raw_reasoning_quality * relevance_scale

    # 6. Lexical and Domain Evaluation
    unique_ratio = len(set(all_words)) / max(1, len(all_words))
    vocab_diversity_score = min(100.0, unique_ratio * 120)
    domain_score = _domain_concept_score(all_words, topic_text, raw_text=text)

    # 7. Final Weighted Relevance Score
    relevance_score = (
        semantic_score * 0.45
        + sentence_relevance * 0.25
        + (topic_coverage * 0.15)
        + domain_score * 0.10
        + vocab_diversity_score * 0.05
    ) - boilerplate_penalty
    relevance_score = max(0.0, min(100.0, relevance_score))

    content_quality_score = (
        sentence_relevance * 0.30
        + reasoning_quality * 0.35
        + (topic_coverage * 0.15)
        + domain_score * 0.20
    ) - boilerplate_penalty
    content_quality_score = max(0.0, min(100.0, content_quality_score))

    off_topic_percentage = max(0.0, min(100.0, 100.0 - sentence_relevance))

    # Classification with stricter thresholds
    if relevance_score >= RELEVANCE_THRESHOLDS["highly_relevant"]:
        classification = "highly_relevant"
    elif relevance_score >= RELEVANCE_THRESHOLDS["relevant"]:
        classification = "relevant"
    elif relevance_score >= RELEVANCE_THRESHOLDS["partially_relevant"]:
        classification = "partially_relevant"
    elif relevance_score >= RELEVANCE_THRESHOLDS["mostly_off_topic"]:
        classification = "mostly_off_topic"
    else:
        classification = "off_topic"

    parts: list[str] = []
    if classification == "highly_relevant":
        parts.append("Exceptional topic alignment with substantive, well-reasoned arguments.")
    elif classification == "relevant":
        parts.append("Focused discussion on the topic with clear supporting rationale.")
    elif classification == "partially_relevant":
        parts.append("Touches upon the topic but wanders into generalities or tangential points.")
    elif classification == "mostly_off_topic":
        parts.append("Content drifts significantly from the assigned topic.")
    else:
        parts.append("Content is largely unrelated to the assigned topic.")

    if boilerplate_penalty > 0:
        parts.append("Avoid memorized clichés and generic padding (e.g. 'two sides of a coin'). Speak directly with specific arguments.")

    if missing_key_concepts and len(missing_key_concepts) <= 4:
        parts.append(f"Missing core subject aspects: {', '.join(missing_key_concepts[:3])}.")

    if reasoning_categories_hit < 3:
        missing = [cat for cat in ["reasoning", "examples", "counterpoint", "conclusion"] if cat not in reasoning_hits]
        if missing:
            parts.append(f"Strengthen arguments with: {', '.join(missing)}.")

    return {
        "relevance_score": round(relevance_score, 1),
        "content_quality_score": round(content_quality_score, 1),
        "off_topic_percentage": round(off_topic_percentage, 1),
        "relevant_points": relevant_sentences[:5],
        "irrelevant_points": irrelevant_sentences[:5],
        "reasoning_quality": round(reasoning_quality, 1),
        "feedback": " ".join(parts),
        "classification": classification,
        "topic_coverage_percent": round(topic_coverage, 1),
        "missing_key_concepts": missing_key_concepts[:5],
    }
