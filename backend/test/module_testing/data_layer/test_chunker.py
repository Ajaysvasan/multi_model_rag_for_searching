"""TextChunker, paragraph splitting and chunk ids.

Pure Python: no models, no index, milliseconds.
"""
import os
import sys

import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from data_layer.ingest.chunker import (
    CHUNK_VERSION,
    TextChunker,
    estimate_tokens,
    generate_chunk_id,
    split_paragraphs,
)


def _para(n_words: int, tag: str) -> str:
    return " ".join(f"{tag}{i}" for i in range(n_words))


def _sentences(n: int, tag: str = "s") -> str:
    return " ".join(f"{tag} number {i} has several words in it." for i in range(n))


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def test_estimate_tokens_is_three_quarters_of_words():
    assert estimate_tokens("") == 0
    assert estimate_tokens("one") == 0  # int(0.75)
    assert estimate_tokens("one two three four") == 3
    assert estimate_tokens("  spaced\t\tout \n words  ") == 2


def test_split_paragraphs_offsets_point_back_into_source():
    text = "First para.\n\nSecond para here.\n\n\n\nThird."
    paras = split_paragraphs(text)

    assert [p[0] for p in paras] == ["First para.", "Second para here.", "Third."]
    for para, start, end in paras:
        assert text[start:end] == para


def test_split_paragraphs_ignores_blank_input():
    assert split_paragraphs("") == []
    assert split_paragraphs("\n\n\n\n") == []


def test_split_paragraphs_keeps_single_newlines_inside_a_paragraph():
    paras = split_paragraphs("line one\nline two\n\nnext")
    assert [p[0] for p in paras] == ["line one\nline two", "next"]


def test_generate_chunk_id_is_deterministic_and_input_sensitive():
    kwargs = dict(
        document_id="doc",
        start_char=0,
        end_char=10,
        paragraph_start=0,
        paragraph_end=0,
        normalization_version="rag_v1",
        chunk_version=CHUNK_VERSION,
    )
    hash_a, canonical = generate_chunk_id(**kwargs)
    hash_b, _ = generate_chunk_id(**kwargs)

    assert hash_a == hash_b
    assert len(hash_a) == 64
    assert "doc:doc" in canonical and "char:0-10" in canonical

    for field, value in [
        ("document_id", "other"),
        ("end_char", 11),
        ("normalization_version", "rag_v2"),
        ("chunk_version", "chunk_v2"),
    ]:
        changed, _ = generate_chunk_id(**{**kwargs, field: value})
        assert changed != hash_a, field


def test_generate_chunk_id_without_debug_returns_bare_hash():
    result = generate_chunk_id("d", 0, 1, 0, 0, "n", "c", debug=False)
    assert isinstance(result, str) and len(result) == 64


# --------------------------------------------------------------------------- #
# TextChunker
# --------------------------------------------------------------------------- #


def test_empty_text_yields_no_chunks():
    assert TextChunker().chunk("", "doc", "n") == []


def test_small_document_is_one_chunk():
    text = "Hello world.\n\nSecond paragraph."
    chunks = TextChunker().chunk(text, "doc", "n")

    assert len(chunks) == 1
    c = chunks[0]
    assert c.text == text
    assert (c.start_char, c.end_char) == (0, len(text))
    assert (c.paragraph_start, c.paragraph_end) == (0, 1)
    assert c.chunk_index == 0
    assert c.document_id == "doc"
    assert c.chunk_version == CHUNK_VERSION


def test_paragraphs_are_packed_up_to_target_with_overlap():
    # Each paragraph = 20 words = 15 tokens.
    paras = [_para(20, t) for t in "abcdef"]
    text = "\n\n".join(paras)
    chunker = TextChunker(target_tokens=40, max_tokens=100, overlap_tokens=15)

    chunks = chunker.chunk(text, "doc", "n")

    assert len(chunks) >= 2
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        assert estimate_tokens(c.text) <= chunker.target_tokens
        # With "\n\n" separators and no padding, offsets reproduce the text.
        assert text[c.start_char : c.end_char] == c.text

    # Overlap: each chunk starts with the last paragraph of the previous one.
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.paragraph_start == prev.paragraph_end
        assert nxt.text.split("\n\n")[0] == prev.text.split("\n\n")[-1]

    # Every paragraph is covered.
    assert chunks[0].paragraph_start == 0
    assert chunks[-1].paragraph_end == len(paras) - 1


def test_zero_overlap_produces_disjoint_chunks():
    paras = [_para(20, t) for t in "abcd"]
    text = "\n\n".join(paras)
    # 15 tokens each; a 25-token target fits exactly one paragraph.
    chunks = TextChunker(target_tokens=25, max_tokens=100, overlap_tokens=0).chunk(
        text, "doc", "n"
    )

    assert [c.text for c in chunks] == paras
    assert [(c.paragraph_start, c.paragraph_end) for c in chunks] == [
        (i, i) for i in range(4)
    ]


def test_paragraph_larger_than_target_but_under_max_is_kept_whole():
    big = _para(60, "w")  # 45 tokens: > target 20, < max 100
    chunks = TextChunker(target_tokens=20, max_tokens=100, overlap_tokens=5).chunk(
        big, "doc", "n"
    )
    assert len(chunks) == 1
    assert chunks[0].text == big


def test_overlap_larger_than_room_does_not_loop_forever():
    # Regression: an overlap tail that left no room for the next paragraph
    # used to re-emit the same chunk forever.
    paras = [_para(20, t) for t in "abcde"]  # 15 tokens each
    text = "\n\n".join(paras)
    chunker = TextChunker(target_tokens=30, max_tokens=100, overlap_tokens=30)

    chunks = chunker.chunk(text, "doc", "n")

    assert 1 <= len(chunks) <= len(paras)
    assert chunks[-1].paragraph_end == len(paras) - 1


def test_oversized_paragraph_is_split_by_sentence_with_exact_offsets():
    big = _sentences(10)  # 80 words = 60 tokens
    chunks = TextChunker(target_tokens=20, max_tokens=30, overlap_tokens=5).chunk(
        big, "doc", "n"
    )

    assert len(chunks) == 10
    for i, c in enumerate(chunks):
        assert c.chunk_index == i
        assert big[c.start_char : c.end_char] == c.text
        assert c.text.endswith(".")
        assert (c.paragraph_start, c.paragraph_end) == (0, 0)


def test_chunk_ids_are_stable_and_unique():
    text = "\n\n".join(_para(20, t) for t in "abcdef")
    chunker = TextChunker(target_tokens=40, max_tokens=100, overlap_tokens=15)

    first = chunker.chunk(text, "doc", "n")
    second = chunker.chunk(text, "doc", "n")
    other_doc = chunker.chunk(text, "doc2", "n")

    ids = [c.chunk_id for c in first]
    assert ids == [c.chunk_id for c in second]
    assert len(set(ids)) == len(ids)
    assert not set(ids) & {c.chunk_id for c in other_doc}


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug: when an oversized paragraph arrives while smaller paragraphs are "
        "buffered, the buffer is not flushed first. The buffered paragraph is "
        "emitted later, merged with the paragraph after the oversized one, with "
        "a wrong paragraph_start and a char span covering the oversized paragraph."
    ),
)
def test_oversized_paragraph_flushes_buffered_paragraphs_first():
    a, big, c = "Alpha short para.", _sentences(10), "Gamma short para."
    text = "\n\n".join([a, big, c])

    chunks = TextChunker(target_tokens=20, max_tokens=30, overlap_tokens=5).chunk(
        text, "doc", "n"
    )

    # Chunks come out in document order and never span another chunk's text.
    starts = [ch.start_char for ch in chunks]
    assert starts == sorted(starts)
    assert chunks[0].text == a
    assert (chunks[0].paragraph_start, chunks[0].paragraph_end) == (0, 0)
    assert chunks[-1].text == c
    assert (chunks[-1].paragraph_start, chunks[-1].paragraph_end) == (2, 2)
