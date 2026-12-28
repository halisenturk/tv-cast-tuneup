"""The TV half and the command itself, with a pretend TV. No device needed: python3 -m unittest discover -s tests"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
loader = importlib.machinery.SourceFileLoader('tuneup_command', str(ROOT / 'tuneup'))
spec = importlib.util.spec_from_loader(loader.name, loader)
tuneup = importlib.util.module_from_spec(spec)
loader.exec_module(tuneup)
from tvcast import cast, keep, settings, state, tv  # noqa: E402

PLAYER, OTHER, RADIO = 'org.example.player', 'org.example.other', 'org.example.radio'


class PretendTv(tv.Tv):
    """Answers the same commands as a real TV and remembers what was changed."""

    def __init__(self, address='192.0.2.10'):
        super().__init__(address)
        self.max_cached, self.on, self.top, self.sound = None, True, 'org.example.home', False
        self.idle, self.uptime, self.rebooted = 3600, 86400, False
        self.status = {PLAYER: 'verify', OTHER: 'speed', RADIO: 'speed-profile', 'org.example.webview': 'verify'}
        self.speed = {(PLAYER, 'verify'): 3000, (PLAYER, 'speed-profile'): 2000,
                      (OTHER, 'speed'): 1000, (OTHER, 'speed-profile'): 1400}
        self.stubborn, self.appops, self.log = set(), {}, []

    def connect(self):
        if not self.on:
            raise tv.TvGone('no answer')
        return self

    def adb(self, *args, timeout=25):
        self.rebooted = self.rebooted or 'reboot' in args
        out = f'List of devices attached\n{self.address}\tdevice\n' if args == ('devices',) else ''
        return mock.Mock(stdout=out, returncode=0)

    def sh(self, command, timeout=25):
        if not self.on:
            raise tv.TvGone('off')
        self.log.append(command)
        words = command.split()
        if 'device_config get' in command:
            return self.max_cached or 'null'
        if 'device_config put' in command:
            self.max_cached = words[-1]
        elif 'device_config delete' in command:
            self.max_cached = None
        elif command == 'dumpsys activity settings':
            total = int(self.max_cached or 32)
            return (f'  CUR_MAX_CACHED_PROCESSES={total}\n  CUR_MAX_EMPTY_PROCESSES={total // 2}\n'
                    '  CUR_TRIM_EMPTY_PROCESSES=8\n  CUR_TRIM_CACHED_PROCESSES=5')
        elif command == 'getprop':
            return ('[ro.product.manufacturer]: [Example]\n[ro.product.model]: [TV 1]\n[ro.build.version.sdk]: [30]\n'
                    '[ro.build.version.release]: [11]\n[ro.hardware]: [rtd285o]')
        elif command == 'cat /proc/meminfo':
            return 'MemTotal:        2097152 kB\nMemAvailable:     716800 kB'
        elif 'mWifiInfo' in command:
            return 'mWifiInfo SSID: x, RSSI: -57, Link speed: 104Mbps, Frequency: 2412MHz'
        elif command == 'df /data':
            return '/dev/block/x 10575456 3874672 6553328 38% /data'
        elif 'mLastMemoryLevel' in command:
            return '  mAllowLowerMemLevel=false mLastMemoryLevel=0 mLastNumProcesses=28'
        elif 'resolve-activity' in command:
            return 'priority=0\norg.example.home/.Main'
        elif 'dumpsys activity activities' in command:
            return f'    mResumedActivity: ActivityRecord{{74b5158 u0 {self.top}/.Main t16429}}'
        elif 'AudioPlaybackConfiguration' in command:
            return 'type:android.media.AudioTrack state:started' if self.sound else ''
        elif command == 'dumpsys power':
            return f'  mLastUserActivityTime=6509 ({self.idle * 1000} ms ago)'
        elif command == 'pm list packages -f':
            return '\n'.join(f'package:/data/app/~~x==/{p}-y==/base.apk={p}' for p in self.status) + \
                '\npackage:/system/app/Settings/Settings.apk=com.android.tv.settings'
        elif command == 'pm list packages':
            return '\n'.join(f'package:{p}' for p in self.status)
        elif 'query-activities' in command:
            return '3 activities found:\n' + '\n'.join(f'    {p}/.Main' for p in (
                PLAYER, OTHER, RADIO, 'com.android.tv.settings'))
        elif command == 'dumpsys package dexopt':
            return '\n'.join(f'  [{p}]\n    path: /data/app/{p}/base.apk\n      arm: [status={s}] [reason=x]\n'
                             '      known secondary dex files:\n        x.dex\n          arm: [status=extract]'
                             for p, s in self.status.items())
        elif command == 'dumpsys webviewupdate':
            return '  Current WebView package (name, version): (org.example.webview, 142.0.1)'
        elif 'package compile' in command:
            self.status[words[-1]] = words[4]
            return 'Success'
        elif 'am start -W' in command:
            package = words[-1].split('/')[0]
            return f'Status: ok\nTotalTime: {self.speed.get((package, self.status[package]), 900)}'
        elif command.startswith('pidof'):
            return '4242' if words[1] in self.stubborn else ''
        elif 'appops set' in command:
            self.appops[words[3]] = words[5].rstrip(';')
        elif 'appops get' in command:
            mode = self.appops.get(words[3])
            return f'RUN_ANY_IN_BACKGROUND: {mode}' if mode else 'No operations.'
        elif command == 'cat /proc/uptime':
            return f'{self.uptime}.10 5.5'
        return ''


class WithTv(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.tv = PretendTv()
        real = tv.Tv
        for patch in (mock.patch.dict(os.environ, {'XDG_STATE_HOME': folder.name, 'XDG_CONFIG_HOME': folder.name}),
                      mock.patch.object(tuneup.tvs, 'Tv', lambda address='': self.tv),
                      mock.patch.object(keep, 'Tv', lambda address='': self.tv),
                      mock.patch.object(keep, 'systemctl', lambda *a: mock.Mock(returncode=0)),
                      mock.patch.object(tuneup.time, 'sleep', lambda s: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.assertIsNot(real, tuneup.tvs.Tv)

    def run_it(self, *arguments):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tuneup.main(list(arguments))
        return code, out.getvalue()

    def changes(self):
        return [c for c in self.tv.log if re.search(r'compile|device_config (put|delete)|appops set|am (start|kill)', c)]


class TheTrap(unittest.TestCase):
    def shown(self, total, empty):
        return (f'CUR_MAX_CACHED_PROCESSES={total}\nCUR_MAX_EMPTY_PROCESSES={empty}\n'
                'CUR_TRIM_EMPTY_PROCESSES=8\nCUR_TRIM_CACHED_PROCESSES=5')

    def test_limits(self):
        self.assertTrue(tv.limit_trap(self.shown(8, 4)))        # what I had set myself
        self.assertFalse(tv.limit_trap(self.shown(24, 12)))     # what this tool sets
        self.assertFalse(tv.limit_trap(self.shown(32, 16)))     # what Android sets
        self.assertIsNone(tv.limit_trap('nothing here'))


class Tuning(WithTv):
    def test_check_changes_nothing(self):
        self.tv.max_cached = '8'
        code, text = self.run_it('tv', '--dry-run')
        self.assertEqual((code, self.changes()), (0, []))
        self.assertIn('raise the limit', text)
        self.assertFalse((self.folder / 'tv-cast-tuneup/state.json').exists())

    def test_without_a_terminal_the_answer_is_no(self):
        with mock.patch.object(tuneup.sys, 'stdin', io.StringIO()):
            self.run_it('tv')
        self.assertEqual(self.changes(), [])

    def test_keeps_what_helps_puts_back_what_does_not_and_undoes_all(self):
        self.tv.max_cached = '8'
        before = dict(self.tv.status)
        code, text = self.run_it('tv', '--yes')
        self.assertEqual(code, 0, text)
        self.assertIn(f'{PLAYER}: kept 3000 → 2000 ms', text)
        self.assertIn(f'{OTHER}: put back 1000 → 1400 ms', text)
        self.assertEqual(self.tv.max_cached, '24')
        self.assertEqual(self.tv.status, {**before, PLAYER: 'speed-profile', 'org.example.webview': 'speed'})
        code, text = self.run_it('tv', '--dry-run')     # the second time there is nothing left to do
        self.assertIn('Nothing to change', text)
        self.assertEqual(self.run_it('undo', '--yes')[0], 0)
        self.assertEqual((self.tv.max_cached, self.tv.status), ('8', before))
        self.assertIn('nothing to undo', self.run_it('undo', '--yes')[1])

    def test_never_touches_a_tv_in_use(self):
        for busy in ({'top': PLAYER}, {'sound': True}):
            self.tv.top, self.tv.sound, self.tv.log = 'org.example.home', False, []
            vars(self.tv).update(busy)
            code, _ = self.run_it('tv', '--yes')
            self.assertEqual((code, self.changes()), (1, []))

    def test_app_that_keeps_running_is_left_alone(self):
        self.tv.stubborn = {PLAYER}
        _, text = self.run_it('tv', '--yes')
        self.assertIn(f'{PLAYER}: skipped', text)
        self.assertEqual(self.tv.status[PLAYER], 'verify')

    def test_somebody_used_the_remote(self):
        self.tv.idle = 0
        result = self.tv.tune_app(PLAYER, '.Main', 'verify')
        self.assertEqual((result['result'], self.tv.status[PLAYER]), ('put back', 'verify'))

    def test_never_forces_an_app_to_stop(self):
        self.run_it('tv', '--yes')
        self.assertFalse([c for c in self.tv.log if 'force-stop' in c])

    def test_undo_after_the_address_changed(self):
        self.tv.max_cached = '8'
        self.run_it('tv', '--yes')
        asked = []

        def tv_at(address=''):
            asked.append(address)
            return self.tv
        with mock.patch.object(tuneup.tvs, 'Tv', tv_at):
            self.assertEqual(self.run_it('undo', '--yes', '--tv', '192.0.2.99')[0], 0)
        self.assertEqual((asked, self.tv.max_cached), (['192.0.2.99'], '8'))

    def test_tv_off(self):
        self.tv.on = False
        code, text = self.run_it('tv', '--yes')
        self.assertEqual(code, 1)
        self.assertNotIn('Nothing to change', text)


class Adb(unittest.TestCase):
    def test_silence_is_not_an_empty_answer(self):
        real = tv.Tv('192.0.2.10')
        with mock.patch.object(tv.Tv, 'adb', lambda *a, **k: mock.Mock(stdout='')):
            self.assertRaises(tv.TvGone, real.sh, 'pidof x')
        with mock.patch.object(tv.Tv, 'adb', lambda *a, **k: mock.Mock(stdout='::done\r\n')):
            self.assertEqual(real.sh('pidof x'), '')

    def test_refuses_a_phone(self):
        for kind, fine in (('tv,nosdcard', True), ('nosdcard', False), ('', False)):
            with mock.patch.object(tv.Tv, 'adb', lambda *a, kind=kind, **k: mock.Mock(stdout=f'{kind}\n::done\n')):
                if fine:
                    tv.Tv('192.0.2.10').connect()
                else:
                    self.assertRaisesRegex(tv.TvError, 'not a TV', tv.Tv('192.0.2.10').connect)

    def test_address(self):
        self.assertEqual(tv.Tv('192.0.2.10').address, '192.0.2.10:5555')
        self.assertEqual(tv.Tv('192.0.2.10:4444').address, '192.0.2.10:4444')
        self.assertEqual(tv.Tv('ABC123').address, 'ABC123')


class Keeping(WithTv):
    def setUp(self):
        super().setUp()
        self.state = state.State()

    def visit(self, **saved):
        self.state.section('tv')['x'] = saved
        with mock.patch.object(keep, 'ensure_watcher', lambda *a: False):
            return keep.look(self.tv, saved, self.state, now=lambda: 10 * keep.WEEK)

    def test_only_repairs_what_the_tool_changed(self):
        self.assertEqual(self.visit(), [])
        self.assertEqual(self.changes(), [])

    def test_after_a_restart(self):
        self.assertEqual(len(self.visit(limit=None, webview='verify')), 2)
        self.assertEqual((self.tv.max_cached, self.tv.status['org.example.webview']), ('24', 'speed'))

    def test_waits_while_somebody_watches(self):
        old = {PLAYER: {'kept': True, 'when': 0}}
        self.tv.sound = True
        self.assertEqual(self.visit(apps=old), [])
        self.tv.sound, self.tv.idle = False, 20
        self.assertEqual(self.visit(apps=old), [])
        self.tv.idle = 200
        self.assertEqual(self.visit(apps=old), [f'{PLAYER} renewed'])
        self.assertEqual(self.visit(apps=old), [])

    def test_restart_only_when_asked_and_idle(self):
        self.tv.uptime = 30 * 86400
        self.visit()
        self.tv.idle = 600
        self.visit(keep={'restart_days': 7})
        self.assertFalse(self.tv.rebooted)
        self.tv.idle = 3600
        self.visit(keep={'restart_days': 7})
        self.assertTrue(self.tv.rebooted)

    def test_restrict_and_undo(self):
        code, _ = self.run_it('keep', 'on', '--restrict', RADIO)
        self.assertEqual(code, 0)
        keep.run(state.State())
        self.assertEqual(self.tv.appops, {RADIO: 'ignore'})
        self.run_it('undo', '--yes')
        self.assertEqual(self.tv.appops, {RADIO: 'default'})

    def test_refuses_names_that_are_not_apps(self):
        for name in ('org.example.missing', 'x; reboot'):
            self.assertRaises(SystemExit, self.run_it, 'keep', 'on', '--close-now', name)

    def test_tv_off_is_silent(self):
        self.tv.on = False
        self.state.section('tv')['x'] = {'limit': None}
        keep.run(self.state)
        self.assertFalse((self.folder / 'tv-cast-tuneup/keep.log').exists())


class Casting(unittest.TestCase):
    def result(self, handover, **changes):
        return {'remoting': handover, 'seconds': 25, 'lost_after': None, 'issue': None, 'tv_dropped': 5, 'tv_size': None,
                'load': 50, 'fps': 24, 'encoded': 0 if handover else 1, **changes}

    def judge(self, handover, mirror):
        return cast.judge(self.result(True, **handover), self.result(False, **mirror))[0]

    def test_judge(self):
        self.assertIs(self.judge({}, {}), True)
        self.assertIs(self.judge({'lost_after': 15}, {}), False)
        self.assertIs(self.judge({'tv_dropped': 200}, {}), False)
        self.assertIs(self.judge({'issue': 'poor quality'}, {}), False)
        self.assertIs(self.judge({'tv_dropped': 29}, {'tv_dropped': 11}), False)
        self.assertIs(self.judge({'tv_dropped': None}, {'tv_dropped': None}), True)

    def test_does_not_judge_what_it_did_not_see(self):
        self.assertIsNone(self.judge({'encoded': 1}, {}))               # never handed over
        self.assertIsNone(self.judge({'lost_after': 3}, {'lost_after': 3}))     # both failed: not the handover

    def test_headroom(self):
        self.assertEqual([cast.headroom({'load': n})[0] for n in (None, 40, 60, 94)],
                         ['unknown', 'good', 'tight', 'slow'])

    def test_reads_the_browser_log(self):
        text = ('noise\n[1:2:VERBOSE2:mirroring_activity.cc:927] OnMirroringStats most_recent_mirroring_stats_: '
                '{"video":{"ENCODER_UTILIZATION":%s,"ENQUEUE_FPS":24.0}}\n')
        got = cast.summary(cast.read_stats(''.join(text % n for n in (113.7, 50, 51, 52)) + 'stats_: {broken}'))
        self.assertEqual((got['load'], got['fps'], got['encoded']), (51, 24.0, 1))
        self.assertEqual(cast.summary([])['load'], None)


class BrowserSetting(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.file = self.home / 'Default/Preferences'
        self.file.parent.mkdir()
        self.original = '{"a":{"é":[1,2.5,12345678901234567]},"media_router":{"other":true}}'
        self.file.write_text(self.original)
        self.file.chmod(0o600)

    def test_changes_one_value_and_back(self):
        self.assertIsNone(settings.remoting(self.home, 'Default'))
        settings.set_remoting(self.home, 'Default', False)
        self.assertIs(settings.remoting(self.home, 'Default'), False)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        settings.set_remoting(self.home, 'Default', None)
        data = json.loads(self.file.read_text())
        data['media_router'].pop('media_remoting')
        self.assertEqual(data, json.loads(self.original))

    def test_refuses_while_the_browser_is_open(self):
        (self.home / 'SingletonLock').symlink_to(f'computer-{os.getpid()}')
        self.assertRaises(settings.BrowserOpen, settings.set_remoting, self.home, 'Default', False)
        self.assertEqual(self.file.read_text(), self.original)
        (self.home / 'SingletonLock').unlink()
        (self.home / 'SingletonLock').symlink_to('computer-99999999')   # left over from a crash
        settings.set_remoting(self.home, 'Default', False)


if __name__ == '__main__':
    unittest.main()
