"""The one browser setting that matters: "media remoting", the handover of a full-screen film to the TV."""
import json
import os


class BrowserOpen(Exception):
    pass


def is_open(profiles):
    """Chromium keeps the link SingletonLock -> <computer>-<process id> while it runs."""
    try:
        pid = os.readlink(profiles / 'SingletonLock').rsplit('-', 1)[-1]
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def last_profile(profiles):
    try:
        name = json.loads((profiles / 'Local State').read_text())['profile']['last_used']
    except (OSError, ValueError, KeyError):
        name = ''
    return name if name and (profiles / name / 'Preferences').exists() else 'Default'


def remoting(profiles, profile):
    """True, False, or None if it was never set (the browser then uses True)."""
    try:
        data = json.loads((profiles / profile / 'Preferences').read_text())
    except (OSError, ValueError):
        return None
    return data.get('media_router', {}).get('media_remoting', {}).get('enabled')


def set_remoting(profiles, profile, value):
    """Change only this one value. None removes it again."""
    if is_open(profiles):
        raise BrowserOpen('the browser is open; it would overwrite the change when it closes')
    path = profiles / profile / 'Preferences'
    data = json.loads(path.read_text())
    if value is None:
        data.get('media_router', {}).get('media_remoting', {}).pop('enabled', None)
    else:
        data.setdefault('media_router', {}).setdefault('media_remoting', {})['enabled'] = value
    part = path.with_name('Preferences.tuneup')
    part.touch(mode=0o600)
    part.write_text(json.dumps(data, separators=(',', ':'), ensure_ascii=False))
    part.chmod(path.stat().st_mode & 0o777)
    part.replace(path)
