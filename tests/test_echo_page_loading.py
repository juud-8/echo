"""`read` on a page that has just opened (found by tests/desktop on 2026-12-22)."""

import asyncio

import pytest

from freefall.live import pagetext

WHOLE = ("Orders", "Delivery notes\nYour order number is 7316.")
NONE = ("Orders", "no readable page or document in front (bring the browser tab forward first)")


def looks(monkeypatch, *pages):
    seen = []

    async def read_front(timeout_s=8.0, limit=None):
        seen.append(1)
        return pages[min(len(seen), len(pages)) - 1]

    monkeypatch.setattr(pagetext, "read_front", read_front)
    monkeypatch.setattr(pagetext, "LOADING_S", 0)
    return seen


@pytest.mark.parametrize(
    ("query", "first", "n"),
    [
        ("order number", WHOLE, 1),
        ("", WHOLE, 1),
        ("", NONE, 2),
        ("order number", NONE, 2),
        ("order number", ("Orders", "Delivery notes"), 2),
        ("", ("Orders", "Delivery notes"), 1),
    ],
)
def test_nothing_found_means_one_more_look(monkeypatch, query, first, n):
    seen = looks(monkeypatch, first, WHOLE)
    title, text = asyncio.run(pagetext.read_loaded(query))
    assert len(seen) == n
    assert title == "Orders" and text == (WHOLE[1] if n == 2 or first is WHOLE else first[1])


def test_a_window_without_text_is_not_read_twice(monkeypatch):
    seen = looks(monkeypatch, ("Game", "this window does not share its text; read it from the screen instead"))
    assert "does not share" in asyncio.run(pagetext.read_loaded("score"))[1]
    assert len(seen) == 1


def test_still_nothing_keeps_the_first_answer(monkeypatch):
    looks(monkeypatch, NONE)
    assert asyncio.run(pagetext.read_loaded())[1] == NONE[1]
