"""Keep the TV tuned: a systemd user timer looks at it every five minutes.

A TV forgets part of this when it restarts, and apps are updated. The state of the TV decides, not the clock:
if it is off, or somebody is watching, nothing happens and the next look comes in five minutes.
"""
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .state import folder
from .tv import LIMIT, Tv, TvError, TvGone

ROOT = Path(__file__).resolve().parent.parent
WATCHER = ROOT / 'watcher/tv-watcher.sh'
UNIT = 'tv-cast-tuneup'
ON_TV = '/data/local/tmp'
WEEK = 7 * 86400
PACKAGE = re.compile(r'[A-Za-z][\w]*(\.[\w]+)+')


def units():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'systemd/user'


def systemctl(*args):
    return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True)


def quote(path):
    return '"' + str(path).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def switch_on():
    units().mkdir(parents=True, exist_ok=True)
    (units() / f'{UNIT}.service').write_text(
        '[Unit]\nDescription=Keep the TV tuned\n\n[Service]\nType=oneshot\nTimeoutStartSec=30min\n'
        f'ExecStart={quote(sys.executable)} {quote(ROOT / "tuneup")} keep run\n')
    (units() / f'{UNIT}.timer').write_text(
        '[Unit]\nDescription=Look at the TV every five minutes\n\n[Timer]\nOnBootSec=2min\nOnUnitInactiveSec=5min\n\n'
        '[Install]\nWantedBy=timers.target\n')
    systemctl('daemon-reload')
    result = systemctl('enable', '--now', f'{UNIT}.timer')
    if result.returncode:
        raise TvError('the timer could not be started: ' + result.stderr.strip())


def switch_off():
    systemctl('disable', '--now', f'{UNIT}.timer')
    for kind in ('service', 'timer'):
        (units() / f'{UNIT}.{kind}').unlink(missing_ok=True)
    systemctl('daemon-reload')


def log(message):
    folder().mkdir(parents=True, exist_ok=True)
    with open(folder() / 'keep.log', 'a') as file:
        file.write(f'{datetime.now():%F %T} {message}\n')


def stop_watcher(tv):
    tv.sh(f'p=$(cat {ON_TV}/{UNIT}.pid 2>/dev/null); [ -n "$p" ] && grep -q tv-watcher /proc/$p/cmdline 2>/dev/null '
          f'&& kill -- -$p; rm -f {ON_TV}/{UNIT}.* {ON_TV}/tv-watcher.sh; true')


def watcher_config(tv, wishes):
    return (f'NOW="{" ".join(wishes.get("close_now", []))}"\nLATER="{" ".join(wishes.get("close_later", []))}"\n'
            f'APPS="{" ".join(sorted(tv.apps()))}"\nHOME_APP="{tv.home()}"\n')


def ensure_watcher(tv, wishes):
    """Start the watcher on the TV if it is not running or not the current version."""
    config = watcher_config(tv, wishes)
    version = re.search(r'VERSION=(\d+)', WATCHER.read_text()).group(1)
    now = tv.sh(f'cat {ON_TV}/{UNIT}.conf 2>/dev/null; p=$(cat {ON_TV}/{UNIT}.pid 2>/dev/null); '
                f'[ -n "$p" ] && grep -q tv-watcher /proc/$p/cmdline 2>/dev/null '
                f'&& grep -m1 -o "VERSION=[0-9]*" {ON_TV}/tv-watcher.sh')
    if now.strip() == f'{config}VERSION={version}':
        return False
    stop_watcher(tv)
    local = folder() / 'watcher.conf'
    local.write_text(config)
    for source, target in ((local, f'{UNIT}.conf'), (WATCHER, 'tv-watcher.sh')):
        tv.adb('-s', tv.address, 'push', str(source), f'{ON_TV}/{target}')
    tv.sh(f'setsid sh {ON_TV}/tv-watcher.sh </dev/null >/dev/null 2>&1 &\nsleep 2')
    if not tv.sh(f'grep tv-watcher /proc/$(cat {ON_TV}/{UNIT}.pid)/cmdline 2>/dev/null'):
        raise TvError('the watcher did not start on the TV')
    return True


def look(tv, saved, state, now=time.time):
    """One visit. Returns what was done."""
    done, wishes = [], saved.get('keep', {})
    if 'limit' in saved and tv.limit() != str(LIMIT):
        tv.set_limit(LIMIT)
        done.append(f'limit on cached processes set to {LIMIT} again')
    if (wishes.get('close_now') or wishes.get('close_later')) and ensure_watcher(tv, wishes):
        done.append('watcher started')
    for package in wishes.get('restrict', []):
        if tv.restriction(package) != 'ignore':
            tv.restrict(package)
            done.append(f'{package} may not work in the background')

    if tv.busy():
        return done
    idle = tv.idle_seconds()
    if idle is not None and idle < 180:
        return done
    days = wishes.get('restart_days')
    if days and idle and idle > 1800 and float(tv.sh('cat /proc/uptime').split()[0]) > days * 86400:
        tv.sh('cmd appops write-settings')
        tv.adb('-s', tv.address, 'reboot')
        return done + [f'restarted after more than {days} days']
    if 'webview' in saved:
        package = tv.webview()
        if package and not tv.compiled().get(package, 'speed').startswith('speed') and tv.compile(package, 'speed'):
            done.append(f'{package} compiled')
    # One app per visit: the way an app is used changes, so its compilation is renewed every week.
    for package, app in saved.get('apps', {}).items():
        if app.get('kept') and now() - app.get('when', 0) > WEEK and package in tv.apps():
            ok = tv.compile(package, 'speed-profile')
            app['when'] = now()
            state.save()
            done.append(f'{package} {"renewed" if ok else "could not be renewed"}')
            break
    return done


def run(state):
    for address, saved in state.section('tv').items():
        try:
            for line in look(Tv(address).connect(), saved, state):
                log(f'{address}: {line}')
        except TvGone:
            pass
        except TvError as error:
            log(f'{address}: {error}')
