"""Offline bridge tests. No UI, network, or Echo processes."""
import asyncio
import json
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from freefall_service import BrainJob


class Controls(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows job objects")
    def test_client_death_kills_brain(self):
        job = BrainJob()
        processes = []
        try:
            for _ in range(2):
                processes.append(subprocess.Popen(
                    [sys.executable, "-I", "-B", "-c", "import time; time.sleep(60)"],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                ))
            brain, client = processes
            job.assign(brain.pid)
            job.transfer(client.pid)
            self.assertIsNone(brain.poll())
            client.kill()
            client.wait(timeout=5)
            brain.wait(timeout=5)
        finally:
            job.close()
            for p in processes:
                p.kill()
                p.wait()

    def test_controls(self):
        import bridge

        async def run():
            async def messages():
                for msg in ({"type": "live.cancel_turn"}, {"type": "live.undo"},
                            {"type": "live.undo", "steps": 3}, {"type": "live.undo", "steps": True}):
                    yield json.dumps(msg)

            hub = Mock(clients=set(), live_phone=None)
            hub.ff.live = True
            hub.ff.send = AsyncMock(return_value=True)
            client = Mock(send=AsyncMock())
            with patch.object(bridge, "Client", return_value=client):
                await bridge.Hub.handler(hub, messages())
            self.assertEqual([call.args[0] for call in hub.ff.send.await_args_list],
                             [{"op": "live.cancel_turn"}, {"op": "live.undo", "steps": 1},
                              {"op": "live.undo", "steps": 3}])
            self.assertEqual(client.send.await_args.args[0]["type"], "error")

        asyncio.run(run())


    def test_features_ask_and_pause_resume_expiry(self):
        import bridge

        self.assertIn("screen.quality", bridge.FEATURES)
        self.assertIn("ask", bridge.FEATURES)
        self.assertIn("task.pause", bridge.FEATURES)

        async def run():
            hub = Mock(clients=set(), live_phone=None, task_id="t-1", busy=True, paused=False, last_say="")
            hub.broadcast = AsyncMock()
            hub.publish_status = AsyncMock()
            hub.log_end = AsyncMock()
            hub._schedule_pause_expiry = lambda tid, ttl_s=600.0: bridge.Hub._schedule_pause_expiry(hub, tid, ttl_s)
            hub._cancel_pause_expiry = lambda: bridge.Hub._cancel_pause_expiry(hub)
            hub.live_working = False
            hub.end_live_task = AsyncMock()

            # (b) Agent question broadcasts both live.transcript and ask
            await bridge.Hub.on_ff_event(hub, {"ev": "transcript", "role": "agent", "text": "Save to Desktop or Documents?"})
            sent = [c.args[0] for c in hub.broadcast.await_args_list]
            self.assertEqual(sent[0]["type"], "live.transcript")
            self.assertEqual(sent[1]["type"], "ask")
            self.assertEqual(sent[1]["text"], "Save to Desktop or Documents?")

            # (c) Pause -> task.update(state=paused); Resume -> task.update(state=running)
            hub.broadcast.reset_mock()
            await bridge.Hub.on_ff_event(hub, {"ev": "label", "label": "Paused", "detail": "Paused · say continue"})
            sent = [c.args[0] for c in hub.broadcast.await_args_list]
            self.assertTrue(any(m.get("type") == "task.update" and m.get("state") == "paused" for m in sent))

            hub.broadcast.reset_mock()
            await bridge.Hub.on_ff_event(hub, {"ev": "label", "label": "Thinking", "detail": "Resuming…"})
            sent = [c.args[0] for c in hub.broadcast.await_args_list]
            self.assertTrue(any(m.get("type") == "task.update" and m.get("state") == "running" for m in sent))

            # (c) Expiry emits task.done
            hub.broadcast.reset_mock()
            hub.paused = True
            bridge.Hub._schedule_pause_expiry(hub, "t-1", ttl_s=0.05)
            await asyncio.sleep(0.12)
            sent = [c.args[0] for c in hub.broadcast.await_args_list]
            self.assertTrue(any(m.get("type") == "task.done" and m.get("ok") is False for m in sent))

        asyncio.run(run())

    def test_a_carried_out_stop_is_not_a_pause(self):
        """2026-12-22: the brain answers a stop with "Paused" and no detail. That counted as a pause,
        so for ten minutes the bar said "say continue" and no saved job got the screen."""
        import bridge

        async def run(**start):
            hub = Mock(clients=set(), live_phone=None, task_id=None, busy=False, last_say="", _live_idle=None, **start)
            hub.broadcast, hub.publish_status, hub.log_end, hub.end_live_task = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
            await bridge.Hub.on_ff_event(hub, {"ev": "label", "label": "Paused"})
            idle = hub._live_idle
            if idle is not None:
                idle.cancel()
            return hub.paused, [c.args[0] for c in hub.broadcast.await_args_list], idle is not None

        # After the request was over: nothing is paused and nobody is told so.
        self.assertEqual(asyncio.run(run(paused=False, live_working=False)), (False, [], False))
        # It ends a pause.
        self.assertEqual(asyncio.run(run(paused=True, live_working=False)), (False, [{"type": "task.paused", "paused": False}], False))
        # In a request: it ends unless Echo goes on working, as with "Listening".
        self.assertEqual(asyncio.run(run(paused=False, live_working=True)), (False, [], True))
        self.assertEqual(asyncio.run(run(paused=True, live_working=True))[::2], (False, True))

    def test_duplicate_task_start_and_short_done_summary(self):
        import bridge

        self.assertEqual(bridge._short_done_summary("Opened https://mail.google.com in Chrome", "open Gmail"), "Done.")
        self.assertEqual(bridge._short_done_summary("Done", "open YouTube"), "Done.")
        self.assertIn("Tokyo", bridge._short_done_summary("Tokyo is the capital of Japan.", "What is the capital of Japan?"))

        async def run():
            hub = Mock(clients=set(), live_phone=None, task_id=None, busy=False, last_say="")
            hub._last_task_text = ""
            hub._last_sent = ("", [], -1e9)
            hub._is_duplicate_task = lambda tid, text: bridge.Hub._is_duplicate_task(hub, tid, text)
            hub.broadcast = AsyncMock()
            hub.publish_status = AsyncMock()
            hub.log_end = AsyncMock()
            hub.ff = Mock(live=True, task_running=False)  # a typed request goes to the live session
            hub.ff.send = AsyncMock(return_value=True)
            hub.first_run = None  # a key is saved and the models are here
            c = Mock(send=AsyncMock(), local=False)  # the phone

            # First task starts normally
            await bridge.Hub.start_task(hub, c, {"id": "t1", "text": "open Gmail"})
            self.assertEqual(hub.ff.send.await_count, 1)

            # The same request again at once is one request. Echo does not answer "Done." to the
            # second one: it did nothing for it (tests/test_echo_bridge_requests.py).
            await bridge.Hub.start_task(hub, c, {"id": "t2", "text": "open Gmail please"})
            self.assertEqual(hub.ff.send.await_count, 1)
            self.assertEqual([m.args[0]["type"] for m in c.send.await_args_list], ["task.update"])  # the first one's

        asyncio.run(run())

    def test_self_control_commands_in_bridge(self):
        import bridge

        self.assertEqual(bridge.classify_self_control("hide yourself"), "hide_bar")
        self.assertEqual(bridge.classify_self_control("show the orb"), "show_bar")
        self.assertEqual(bridge.classify_self_control("stop listening"), "stop_live")
        self.assertEqual(bridge.classify_self_control("be quiet"), "mute_voice")
        self.assertEqual(bridge.classify_self_control("clear that"), "clear_ui")
        self.assertIsNone(bridge.classify_self_control("open Gmail"))
