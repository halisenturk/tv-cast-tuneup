#!/usr/bin/python3 -I
"""cast-power: full speed while a browser casts, your battery settings the rest of the time.

Sending a browser tab to a TV means compressing Full HD video live. A laptop that saves power on battery may be
too slow for that, and the browser answers by making the picture smaller. This service waits for a cast, raises
the settings below, and puts back exactly what was there when the cast ends.

It only ever raises: a setting that is already faster is left alone. If something else changes a value during the
cast (you, or the power manager when the plug is pulled), that newer value wins and is not overwritten.

Lid: during a cast the computer does not sleep. When the lid closes only the backlight goes off, the picture on
the TV continues. If the lid is still closed 60 seconds after the end of the cast, the computer sleeps.

  cast-power watch     what the service runs (root)
  cast-power restore   put everything back after a crash (root, run by the service)
  cast-power status    show the current state
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

PROC = Path('/proc')
CPU = Path('/sys/devices/system/cpu')
PROFILE = Path('/sys/firmware/acpi/platform_profile')
LID = Path('/proc/acpi/button/lid')
LIGHTS = Path('/sys/class/backlight')
SCREENS = Path('/sys/class/drm')
SNAPSHOT = Path('/run/cast-power/before.json')
RULE = Path('/etc/polkit-1/rules.d/49-cast-power.rules')    # exists only during a cast
DAEMON = 'auto-cpufreq.service'   # rewrites the settings every few seconds, so it is paused during a cast

LOOK_EVERY = 5      # seconds between two looks when nothing is cast; during a cast 1
END_AFTER = 10      # looks without a cast before it counts as finished
SLEEP_AFTER = 60    # seconds between the end of the cast and sleep, if the lid is closed

# Slow to fast. A value that is not listed is left alone.
EPP = ['power', 'balance_power', 'default', 'balance_performance', 'performance']
PROFILES = ['low-power', 'cool', 'quiet', 'balanced', 'balanced-performance', 'performance']
GOVERNORS = ['powersave', 'conservative', 'ondemand', 'schedutil', 'performance']

BROWSER = re.compile(r'^(brave|chrome|chromium|msedge|vivaldi)')
CASTING = '--utility-sub-type=mirroring.mojom.MirroringService'


def say(message):
    print(message, flush=True)


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def write(path, value):
    try:
        path.write_text(value)
        return True
    except OSError as error:
        say(f'Could not write {path}: {error.strerror}')
        return False


def systemctl(*args):
    try:
        return subprocess.run(['systemctl', *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 1, '', str(error))


def daemon_active():
    return systemctl('is-active', DAEMON).stdout.strip() == 'active'


def is_cast(pid):
    try:
        raw = (PROC / pid / 'cmdline').read_bytes().decode(errors='replace')
    except OSError:
        return False
    # The arguments of Chromium processes can be separated by NUL or by spaces.
    args = raw.replace('\0', ' ').split()
    return bool(args) and bool(BROWSER.match(os.path.basename(args[0]))) and CASTING in args


def lid_closed():
    return any('closed' in read(p) for p in LID.glob('*/state'))


def external_screen():
    return any(read(p) == 'connected' for p in SCREENS.glob('card*-*/status')
               if not re.search(r'-(eDP|LVDS|DSI)-', str(p)))


def backlight(on):
    for path in LIGHTS.glob('*/bl_power'):
        if read(path) != ('0' if on else '4'):
            write(path, '0' if on else '4')


def wanted():
    """[(file, value)] for the settings that are slower than a cast needs."""
    todo = []

    def raise_to(path, target, order):
        now = read(path)
        if now in order and order.index(now) < order.index(target):
            todo.append((path, target))

    # The firmware profile first: changing it can reset the limits behind the others.
    if 'balanced' in read(PROFILE.with_name('platform_profile_choices')).split():
        raise_to(PROFILE, 'balanced', PROFILES)
    policies = sorted(CPU.glob('cpu[0-9]*/cpufreq'))
    for policy in policies:
        if (policy / 'energy_performance_preference').exists():
            # intel_pstate and amd_pstate: "powersave" is the normal governor there, this is the real knob.
            raise_to(policy / 'energy_performance_preference', 'balance_performance', EPP)
        elif 'schedutil' in read(policy / 'scaling_available_governors').split():
            raise_to(policy / 'scaling_governor', 'schedutil', GOVERNORS)
    raise_to(CPU / 'intel_pstate/no_turbo', '0', ['1', '0'])
    raise_to(CPU / 'cpufreq/boost', '1', ['0', '1'])
    return todo


class SleepLock:
    """Belongs to this process: if the service dies, the lock is gone too."""

    def __init__(self):
        self.process = None

    def take(self):
        self.process = subprocess.Popen(
            ['systemd-inhibit', '--what=sleep:handle-lid-switch', '--mode=block', '--who=cast-power',
             '--why=Casting to a TV', 'sleep', 'infinity'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        # Without this, KDE asks for a password to get past the lock when the lid closes.
        if RULE.parent.is_dir():
            write(RULE, 'polkit.addRule(function(action, subject) {\n'
                        '  if (action.id == "org.freedesktop.login1.suspend-ignore-inhibit")\n'
                        '    return polkit.Result.NO;\n});\n')
            RULE.chmod(0o644)

    def release(self):
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        RULE.unlink(missing_ok=True)
        self.process = None


def speed_up(before):
    """Raise what is too slow and add the old values to `before`."""
    for path, value in wanted():
        old = read(path)
        if write(path, value) and str(path) not in before['values']:
            before['values'][str(path)] = [old, value]
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(before))


def put_back():
    """Returns False if it has to be tried again."""
    try:
        before = json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return True
    for path, (old, ours) in before['values'].items():
        if read(Path(path)) == ours:    # otherwise somebody else changed it in the meantime
            write(Path(path), old)
    if before['daemon']:
        result = systemctl('start', DAEMON)
        if result.returncode:
            say(f'{DAEMON} did not start, trying again: {result.stderr.strip()}')
            return False
    SNAPSHOT.unlink(missing_ok=True)
    return True


class Watch:
    def __init__(self):
        self.seen = {}          # pid -> how many times it was looked at
        self.pid = None
        self.before = None      # what to put back; None when nothing is cast
        self.quiet = 0
        self.tick = 0
        self.lock = SleepLock()
        self.lid = False        # the lid was closed during the cast and we switched the light off
        self.sleep_at = None

    def casting(self):
        if self.pid and is_cast(self.pid):
            return True
        self.pid = None
        old, self.seen = self.seen, {}
        for pid in filter(str.isdigit, os.listdir(PROC)):
            # A new process is looked at twice: the first time it may not have its final name yet.
            looks = old.get(pid, 0)
            if looks < 2:
                looks += 1
                if is_cast(pid):
                    self.pid = pid
            self.seen[pid] = looks
        self.seen.pop(self.pid, None)
        return self.pid is not None

    def begin(self):
        self.before = {'daemon': daemon_active(), 'values': {}}
        self.quiet, self.tick, self.sleep_at = 0, 0, None
        if self.before['daemon']:
            systemctl('stop', DAEMON)
        speed_up(self.before)
        self.lock.take()
        say(f'Cast started: {len(self.before["values"])} settings raised.')

    def look_at_lid(self):
        closed = lid_closed()
        if closed != self.lid:
            self.lid = closed
            backlight(not closed)
            say('Lid closed: the cast goes on, backlight off.' if closed else 'Lid opened: backlight on.')

    def finish(self):
        if not put_back():
            return
        self.before = None
        self.lock.release()
        backlight(True)
        if self.lid and not external_screen():
            self.sleep_at = time.monotonic() + SLEEP_AFTER
        self.lid = False
        say('Cast finished: everything is back as it was.')

    def step(self):
        casting = self.casting()
        if self.sleep_at is not None:
            if casting or not lid_closed():
                self.sleep_at = None
            elif time.monotonic() >= self.sleep_at:
                self.sleep_at = None
                say('The cast is over and the lid is closed: going to sleep.')
                systemctl('suspend')
        if self.before is None:
            if casting:
                self.begin()
            return
        self.tick += 1
        self.quiet = 0 if casting else self.quiet + 1
        self.look_at_lid()
        if self.quiet >= END_AFTER:
            self.finish()
        elif casting and self.before['daemon'] and self.tick % LOOK_EVERY == 0 and daemon_active():
            # Somebody started it again on purpose. It now owns the settings.
            self.before = {'daemon': False, 'values': {}}
            SNAPSHOT.write_text(json.dumps(self.before))
            say(f'{DAEMON} was started during the cast; leaving the settings to it.')


def stop(*_):
    raise SystemExit(0)


def watch():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    restore()       # left over from a crash
    watcher = Watch()
    try:
        while True:
            watcher.step()
            time.sleep(1 if watcher.before else LOOK_EVERY)
    finally:
        if watcher.before:
            watcher.finish()


def restore():
    if SNAPSHOT.exists():
        put_back()
        backlight(True)
    RULE.unlink(missing_ok=True)


def status():
    print('Cast         :', 'yes' if Watch().casting() else 'no')
    print('Raised       :', 'yes' if SNAPSHOT.exists() else 'no')
    print('Lid          :', 'closed' if lid_closed() else 'open')
    print('Too slow for a cast right now:', ', '.join(sorted({p.name for p, _ in wanted()})) or 'nothing')


if __name__ == '__main__':
    command = {'watch': watch, 'restore': restore, 'status': status}.get(sys.argv[1] if len(sys.argv) == 2 else '')
    if not command:
        sys.exit(__doc__)
    command()
