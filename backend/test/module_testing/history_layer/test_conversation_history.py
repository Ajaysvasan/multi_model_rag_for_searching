"""ConversationHistory: semantic lookup, dedup by topic, TTL and persistence."""
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

import history_layer.history as history_mod
from cache_layer.TopicState import TopicKey
from history_layer.history import ConversationHistory


def key(label: str) -> TopicKey:
    return TopicKey(topic_label=label, modality_filter="text", retrieval_policy="default")


def vec(*xs):
    return np.asarray(xs, dtype=np.float32)


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    # Replace only the module's reference, not the global time.time.
    monkeypatch.setattr(history_mod, "time", SimpleNamespace(time=c))
    return c


@pytest.fixture
def make_history(tmp_path, clock):
    db = str(tmp_path / "sub" / "history.db")  # parent dir is created on init

    def _make(**kw):
        kw.setdefault("session_id", "s1")
        kw.setdefault("db_path", db)
        return ConversationHistory(**kw)

    return _make


def test_empty_history_has_no_match(make_history):
    h = make_history()
    assert h.size() == 0
    assert h.find_similar(vec(1, 0, 0)) is None


def test_finds_entry_above_threshold(make_history):
    h = make_history(sim_threshold=0.9)
    h.add_or_update(key("cancer"), vec(1, 0, 0), ["c1", "c2"])

    assert h.find_similar(vec(2, 0.1, 0)) == ["c1", "c2"]  # scale-invariant
    assert h.find_similar(vec(0, 1, 0)) is None


def test_most_recent_matching_entry_wins(make_history, clock):
    h = make_history(sim_threshold=0.5)
    h.add_or_update(key("old"), vec(1, 0, 0), ["old"])
    clock.t += 1
    h.add_or_update(key("new"), vec(1, 0.2, 0), ["new"])

    assert h.find_similar(vec(1, 0.1, 0)) == ["new"]


def test_same_topic_replaces_previous_entry(make_history):
    h = make_history()
    h.add_or_update(key("t"), vec(1, 0, 0), ["a"])
    h.add_or_update(key("t"), vec(0, 1, 0), ["b"])

    assert h.size() == 1
    assert h.find_similar(vec(0, 1, 0)) == ["b"]
    assert h.find_similar(vec(1, 0, 0)) is None


def test_stored_embeddings_are_normalized(make_history):
    h = make_history()
    h.add_or_update(key("t"), vec(3, 4, 0), ["a"])
    assert np.linalg.norm(h._entries[-1].query_embedding) == pytest.approx(1.0)


def test_zero_vector_does_not_crash(make_history):
    h = make_history()
    h.add_or_update(key("t"), vec(0, 0, 0), ["a"])
    assert h.find_similar(vec(0, 0, 0)) is None


def test_max_size_drops_oldest_in_memory(make_history, clock):
    h = make_history(max_size=2, sim_threshold=0.99)
    for i, v in enumerate([vec(1, 0, 0), vec(0, 1, 0), vec(0, 0, 1)]):
        clock.t += 1
        h.add_or_update(key(f"t{i}"), v, [f"c{i}"])

    assert h.size() == 2
    assert h.find_similar(vec(1, 0, 0)) is None
    assert h.find_similar(vec(0, 0, 1)) == ["c2"]


def test_stale_entries_expire(make_history, clock):
    h = make_history(max_age_seconds=60)
    h.add_or_update(key("t"), vec(1, 0, 0), ["a"])

    clock.t += 59
    assert h.find_similar(vec(1, 0, 0)) == ["a"]

    clock.t += 2
    assert h.find_similar(vec(1, 0, 0)) is None
    assert h.size() == 0
    # And they are gone from disk too.
    assert make_history(max_age_seconds=60).size() == 0


def test_history_persists_across_instances(make_history, clock):
    h = make_history()
    h.add_or_update(key("a"), vec(1, 0, 0), ["a1"])
    clock.t += 1
    h.add_or_update(key("b"), vec(0, 1, 0), ["b1", "b2"])

    reloaded = make_history()
    assert reloaded.size() == 2
    assert reloaded.find_similar(vec(0, 1, 0)) == ["b1", "b2"]
    # Oldest first, newest last — same order as the original deque.
    assert [e.topic_key for e in reloaded._entries] == [key("a"), key("b")]


def test_reload_respects_max_size_keeping_newest(make_history, clock):
    h = make_history(max_size=5)
    for i in range(5):
        clock.t += 1
        h.add_or_update(key(f"t{i}"), vec(1, i, 0), [f"c{i}"])

    small = make_history(max_size=2)
    assert [e.topic_key for e in small._entries] == [key("t3"), key("t4")]


def test_sessions_are_isolated(make_history):
    make_history(session_id="alice").add_or_update(key("t"), vec(1, 0, 0), ["a"])
    bob = make_history(session_id="bob")

    assert bob.size() == 0
    assert bob.find_similar(vec(1, 0, 0)) is None


def test_clear_only_wipes_own_session(make_history):
    alice = make_history(session_id="alice")
    alice.add_or_update(key("t"), vec(1, 0, 0), ["a"])
    make_history(session_id="bob").add_or_update(key("t"), vec(1, 0, 0), ["b"])

    alice.clear_session()

    assert alice.size() == 0
    assert make_history(session_id="alice").size() == 0
    assert make_history(session_id="bob").size() == 1
