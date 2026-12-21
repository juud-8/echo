"""Tests for Day 21: local UserProfile facts and pre-send formatting verification gate."""
from __future__ import annotations

from freefall.live.agent import _defer_unverified_send
from freefall.live.profile import UserProfile


def test_user_profile_reads_local_toml_and_injects_only_on_self_reference(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[profile]\nname = "Alex Rivera"\nemail = "alex@example.com"\n',
        encoding="utf-8",
    )
    prof = UserProfile(config_dir=tmp_path)
    facts = prof.load()
    assert facts.name == "Alex Rivera"
    assert facts.email == "alex@example.com"

    # Injected on self-referential requests (EN + ES)
    h1 = prof.hint_for("Compose an email to myself in Georgia font")
    assert "alex@example.com" in h1 and "Alex Rivera" in h1
    h2 = prof.hint_for("Envíame un correo de prueba")
    assert "alex@example.com" in h2

    # NOT injected on unrelated tasks (zero prompt bloat / zero leakage)
    assert prof.hint_for("Open Calculator and compute 15% of 240") == ""

    # Dedicated profile.toml overrides config.toml [profile]
    (tmp_path / "profile.toml").write_text(
        'email = "alex.personal@example.org"\nwork_email = "alex@work.example.org"\n',
        encoding="utf-8",
    )
    h3 = prof.hint_for("Send this to my email")
    assert "alex.personal@example.org" in h3
    assert "alex@work.example.org" in h3


def test_defer_unverified_send_holds_send_until_formatting_verified():
    goal = 'Compose an email to myself, put the body in Georgia font, and send it'
    bundled = [
        'type "Hello world"',
        "press ctrl+a",
        'click @"Opciones de formato"',
        'click @"Fuente"',
        'click @"Georgia"',
        'click @"Enviar"',
    ]
    # Bundled formatting + Enviar: holds Enviar so formatting runs and is verified first!
    kept, held = _defer_unverified_send(goal, bundled, step=1, history=[])
    assert held == 'click @"Enviar"'
    assert kept == bundled[:-1]

    # Step 1 trying to click Enviar straight away without formatting ever having run: held!
    kept2, held2 = _defer_unverified_send(goal, ['click @"Enviar"'], step=1, history=[])
    assert held2 == 'click @"Enviar"'
    assert kept2 == []

    # Step 2 AFTER formatting ran and planner visually verified Georgia on screen: allowed!
    kept3, held3 = _defer_unverified_send(
        goal,
        ['click @"Enviar"'],
        step=2,
        history=['ran 3 command(s) [click @"Opciones de formato" / click @"Fuente" / click @"Georgia"], result: ok'],
    )
    assert held3 is None
    assert kept3 == ['click @"Enviar"']

    # Non-formatting email task: not deferred
    kept4, held4 = _defer_unverified_send("Send a quick hello email", ['click @"Enviar"'], step=1, history=[])
    assert held4 is None
    assert kept4 == ['click @"Enviar"']
