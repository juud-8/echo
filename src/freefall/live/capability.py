"""What one capability is: a family of the planner's lines, such as file.*, defined once.

A capability lives in the file that runs it (live/files.py) and is listed in
live/registry.py. The pattern that reads the planner's lines, the prompt, the
background list and the labels are built from it. The safety gate is not: it
stays where it is.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property


@dataclass(frozen=True)
class Command:
    verb: str  # "list" in file.list
    prompt: str  # its line in the planner's prompt
    label: str  # what the user reads while it runs; {what} is the name of what it works on
    args: int = 1  # quoted arguments it needs
    reads: bool = False  # changes nothing: never asks after outside text, and its answer comes on the next look
    answered: str = ""  # what the planner is told then


@dataclass(frozen=True)
class Capability:
    name: str  # "file"
    commands: tuple[Command, ...]
    note: str  # the prompt line under its commands: what holds for all of them
    rule: str  # its entry under "Rules:"
    wanted: re.Pattern  # the request's words that bring its text into the prompt
    run: Callable[[str], str]  # does one line; returns what happened
    said: str  # who the planner reads that from: "file tool"
    busy: str  # the label for a line that names none of its commands
    screen: bool = True  # needs the screen: not for a saved job in the background
    in_every_job: bool = False  # a saved job is taught it even when its words do not ask

    @cached_property
    def pattern(self) -> str:
        """A regex for its commands: file\\.(?:mkdir|write|...)."""
        return rf"{self.name}\.(?:{'|'.join(c.verb for c in self.commands)})"

    @cached_property
    def lines(self) -> tuple[str, ...]:
        """Its command lines in the prompt, with the note."""
        return (*(c.prompt for c in self.commands), self.note)

    def command(self, line: str) -> Command | None:
        """Which of its commands this line is."""
        m = re.match(rf"\s*{self.name}\.(\w+)\b", line, re.I)
        return next((c for c in self.commands if c.verb == m[1].lower()), None) if m else None

    def label(self, line: str) -> str:
        m = re.match(rf'^{self.name}\.(\w+)\s+"([^"]*)"', line.strip(), re.I)
        c = next((c for c in self.commands if m and c.verb == m[1].lower()), None)
        if c is None:
            return self.busy
        return c.label.format(what=m[2].replace("\\\\", "\\").rsplit("\\", 1)[-1][:40])
