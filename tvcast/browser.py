"""Drive a throw-away browser window through the DevTools pipe (no extra Python package needed)."""
import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# name -> (executables, profile folder)
BROWSERS = {
    'brave': (['/opt/brave.com/brave/brave', 'brave-browser', 'brave'], 'BraveSoftware/Brave-Browser'),
    'chrome': (['/opt/google/chrome/chrome', 'google-chrome-stable', 'google-chrome'], 'google-chrome'),
    'chromium': (['chromium', 'chromium-browser'], 'chromium'),
}
# The DevTools pipe is file descriptor 3 (in) and 4 (out) of the browser.
TRAMPOLINE = ('import os,sys\nos.dup2(int(sys.argv[1]),3)\nos.dup2(int(sys.argv[2]),4)\n'
              'os.execvp(sys.argv[3],sys.argv[3:])')


class BrowserError(Exception):
    pass


def installed():
    """{name: (executable, profile folder)} for every browser found on this computer."""
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    found = {}
    for name, (commands, folder) in BROWSERS.items():
        path = next((p for p in map(shutil.which, commands) if p), None)
        if path:
            found[name] = (path, config / folder)
    return found


def high_fd(fd):
    """Move a file descriptor above 9, away from the numbers the browser expects."""
    new = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
    os.close(fd)
    return new


class Browser:
    """A browser with its own temporary profile. Your real profile is never opened."""

    def __init__(self, executable, url, prefs=None, log=None, extra=()):
        self.home = Path(tempfile.mkdtemp(prefix='tv-cast-tuneup-'))
        (self.home / 'Default').mkdir()
        (self.home / 'Default/Preferences').write_text(json.dumps(prefs or {}))
        self.log = Path(log) if log else self.home / 'browser.log'
        self.next_id, self.buffer, self.events = 0, b'', []
        child_in, self.to = map(high_fd, os.pipe())
        self.frm, child_out = map(high_fd, os.pipe())
        args = [executable, f'--user-data-dir={self.home}', '--remote-debugging-pipe', '--no-first-run',
                '--no-default-browser-check', '--password-store=basic', '--window-size=1920,1080',
                '--autoplay-policy=no-user-gesture-required', '--enable-logging=stderr',
                '--vmodule=*openscreen*=2,*mirroring*=2,*/media/cast/*=1', *extra, url]
        with open(self.log, 'wb') as err:
            self.process = subprocess.Popen(
                [sys.executable, '-c', TRAMPOLINE, str(child_in), str(child_out), *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                pass_fds=(child_in, child_out), start_new_session=True)
        os.close(child_in)
        os.close(child_out)
        self.session = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _read(self, timeout):
        """One message from the browser, or None when nothing came in time."""
        end = time.monotonic() + timeout
        while b'\0' not in self.buffer:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.frm], [], [], left)[0]:
                return None
            data = os.read(self.frm, 1 << 16)
            if not data:
                raise BrowserError('the test browser closed by itself')
            self.buffer += data
        message, self.buffer = self.buffer.split(b'\0', 1)
        return json.loads(message)

    def call(self, method, timeout=30, **params):
        self.next_id += 1
        message = {'id': self.next_id, 'method': method, 'params': params}
        if self.session:
            message['sessionId'] = self.session
        try:
            os.write(self.to, json.dumps(message).encode() + b'\0')
        except BrokenPipeError:
            raise BrowserError('the test browser closed by itself') from None
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            answer = self._read(end - time.monotonic())
            if answer is None:
                break
            if answer.get('id') == self.next_id:
                if 'error' in answer:
                    raise BrowserError(f"{method}: {answer['error'].get('message')}")
                return answer.get('result', {})
            self.events.append(answer)
        raise BrowserError(f'{method}: no answer in {timeout} seconds')

    def attach(self, timeout=30):
        """Connect to the first page."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            pages = [t for t in self.call('Target.getTargets')['targetInfos'] if t['type'] == 'page']
            if pages:
                self.session = self.call('Target.attachToTarget', targetId=pages[0]['targetId'],
                                         flatten=True)['sessionId']
                return
            time.sleep(.3)
        raise BrowserError('the test page did not open')

    def wait_event(self, name, timeout):
        end = time.monotonic() + timeout
        while True:
            for i, event in enumerate(self.events):
                if event.get('method') == name:
                    return self.events.pop(i)['params']
            left = end - time.monotonic()
            message = self._read(left) if left > 0 else None
            if message is None:
                return None
            self.events.append(message)

    def evaluate(self, script):
        result = self.call('Runtime.evaluate', expression=script, userGesture=True, awaitPromise=True,
                           returnByValue=True)
        if 'exceptionDetails' in result:
            raise BrowserError(result['exceptionDetails'].get('exception', {}).get('description', 'script error'))
        return result['result'].get('value')

    def close(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sig)
                self.process.wait(8)
                break
            except ProcessLookupError:
                break
            except subprocess.TimeoutExpired:
                continue
        for fd in (self.to, self.frm):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.home, ignore_errors=True)
