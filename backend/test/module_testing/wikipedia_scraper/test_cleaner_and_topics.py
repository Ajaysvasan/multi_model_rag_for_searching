"""Wikipedia scraper: TextCleaner and TopicAssigner."""
import os
import sys

import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from wikipedia_scraper.cleaner import TextCleaner
from wikipedia_scraper.topic_assigner import TopicAssigner


@pytest.fixture
def cleaner():
    return TextCleaner(config=None)


@pytest.fixture
def assigner():
    return TopicAssigner(config=None)


# --------------------------------------------------------------------------- #
# TextCleaner
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["", None])
def test_clean_empty(cleaner, value):
    assert cleaner.clean(value) == ""


def test_removes_citation_markers(cleaner):
    text = (
        "Aspirin reduces fever.[1][23] It is cheap.[citation needed] "
        "Dose varies[clarification needed] by age[when?] and weight.[verification needed]"
    )
    assert cleaner.clean(text) == (
        "Aspirin reduces fever. It is cheap. Dose varies by age and weight."
    )


def test_removes_wiki_markup(cleaner):
    text = "{{Infobox drug}}'''Aspirin''' is an ''NSAID'' used for [[pain]] and [[Fever|fevers]]."
    assert cleaner.clean(text) == "Aspirin is an NSAID used for pain and fevers."


def test_normalizes_whitespace(cleaner):
    assert cleaner.clean("  First\t\tline   here.  ") == "First line here."
    assert cleaner._normalize_whitespace("a\n\n\n\n\nb") == "a\n\nb"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug: _preserve_sentence_boundaries uses ([.!?])\\s*([A-Z]); the \\s* "
        "swallows the paragraph break kept by _normalize_whitespace and "
        "replaces it with a single space."
    ),
)
def test_paragraph_breaks_survive_clean(cleaner):
    text = "  First\t\tline.\n\n\n\n\nSecond   paragraph.  "
    assert cleaner.clean(text) == "First line.\n\nSecond paragraph."


def test_inserts_space_after_sentence_end(cleaner):
    assert cleaner.clean("One.Two!Three?Four") == "One. Two! Three? Four"


def test_does_not_split_decimals_or_lowercase(cleaner):
    assert cleaner.clean("Dose is 2.5 mg e.g. daily") == "Dose is 2.5 mg e.g. daily"


def test_clean_section(cleaner):
    out = cleaner.clean_section(
        {"heading": "  ''Uses''  ", "text": "Pain relief.[4]", "level": 2}
    )
    assert out == {"heading": "Uses", "text": "Pain relief.", "level": 2}


# --------------------------------------------------------------------------- #
# TopicAssigner
# --------------------------------------------------------------------------- #


def _page(title, sections=(), topic_id="cancer"):
    return {"title": title, "topic_id": topic_id, "sections": list(sections)}


def test_assign_sets_primary_and_secondary(assigner):
    page = _page(
        "Lung cancer",
        [{"heading": "Risk", "text": "Smoking and diabetes increase risk."}],
    )
    out = assigner.assign(page)

    assert out["primary_topic_id"] == "cancer"
    assert set(out["secondary_topics"]) == {"respiratory", "diabetes"}
    # Primary topic is never repeated as secondary.
    assert "cancer" not in out["secondary_topics"]
    # Input is not mutated.
    assert "primary_topic_id" not in page


def test_no_keywords_no_secondary(assigner):
    out = assigner.assign(_page("Bone fracture", [{"heading": "Cast", "text": "Rest."}]))
    assert out["secondary_topics"] == []


def test_multi_word_keywords_match(assigner):
    out = assigner.assign(_page("Health policy in Europe", topic_id="cardiovascular"))
    assert "public_health" in out["secondary_topics"]


def test_only_first_500_chars_of_section_text_are_scanned(assigner):
    text = ("x " * 300) + "insulin"
    out = assigner.assign(_page("Something", [{"heading": "", "text": text}]))
    assert "diabetes" not in out["secondary_topics"]


def test_missing_sections_key_is_tolerated(assigner):
    out = assigner.assign({"title": "Heart attack", "topic_id": "cancer"})
    assert out["secondary_topics"] == ["cardiovascular"]
