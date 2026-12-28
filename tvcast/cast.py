"""Cast a test film to the TV and measure it, with and without the browser's "media remoting"."""
import json
import re
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path

from .browser import Browser, BrowserError

PAGE = Path(__file__).resolve().parent.parent / 'media/cast-test.html'
FPS = 24
# The browser lowers the picture size when encoding needs more than about 75% of the time it has.
LIMIT, TIGHT = 75, 55
STATS = re.compile(r'most_recent_mirroring_stats_: (\{.*\})\s*$')
ENCODERS = (('libx264', ['-preset', 'veryfast', '-pix_fmt', 'yuv420p']), ('libopenh264', ['-pix_fmt', 'yuv420p']),
            ('libvpx', ['-deadline', 'realtime', '-cpu-used', '8']))


def make_film(folder, seconds=90):
    """A Full HD film with movement and grain, so that it is about as heavy as a real one.

    Longer than 60 seconds: the browser never hands a shorter film over to the TV.
    """
    folder.mkdir(parents=True, exist_ok=True)
    for name, options in ENCODERS:
        film = folder / f'film-{name}.{"webm" if name == "libvpx" else "mp4"}'
        if film.exists():
            return film
        part = film.with_name('part-' + film.name)
        audio = ['-c:a', 'libopus'] if name == 'libvpx' else ['-c:a', 'aac']
        command = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=s=1920x1080:r={FPS}',
                   '-f', 'lavfi', '-i', 'sine=f=330:r=48000', '-t', str(seconds), '-vf', 'noise=alls=8:allf=t',
                   '-c:v', name, *options, '-b:v', '4M', '-maxrate', '5M', '-bufsize', '8M', *audio, '-af', 'volume=0.05', str(part)]
        try:
            if subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=300).returncode == 0:
                return part.rename(film)
        except (OSError, subprocess.TimeoutExpired):
            pass
        part.unlink(missing_ok=True)
    return None


def find_tvs(browser, timeout=20):
    """Names of the Cast receivers the browser sees. Waits a little for late ones."""
    browser.call('Cast.enable')
    names, end = [], time.monotonic() + timeout
    while time.monotonic() < end:
        event = browser.wait_event('Cast.sinksUpdated', 3)
        if event:
            names = [s['name'] for s in event['sinks']]
        elif names:
            break
    return names


def read_stats(text):
    """The browser's own measurements, twice per second, from its log."""
    found = []
    for line in text.splitlines():
        match = STATS.search(line)
        if match:
            try:
                found.append(json.loads(match.group(1)))
            except ValueError:
                pass
    return found


def summary(stats):
    """The first seconds are always uneven, so the middle value counts, not the average."""
    video = [s.get('video', {}) for s in stats]
    load = [v['ENCODER_UTILIZATION'] for v in video if v.get('ENCODER_UTILIZATION')]
    fps = [v['ENQUEUE_FPS'] for v in video if v.get('ENQUEUE_FPS')]
    late = load[len(load) // 4:]
    # During a handover the film goes to the TV as it is, so nothing is encoded.
    return {'load': round(statistics.median(late)) if late else None,
            'load_high': round(sorted(late)[int(len(late) * .9)]) if late else None,
            'fps': round(statistics.median(fps), 1) if fps else None,
            'encoded': len(load) / len(video) if video else 0}


def _run(executable, film, name, remoting, seconds=25, tv=None, log=None):
    """One cast of the test film. Returns what was measured.

    In a real window on purpose: a hidden (headless) browser needed half the time for the same film, because its
    software drawing keeps the processor awake and fast. It would have hidden the very problem we look for.
    """
    prefs = {'media_router': {'media_remoting': {'enabled': remoting}}}
    result = {'remoting': remoting, 'seconds': seconds, 'lost_after': None, 'issue': None, 'tv_dropped': None, 'tv_size': None}
    with Browser(executable, f'{PAGE.as_uri()}#{film.as_uri()}', prefs, log) as browser:
        browser.attach()
        names = find_tvs(browser)
        if name not in names:
            raise BrowserError(f'the browser does not see "{name}" (it sees: {", ".join(names) or "nothing"})')
        time.sleep(6)  # casting right after the TV was found can crash the browser
        browser.evaluate('v.play().then(()=>v.requestFullscreen()).then(()=>1)')
        mark = tv.log_mark() if tv else None
        browser.events.clear()
        browser.call('Cast.startTabMirroring', sinkName=name)
        start, started = time.monotonic(), False
        while time.monotonic() - start < seconds:
            message = browser._read(1)
            if message is None:
                continue
            if message.get('method') == 'Cast.issueUpdated' and message['params'].get('issueMessage'):
                result['issue'] = message['params']['issueMessage']
            if message.get('method') == 'Cast.sinksUpdated':
                casting = any(s['name'] == name and s.get('session') for s in message['params']['sinks'])
                if started and not casting:
                    result['lost_after'] = round(time.monotonic() - start)
                    break
                started = started or casting
        if tv:
            result['tv_size'] = tv.video_size()
            result['tv_dropped'] = tv.dropped_frames(mark)
        if result['lost_after'] is None:
            browser.call('Cast.stopCasting', sinkName=name)
            time.sleep(1.5)
        result.update(summary(read_stats(browser.log.read_text(errors='replace'))))
    return result


def run(*args, **options):
    """One cast; tried a second time if the test browser crashed."""
    try:
        return _run(*args, **options)
    except BrowserError as error:
        if 'by itself' not in str(error):
            raise
        time.sleep(3)
        return _run(*args, **options)


def failed(result):
    """Did this cast go wrong in a way the viewer notices? Returns the reason or None."""
    if result['lost_after'] is not None:
        return f'the cast stopped after {result["lost_after"]} seconds'
    if result['tv_dropped'] is not None and result['tv_dropped'] > .03 * FPS * result['seconds']:
        return f'the TV dropped {result["tv_dropped"]} pictures'
    if result['remoting'] and result['issue']:
        return f'the browser reported: {result["issue"]}'
    return None


def judge(handover, mirror):
    """Compare a cast with the handover on and one with it off: (keep the handover?, reason)."""
    bad, also_bad = failed(handover), failed(mirror)
    if not bad and handover['encoded'] > .5:
        return None, 'The browser did not hand the test film over to this TV, so there was nothing to compare.'
    if bad and not also_bad:
        return False, f'With the handover {bad}; without it the cast was fine.'
    if bad and also_bad:
        return None, f'Both ways went wrong ({bad} / {also_bad}). That points to the network or the TV.'
    if also_bad:
        return True, f'The handover works; without it {also_bad}.'
    dropped = [r['tv_dropped'] for r in (handover, mirror)]
    if None not in dropped and dropped[0] > 2 * dropped[1] + 5:
        return False, f'The TV dropped {dropped[0]} pictures with the handover and {dropped[1]} without it.'
    return True, 'The handover works with this TV, and it is the lighter way. Nothing to change.'


def headroom(result):
    """How much of its time the computer needs for compressing the picture."""
    load = result['load']
    if load is None:
        return 'unknown', 'The browser gave no measurements.'
    if load > LIMIT:
        return 'slow', f'Too slow: compressing takes {load}% of the time. Above {LIMIT}% the browser shrinks the picture.'
    if load > TIGHT:
        return 'tight', f'Tight: compressing takes {load}% of the time. A film with much movement can go over {LIMIT}%.'
    return 'good', f'Fast enough: compressing takes {load}% of the time (the limit is about {LIMIT}%).'
