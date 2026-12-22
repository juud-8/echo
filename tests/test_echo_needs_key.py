"""A spoken request with no API key yet: Echo says it needs one (the app shows the key field), nothing else."""

from types import SimpleNamespace

from freefall.live.agent import LiveAgent


def _agent(key):
    a = object.__new__(LiveAgent)
    a.s = SimpleNamespace(cfg=SimpleNamespace(provider="anthropic:claude-haiku-5-5", api_key=lambda vendor: key))
    return a


def test_a_planner_without_its_key_is_noticed(monkeypatch):
    monkeypatch.delenv("ECHO_PLAN_MODEL", raising=False)
    assert _agent(None)._planner_key_missing(SimpleNamespace(_key=None))
    assert not _agent("k")._planner_key_missing(SimpleNamespace(_key="k"))


def test_a_local_planner_needs_no_key(monkeypatch):
    monkeypatch.setenv("ECHO_PLAN_MODEL", "llamacpp:some-model")
    assert not _agent(None)._planner_key_missing(SimpleNamespace(_key=None))
