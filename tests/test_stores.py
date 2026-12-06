"""Tests for the JSON-lines store behind ``mall()`` slots."""

from hedger.data.stores import JsonlStore


def _n_lines(store: JsonlStore) -> int:
    return len(store.path.read_text().splitlines())


def test_unchanged_rewrite_appends_nothing_even_after_reload(tmp_path):
    """The hourly re-journal of a stale bar's signal must not grow the file."""
    path = tmp_path / "signals.jsonl"
    key = ("sma_crossover", "default:SPY", "2026-12-05T00:00:00+00:00")
    value = {"score": 0.0, "meta": {"fast": 20, "slow": 50, "fast_ma": 731.758405}}

    s = JsonlStore(path)
    s[key] = value
    s[key] = dict(value)
    assert _n_lines(s) == 1

    # A fresh process reads the key back as a tuple and the value from JSON.
    s2 = JsonlStore(path)
    s2[key] = dict(value)
    assert _n_lines(s2) == 1


def test_changed_value_is_appended_and_wins_on_reload(tmp_path):
    path = tmp_path / "signals.jsonl"
    s = JsonlStore(path)
    s["k"] = {"fast_ma": 731.758405}
    s["k"] = {"fast_ma": 731.778905}  # a revised bar
    assert _n_lines(s) == 2
    assert JsonlStore(path)["k"] == {"fast_ma": 731.778905}
