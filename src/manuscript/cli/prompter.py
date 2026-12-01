"""Interactive questions on the terminal. Without a terminal nothing is asked and the answer is None."""

from __future__ import annotations

import sys
from typing import Callable


class Prompter:
    def __init__(self, ask: Callable[[str], str] = input, out: Callable[[str], object] = print,
                 interactive: bool | None = None):
        """interactive: None = decide from stdin (a terminal or not); tests inject True with a fake `ask`."""
        self.ask = ask
        self.out = out
        self._interactive = interactive

    @property
    def interactive(self) -> bool:
        return sys.stdin.isatty() if self._interactive is None else self._interactive

    def choose(self, title: str, options: list[tuple[str, str]], default: str | None) -> str | None:
        """Numbered menu; returns the chosen key (None: not a terminal or the input is closed)."""
        if not self.interactive:
            return None
        self.out(f"\n{title}")
        for i, (key, label) in enumerate(options, 1):
            self.out(f"  {i}) {label}" + ("  [default]" if key == default else ""))
        while True:
            ans = self._read("Your choice (number" + (", Enter = default" if default else "") + "): ")
            if ans is None:
                return None
            if not ans and default:
                return default
            if ans.isdigit() and 1 <= int(ans) <= len(options):
                return options[int(ans) - 1][0]
            self.out("Invalid choice.")

    def text(self, prompt: str, default: str | None) -> str | None:
        """Free-text question; None without a terminal or when both the answer and the default are empty."""
        if not self.interactive:
            return None
        ans = self._read(prompt + (f" [{default}]" if default else "") + ": ")
        if ans is None:
            return None
        return ans or default or None

    def _read(self, prompt: str) -> str | None:
        try:
            return self.ask(prompt).strip()
        except EOFError:  # input closed (e.g. called from a script): nothing chosen
            self.out("\n(nothing chosen)")
            return None
