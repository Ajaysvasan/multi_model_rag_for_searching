"""RetrievalValidator / LLMValidator scoring with a stub embedding model."""
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from validation_layer.validator import LLMValidator, RetrievalValidator


class StubEmbedder:
    """Maps known strings to fixed unit vectors; anything else -> orthogonal."""

    def __init__(self, table):
        self.table = {k: np.asarray(v, dtype=np.float32) for k, v in table.items()}
        self.calls = []

    def _one(self, text):
        return self.table.get(text, np.array([0.0, 0.0, 1.0], dtype=np.float32))

    def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
        self.calls.append(texts)
        if isinstance(texts, str):
            return self._one(texts)
        return np.stack([self._one(t) for t in texts])


# --------------------------------------------------------------------------- #
# keyword helpers
# --------------------------------------------------------------------------- #


def test_extract_keywords_drops_stopwords_short_tokens_and_digits():
    v = RetrievalValidator()
    assert v._extract_keywords("What is the gene, and is it a Risk in 2024? x") == {
        "gene",
        "risk",
    }


def test_extract_keywords_drops_alphanumeric_terms():
    # \b[a-zA-Z]{2,}\b cannot match inside "BRCA1" or "COVID19", so these
    # domain terms contribute nothing to keyword overlap. Pinned as current
    # behaviour; change this test if the regex is widened.
    v = RetrievalValidator()
    assert v._extract_keywords("BRCA1 COVID19 mutation") == {"mutation"}


def test_keyword_overlap_fraction():
    v = RetrievalValidator()
    q = v._extract_keywords("breast cancer risk factors")
    assert v._compute_keyword_overlap(q, "Cancer risk rises with age.") == 0.5
    assert v._compute_keyword_overlap(q, "unrelated text") == 0.0
    assert v._compute_keyword_overlap(set(), "anything") == 0.5


# --------------------------------------------------------------------------- #
# validate()
# --------------------------------------------------------------------------- #


def test_no_chunks_is_invalid():
    result = RetrievalValidator().validate("q", [])
    assert result.is_valid is False
    assert result.confidence == 0.0
    assert result.reason == "No chunks to validate"


def test_keyword_only_scoring_without_embedder():
    # 2 keywords -> kw_weight 0.6, emb_weight 0.4, neutral embedding 0.5
    v = RetrievalValidator(min_similarity=0.5)
    chunks = [
        {"chunk_id": "hit", "chunk_text": "Breast cancer screening."},
        {"chunk_id": "miss", "chunk_text": "Quarterly sales report."},
    ]
    result = v.validate("breast cancer", chunks)

    assert [c["chunk_id"] for c in result.validated_chunks] == ["hit"]
    assert [c["chunk_id"] for c in result.rejected_chunks] == ["miss"]
    assert result.validated_chunks[0]["validation_score"] == pytest.approx(0.8)
    assert result.rejected_chunks[0]["validation_score"] == pytest.approx(0.2)
    assert result.is_valid and result.confidence == pytest.approx(0.8)
    # Input chunks are not mutated.
    assert "validation_score" not in chunks[0]


def test_accepts_text_key_as_well_as_chunk_text():
    v = RetrievalValidator(min_similarity=0.5)
    result = v.validate("breast cancer", [{"text": "breast cancer"}])
    assert result.is_valid


def test_embedding_similarity_is_blended_in():
    query = "tumor growth signalling pathways"  # >2 keywords -> 0.4 kw / 0.6 emb
    emb = StubEmbedder(
        {
            query: [1, 0, 0],
            "semantic match": [1, 0, 0],
            "opposite": [-1, 0, 0],
        }
    )
    v = RetrievalValidator(embedding_model=emb, min_similarity=0.3)
    result = v.validate(
        query,
        [{"chunk_text": "semantic match"}, {"chunk_text": "opposite"}],
    )

    scores = {c["chunk_text"]: c["validation_score"] for c in result.validated_chunks}
    rejected = {c["chunk_text"]: c["validation_score"] for c in result.rejected_chunks}
    assert scores == {"semantic match": pytest.approx(0.6)}
    assert rejected == {"opposite": pytest.approx(-0.6)}
    # Chunk texts are embedded in a single batch call.
    assert emb.calls[-1] == ["semantic match", "opposite"]


def test_precomputed_query_embedding_is_ignored_without_embedder():
    # With no model the chunks can't be embedded, so the neutral 0.5 is used.
    v = RetrievalValidator(min_similarity=0.0)
    result = v.validate(
        "x y", [{"chunk_text": "z"}], query_embedding=np.array([1.0, 0.0])
    )
    assert result.validated_chunks[0]["validation_score"] == pytest.approx(0.5)


def test_invalid_result_suggests_retry_query():
    v = RetrievalValidator(min_similarity=0.99)
    r1 = v.validate("breast cancer", [{"chunk_text": "sales"}])
    assert not r1.is_valid
    assert r1.reason == "Insufficient relevance"
    assert r1.retry_query == "What is breast cancer?"

    r2 = v.validate("what is cancer?", [{"chunk_text": "sales"}])
    assert r2.retry_query == "detailed information about what is cancer?"


# --------------------------------------------------------------------------- #
# validate_with_retry()
# --------------------------------------------------------------------------- #


def test_retry_uses_rewritten_query_until_valid():
    seen = []

    def retrieve(q):
        seen.append(q)
        # Only the rewritten query finds something relevant.
        if q.startswith("What is"):
            return [{"chunk_text": "breast cancer overview"}]
        return [{"chunk_text": "sales figures"}]

    v = RetrievalValidator(min_similarity=0.5, max_retries=3)
    result, attempts = v.validate_with_retry("breast cancer", retrieve)

    assert result.is_valid
    assert attempts == 1
    assert seen == ["breast cancer", "What is breast cancer?"]


def test_retry_gives_up_after_max_retries():
    calls = []

    def retrieve(q):
        calls.append(q)
        return [{"chunk_text": "nothing relevant"}]

    v = RetrievalValidator(min_similarity=0.99, max_retries=2)
    result, attempts = v.validate_with_retry("cancer", retrieve)

    assert not result.is_valid
    assert attempts == 2
    assert len(calls) == 3  # initial + 2 retries


def test_initial_chunks_skip_first_retrieval():
    calls = []
    v = RetrievalValidator(min_similarity=0.0, max_retries=1)
    result, attempts = v.validate_with_retry(
        "cancer", lambda q: calls.append(q) or [], initial_chunks=[{"chunk_text": "x"}]
    )
    assert result.is_valid and attempts == 0
    assert calls == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug: `max_retries or Config.MAX_RETRIES` treats an explicit 0 as unset, "
        "so retries cannot be disabled."
    ),
)
def test_max_retries_zero_disables_retries():
    assert RetrievalValidator(max_retries=0).max_retries == 0


# --------------------------------------------------------------------------- #
# LLMValidator
# --------------------------------------------------------------------------- #


class StubLLM:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.prompts = reply, exc, []

    def generate_content(self, prompt):
        self.prompts.append(prompt)
        if self.exc:
            raise self.exc
        return SimpleNamespace(text=self.reply)


def test_llm_validator_without_client_accepts():
    assert LLMValidator().validate_chunk("q", "c") == (True, 0.5)


@pytest.mark.parametrize(
    "reply, expected",
    [
        ("RELEVANT: 87", (True, 0.87)),
        ("relevant: 150", (True, 1.0)),
        ("NOT_RELEVANT: 20", (False, 0.2)),
        ("NOT_RELEVANT", (False, 0.5)),
    ],
)
def test_llm_validator_parses_reply(reply, expected):
    ok, conf = LLMValidator(StubLLM(reply)).validate_chunk("q", "chunk")
    assert ok is expected[0]
    assert conf == pytest.approx(expected[1])


def test_llm_validator_truncates_chunk_in_prompt():
    llm = StubLLM("RELEVANT: 90")
    LLMValidator(llm).validate_chunk("q", "x" * 2000)
    assert "x" * 500 in llm.prompts[0]
    assert "x" * 501 not in llm.prompts[0]


def test_llm_validator_fails_open_on_error():
    assert LLMValidator(StubLLM(exc=RuntimeError("boom"))).validate_chunk("q", "c") == (
        True,
        0.5,
    )
