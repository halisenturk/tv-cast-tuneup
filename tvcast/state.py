"""What the TV and the browser looked like before, so that `undo` can put it back."""
import json
import os
from pathlib import Path


def folder():
    base = os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state'
    return Path(base) / 'tv-cast-tuneup'


class State:
    """A small JSON file. The first value written for a setting is the original one and is never replaced."""

    def __init__(self, path=None):
        self.path = Path(path) if path else folder() / 'state.json'
        try:
            self.data = json.loads(self.path.read_text())
        except FileNotFoundError:
            self.data = {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix('.part')
        part.write_text(json.dumps(self.data, indent=1, ensure_ascii=False))
        part.replace(self.path)

    def section(self, *names):
        here = self.data
        for name in names:
            here = here.setdefault(name, {})
        return here

    def remember(self, section, key, value):
        self.section(*section).setdefault(key, value)
        self.save()

    def forget(self, section, key):
        self.section(*section).pop(key, None)
        self.save()
