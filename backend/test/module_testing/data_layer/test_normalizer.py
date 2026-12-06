"""TextNormalizer and the normalization profiles used at ingestion."""
import os
import sys

import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from data_layer.ingest.chunker import split_paragraphs
from data_layer.ingest.normalizer import NormalizationProfiles, TextNormalizer


@pytest.mark.parametrize("value", ["", None])
def test_empty_input_returns_empty_string(value):
    assert TextNormalizer().normalize_text(value) == ""


def test_default_lowercases_and_collapses_whitespace():
    assert TextNormalizer().normalize_text("  Hello   WORLD\t\n again  ") == (
        "hello world again"
    )


def test_urls_are_replaced_with_placeholder():
    n = TextNormalizer(lowercase=False, remove_urls=True)
    out = n.normalize_text("see https://example.com/a?b=1 and www.example.org now")
    assert "example" not in out
    assert out.count("[URL]") == 2
    assert out.startswith("see ") and out.endswith(" now")


def test_emails_are_replaced_with_placeholder():
    n = TextNormalizer(lowercase=False, remove_emails=True)
    assert n.normalize_text("mail a.b+c@mail.example.com today") == (
        "mail [EMAIL] today"
    )


def test_numbers_and_punctuation_can_be_removed():
    n = TextNormalizer(remove_numbers=True, remove_punctuation=True)
    assert n.normalize_text("Room 101, floor 3!") == "room floor"


def test_special_chars_keep_basic_punctuation():
    n = TextNormalizer(lowercase=False, remove_special_chars=True)
    assert n.normalize_text("Price: $9.99 (approx) — ok?") == "Price: 9.99 approx ok?"


def test_newline_normalization_joins_lines_and_keeps_paragraph_breaks():
    n = TextNormalizer(
        lowercase=False, remove_extra_whitespace=False, remove_newlines=True
    )
    out = n.normalize_text("line one\nline two\n\n\n  \nnext para")
    assert out == "line one line two\n\nnext para"


def test_normalize_all_maps_every_file(capsys):
    n = TextNormalizer()
    out = n.normalize_all({"a.txt": "  A  ", "b.txt": "B\nC"})
    assert out == {"a.txt": "a", "b.txt": "b c"}


def test_minimal_profile_preserves_case_urls_and_emails():
    text = "Mail Bob@Example.com at https://Example.com"
    assert NormalizationProfiles.minimal().normalize_text(text) == text


def test_rag_profile_scrubs_contacts_and_preserves_case():
    text = (
        "Contact support@example.com or https://example.com.\n"
        "Price: $99.99 at 123 Main St."
    )
    out = NormalizationProfiles.rag_ingestion().normalize_text(text)

    assert "[EMAIL]" in out and "[URL]" in out
    assert "Contact" in out and "Main St" in out
    assert "$99.99" in out and "123" in out
    assert "\n" not in out


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug: rag_ingestion() normalizes paragraph breaks to '\\n\\n' and then "
        "remove_extra_whitespace collapses them to ' ', so every document reaches "
        "the chunker as one paragraph. Anything over max_tokens is then split "
        "one sentence per chunk (~10-word chunks instead of ~CHUNK_SIZE)."
    ),
)
def test_rag_profile_preserves_paragraph_breaks_for_the_chunker():
    out = NormalizationProfiles.rag_ingestion().normalize_text(
        "Para one\nwraps here.\n\n\nPara   two."
    )
    assert out == "Para one wraps here.\n\nPara two."
    assert len(split_paragraphs(out)) == 2


@pytest.mark.xfail(strict=True, reason="Same paragraph-collapse bug as above.")
def test_ingestion_normalize_then_chunk_produces_target_sized_chunks():
    from config import Config
    from data_layer.ingest.chunker import TextChunker, estimate_tokens

    doc = "\n\n".join(
        " ".join(f"This is sentence {s} of paragraph {p} in the report." for s in range(8))
        for p in range(20)
    )
    text = NormalizationProfiles.rag_ingestion().normalize_text(doc)
    # Same construction as system_services/server/ingestion_orchestrator.py
    chunker = TextChunker(
        target_tokens=Config.CHUNK_SIZE,
        max_tokens=int(Config.CHUNK_SIZE * 1.25),
        overlap_tokens=Config.CHUNK_OVERLAP,
    )
    chunks = chunker.chunk(text, "doc", "n")

    avg_tokens = sum(estimate_tokens(c.text) for c in chunks) / len(chunks)
    assert avg_tokens >= Config.CHUNK_SIZE / 2
