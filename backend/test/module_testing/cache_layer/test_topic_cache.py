"""TopicCacheManager: 3-level promotion/demotion/eviction and SQLite persistence.

Every test gets its own SQLite file under tmp_path and small capacities.
"""
import os
import sys

import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from cache_layer.cache import TopicCacheManager
from cache_layer.TopicState import TopicKey
from config import Config


@pytest.fixture
def make_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "METADATA_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(Config, "L1_CAPACITY", 2)
    monkeypatch.setattr(Config, "L2_CAPACITY", 2)
    monkeypatch.setattr(Config, "L3_CAPACITY", 3)
    monkeypatch.setattr(Config, "L3_THRESHOLD", 3)  # access_count to reach L2
    monkeypatch.setattr(Config, "L2_THRESHOLD", 5)  # access_count to reach L1
    return TopicCacheManager


def key(label: str) -> TopicKey:
    return TopicKey(topic_label=label, modality_filter="text", retrieval_policy="default")


def level_of(cache, k):
    return cache.directory[k].level


def hit(cache, k, times):
    for _ in range(times):
        assert cache.lookup(k) is not None


def test_topic_key_is_hashable_value_object():
    assert key("a") == key("a")
    assert len({key("a"), key("a"), key("b")}) == 2


def test_miss_returns_none(make_cache):
    assert make_cache().lookup(key("nope")) is None


def test_insert_lands_in_l3_with_initial_state(make_cache):
    cache = make_cache()
    state = cache.insert_new(key("a"), ["c1", "c2"])

    assert state.cached_chunk_ids == ["c1", "c2"]
    assert state.access_count == 1
    assert level_of(cache, key("a")) == 3
    assert cache.debug_counts() == {"L1": 0, "L2": 0, "L3": 1, "TOTAL": 1}


def test_insert_existing_key_keeps_original_state(make_cache):
    cache = make_cache()
    cache.insert_new(key("a"), ["old"])
    state = cache.insert_new(key("a"), ["new"])
    assert state.cached_chunk_ids == ["old"]
    assert cache.debug_counts()["TOTAL"] == 1


def test_lookup_updates_access_stats(make_cache):
    cache = make_cache()
    first = cache.insert_new(key("a"), ["c"])
    ts = first.last_access_ts

    state = cache.lookup(key("a"))
    assert state.access_count == 2
    assert state.last_access_ts >= ts
    assert state.score == pytest.approx(2.1)


def test_promotion_l3_to_l2_to_l1(make_cache):
    cache = make_cache()
    k = key("hot")
    cache.insert_new(k, ["c"])  # access_count 1

    hit(cache, k, 1)  # 2
    assert level_of(cache, k) == 3
    hit(cache, k, 1)  # 3 -> L2
    assert level_of(cache, k) == 2
    hit(cache, k, 1)  # 4
    assert level_of(cache, k) == 2
    hit(cache, k, 1)  # 5 -> L1
    assert level_of(cache, k) == 1
    assert cache.debug_dump_levels() == {"L1": [k], "L2": [], "L3": []}


def test_l3_evicts_least_recently_used(make_cache):
    cache = make_cache()  # L3 capacity 3
    for label in "abc":
        cache.insert_new(key(label), [label])

    cache.lookup(key("a"))  # 'a' becomes most recent; 'b' is now LRU
    cache.insert_new(key("d"), ["d"])

    assert cache.lookup(key("b")) is None
    assert set(cache.L3) == {key("a"), key("c"), key("d")}
    cache.debug_counts()  # invariants hold


def test_l1_overflow_demotes_oldest_to_l2(make_cache):
    cache = make_cache()  # L1 capacity 2
    for label in "abc":
        cache.insert_new(key(label), [label])
        hit(cache, key(label), 4)  # access_count 5 -> L1

    assert list(cache.L1) == [key("b"), key("c")]
    assert list(cache.L2) == [key("a")]
    assert level_of(cache, key("a")) == 2
    cache.debug_counts()


def test_l2_overflow_demotes_oldest_to_l3(make_cache):
    cache = make_cache()  # L2 capacity 2
    for label in "abc":
        cache.insert_new(key(label), [label])
        hit(cache, key(label), 2)  # access_count 3 -> L2

    assert list(cache.L2) == [key("b"), key("c")]
    assert key("a") in cache.L3
    cache.debug_counts()


def test_demotion_cascade_can_evict_from_l3(make_cache):
    cache = make_cache()  # L3 capacity 3, L2 capacity 2
    # Fill L3 with cold keys.
    for label in "xyz":
        cache.insert_new(key(label), [label])
    # Three warm keys go through L3 -> L2; the third pushes one back down,
    # overflowing L3 and evicting its oldest entry.
    for label in "abc":
        cache.insert_new(key(label), [label])
        hit(cache, key(label), 2)

    counts = cache.debug_counts()
    assert counts["L2"] == 2
    assert counts["L3"] <= 3
    assert counts["TOTAL"] == counts["L1"] + counts["L2"] + counts["L3"]


def test_state_survives_restart(make_cache):
    cache = make_cache()
    cache.insert_new(key("cold"), ["c1"])
    cache.insert_new(key("warm"), ["w1", "w2"])
    hit(cache, key("warm"), 2)  # -> L2

    reloaded = make_cache()

    assert reloaded.debug_counts() == cache.debug_counts()
    assert level_of(reloaded, key("warm")) == 2
    state = reloaded.directory[key("warm")].state
    assert state.cached_chunk_ids == ["w1", "w2"]
    assert state.access_count == 3


def test_evicted_entries_are_deleted_from_disk(make_cache):
    cache = make_cache()
    for label in "abcd":  # capacity 3 -> 'a' evicted
        cache.insert_new(key(label), [label])

    reloaded = make_cache()
    assert key("a") not in reloaded.directory
    assert reloaded.debug_counts()["TOTAL"] == 3
