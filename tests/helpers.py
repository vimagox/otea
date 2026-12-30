import shutil
import tempfile
from pathlib import Path

from otea import config, init as init_mod
from otea.models import Reply


class Watch:
    """A watch folder made from a template in a temporary directory."""

    def __init__(self, template="community"):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.dir = self.tmp / "town"
        init_mod.init(self.dir, template)

    def cfg(self):
        return config.load(self.dir)

    def close(self):
        shutil.rmtree(self.tmp)


class FakeBackend:
    """Answers every call with the next reply, or with a function of the call."""

    name = "fake"

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def ask(self, system, text, *, model, schema=None):
        self.calls.append({"system": system, "text": text, "model": model, "schema": schema})
        answer = self.answer(text) if callable(self.answer) else self.answer
        return Reply(answer, 0.01, {"input_tokens": 100, "output_tokens": 10})
