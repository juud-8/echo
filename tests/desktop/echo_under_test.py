"""Start one Echo for the desktop tasks: python echo_under_test.py <echo folder> <work folder>

It is the real bridge, brain and Windows driver. Only what does not belong in a test is switched
off: downloads, the update check, the local model server and the tray icon. Its token and logs go
to the work folder, not next to the user's own.
"""

import asyncio
import sys
from pathlib import Path

repo, work = Path(sys.argv[1]), Path(sys.argv[2])
sys.path[:0] = [str(repo / "bridge"), str(repo / "src")]
(work / "logs").mkdir(parents=True, exist_ok=True)

import bridge  # noqa: E402
import first_run  # noqa: E402


class NoLocalModel:
    """Every method of LocalModel, doing nothing: the planner in the cloud is what is tested."""

    def __getattr__(self, name):
        return lambda *a, **k: None

    async def watch(self, *_):
        await asyncio.Event().wait()


async def no_updates(self):
    await asyncio.Event().wait()


bridge.HERE = work
bridge.TOKEN_FILE = work / "token.txt"
bridge.LocalModel = NoLocalModel
bridge.Hub.watch_updates = no_updates
first_run._models_needed = lambda *a, **k: []
asyncio.run(bridge.main())
