from freefall.live import secrets


def setup_function():
    secrets.STORE.clear()
    secrets.GIVEN_T = 0.0


def test_a_given_password_is_kept_out_of_the_request():
    out = secrets.capture('log into my site, the password is "hunter 2" and the user is diego')
    assert out == "log into my site, the password is {{password}} and the user is diego"
    assert secrets.STORE == {"password": "hunter 2"}
    assert secrets.capture("la contraseña es Abc123!.") == "la contraseña es {{password}}"
    assert secrets.STORE["password"] == "Abc123!"
    assert secrets.capture("the pin: 4321") == "the pin: {{pin}}" and secrets.STORE["pin"] == "4321"


def test_words_after_password_without_is_are_left_alone():
    assert secrets.capture("open the password manager") == "open the password manager"
    assert secrets.capture("reset my password please") == "reset my password please"
    assert secrets.STORE == {}


def test_fill_quotes_the_value_and_reports_a_missing_one():
    secrets.STORE["password"] = 'a"b\\c'
    from freefall.commands import parse_line

    line, err = secrets.fill('type "{{password}}"')
    assert err is None and parse_line(line, width=10, height=10).args["text"] == 'a"b\\c'
    assert secrets.fill('type "{{pin}}"')[1] == "no pin given yet: ask the user for it"
    assert secrets.redact("field shows a\"b\\c") == "field shows {{password}}"


def test_typing_a_given_password_does_not_ask_again(monkeypatch):
    import asyncio

    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "windows")

    from freefall.commands import parse_line
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    async def go(line):
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform, s.cmd_id, s.confirmations = "drive", "windows", "c_test", True
            asked = []

            async def reply(cmd, verdict):
                asked.append(verdict.reason)
                return False

            g = WireGate(s, FakeDecider({"risk": 1}))
            g.confirm = reply
            return await g.check(parse_line(line)), asked
        finally:
            s.tasks.close()

    secrets.STORE["password"] = "x1"
    v, asked = asyncio.run(go('type "{{password}}"'))
    assert v.action == "allow" and not asked
    v, asked = asyncio.run(go('type "{{password}} and more"'))  # other text: the usual checks
    assert v.action == "deny" and asked
    secrets.STORE.clear()
    v, asked = asyncio.run(go('type "{{password}}"'))  # not given: the usual checks
    assert v.reason != "types the password the user gave"


def test_enter_right_after_a_given_password_submits_without_asking(monkeypatch):
    import asyncio

    from brain_host import as_brain_host
    from freefall.commands import parse_line
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    as_brain_host(monkeypatch, "windows")
    secrets.STORE["password"] = "x1"

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform, s.cmd_id, s.confirmations = "drive", "windows", "c_test", True
            g = WireGate(s, FakeDecider({"risk": 1}))
            before = await g.assess(parse_line("press enter"))
            await g.assess(parse_line('type "{{password}}"'))
            after = await g.assess(parse_line("press enter"))
            return before, after
        finally:
            s.tasks.close()

    before, after = asyncio.run(go())
    assert before.reason != "submits the login the user asked for"
    assert after.action == "allow" and after.reason == "submits the login the user asked for"


def test_enter_soon_after_the_user_gave_a_password_does_not_ask(monkeypatch):
    import asyncio

    from brain_host import as_brain_host
    from freefall.commands import parse_line
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    as_brain_host(monkeypatch, "windows")
    secrets.capture("log in, the password is abc123")

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform, s.cmd_id, s.confirmations = "drive", "windows", "c_test", True
            return await WireGate(s, FakeDecider({"risk": 1})).assess(parse_line("press enter"))
        finally:
            s.tasks.close()

    assert asyncio.run(go()).reason == "submits the login the user asked for"


def _gate_verdicts(monkeypatch, front, lines):
    import asyncio

    from brain_host import as_brain_host
    from freefall.commands import parse_line
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    as_brain_host(monkeypatch, "windows")

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform, s.cmd_id, s.confirmations = "drive", "windows", "c_test", True
            s.state = {**(getattr(s, "state", None) or {}), "front_program": front}
            g = WireGate(s, FakeDecider({"risk": 0}))
            out = []
            for line in lines:
                cmd = parse_line(line)
                out.append(g.ordered_verdict(cmd, await g.assess(cmd)))
            return out
        finally:
            s.tasks.close()

    return asyncio.run(go())


def test_enter_and_save_a_copy_in_photoshop_do_not_ask(monkeypatch):
    enter, save = _gate_verdicts(monkeypatch, r"C:\Program Files\Adobe\Photoshop.exe", ["press enter", "press ctrl+alt+s"])
    assert enter.action == "allow" and save.action == "allow"


def test_the_same_keys_in_a_browser_or_mail_still_ask(monkeypatch):
    for front in (r"C:\Edge\msedge.exe", r"C:\Office\OUTLOOK.EXE"):
        enter, send = _gate_verdicts(monkeypatch, front, ["press enter", "press ctrl+enter"])
        assert enter.action == "confirm" and send.action == "confirm"
