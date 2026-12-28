"""cast-power with a pretend /proc, /sys and systemctl. No root needed."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('cast_power', Path(__file__).resolve().parent.parent / 'power/cast-power.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
BRAVE = '/opt/brave.com/brave/brave'
SAVING = {'epp': 'balance_power', 'profile': 'low-power', 'no_turbo': '1'}


class CastPower(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        t = Path(folder.name)
        self.clock, self.calls, self.daemon, self.failing = 1000.0, [], False, set()
        for name, value in {'PROC': t / 'proc', 'CPU': t / 'cpu', 'PROFILE': t / 'acpi/platform_profile',
                            'LID': t / 'lid', 'LIGHTS': t / 'light', 'SCREENS': t / 'drm',
                            'SNAPSHOT': t / 'run/before.json', 'RULE': t / 'rules/x', 'systemctl': self.systemctl,
                            'say': lambda m: None}.items():
            patch = mock.patch.object(p, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for patch in (mock.patch.object(p.time, 'monotonic', lambda: self.clock),
                      mock.patch.object(p.SleepLock, 'take', lambda s: self.calls.append('lock')),
                      mock.patch.object(p.SleepLock, 'release', lambda s: self.calls.append('unlock'))):
            patch.start()
            self.addCleanup(patch.stop)
        for folder in (p.PROC, p.CPU / 'cpu0/cpufreq', p.CPU / 'cpu1/cpufreq', p.CPU / 'intel_pstate',
                       p.PROFILE.parent, p.LID / 'LID0', p.LIGHTS / 'intel', p.SCREENS / 'card1-eDP-1'):
            folder.mkdir(parents=True)
        (p.PROFILE.parent / 'platform_profile_choices').write_text('low-power balanced performance\n')
        (p.SCREENS / 'card1-eDP-1/status').write_text('connected\n')
        self.light = p.LIGHTS / 'intel/bl_power'
        self.light.write_text('0\n')
        self.lid('open')
        self.settings(**SAVING)
        self.w = p.Watch()

    def settings(self, epp, profile, no_turbo):
        for n in (0, 1):
            (p.CPU / f'cpu{n}/cpufreq/scaling_governor').write_text('powersave\n')
            (p.CPU / f'cpu{n}/cpufreq/energy_performance_preference').write_text(epp + '\n')
        p.PROFILE.write_text(profile + '\n')
        (p.CPU / 'intel_pstate/no_turbo').write_text(no_turbo + '\n')

    def now(self):
        return {'epp': p.read(p.CPU / 'cpu1/cpufreq/energy_performance_preference'), 'profile': p.read(p.PROFILE),
                'no_turbo': p.read(p.CPU / 'intel_pstate/no_turbo')}

    def systemctl(self, verb, *_):
        self.calls.append(verb)
        if verb in self.failing:
            return subprocess.CompletedProcess(verb, 1, '', 'no')
        if verb in ('stop', 'start'):
            self.daemon = verb == 'start'
        return subprocess.CompletedProcess(verb, 0, 'active\n' if self.daemon else 'inactive\n', '')

    def process(self, pid, *args, between='\0'):
        (p.PROC / str(pid)).mkdir(exist_ok=True)
        (p.PROC / str(pid) / 'cmdline').write_text(between.join(args))

    def cast(self, pid=20):
        self.process(pid, BRAVE, '--type=utility', p.CASTING)
        self.w.step()

    def end(self, pid=20, looks=None):
        (p.PROC / str(pid) / 'cmdline').unlink()
        (p.PROC / str(pid)).rmdir()
        for _ in range(looks or p.END_AFTER):
            self.w.step()

    def lid(self, state):
        (p.LID / 'LID0/state').write_text(f'state:      {state}\n')

    FAST = {'epp': 'balance_performance', 'profile': 'balanced', 'no_turbo': '0'}

    def test_a_cast_from_start_to_end(self):
        self.process(10, BRAVE)
        self.w.step()
        self.assertEqual(self.calls, [])        # nothing is even asked while nothing is cast
        self.cast()
        self.assertEqual(self.now(), self.FAST)
        self.end(looks=p.END_AFTER - 1)
        self.assertEqual(self.now(), self.FAST)     # a short interruption is not the end
        self.w.step()
        self.assertEqual(self.now(), SAVING)
        self.assertFalse(p.SNAPSHOT.exists())
        self.assertEqual((self.calls[-1], self.calls.count('unlock')), ('unlock', 1))

    def test_only_raises(self):
        self.settings('performance', 'performance', '0')
        self.assertEqual(p.wanted(), [])
        self.cast()
        self.assertEqual(self.now(), {'epp': 'performance', 'profile': 'performance', 'no_turbo': '0'})

    def test_a_newer_change_wins(self):
        self.cast()
        p.PROFILE.write_text('performance\n')       # the user, during the film
        self.end()
        self.assertEqual(self.now(), {**SAVING, 'profile': 'performance'})

    def test_other_processors(self):
        (p.CPU / 'intel_pstate/no_turbo').unlink()
        p.PROFILE.unlink()
        for n in (0, 1):
            folder = p.CPU / f'cpu{n}/cpufreq'
            (folder / 'energy_performance_preference').unlink()
            (folder / 'scaling_available_governors').write_text('powersave schedutil performance\n')
        (p.CPU / 'cpufreq').mkdir()
        (p.CPU / 'cpufreq/boost').write_text('0\n')
        self.cast()
        self.assertEqual((p.read(p.CPU / 'cpu1/cpufreq/scaling_governor'), p.read(p.CPU / 'cpufreq/boost')), ('schedutil', '1'))
        self.end()
        self.assertEqual((p.read(p.CPU / 'cpu1/cpufreq/scaling_governor'), p.read(p.CPU / 'cpufreq/boost')), ('powersave', '0'))

    def test_auto_cpufreq_is_paused_and_started_again(self):
        self.daemon = True
        self.cast()
        self.assertFalse(self.daemon)
        self.failing = {'start'}
        self.end()
        self.assertTrue(p.SNAPSHOT.exists())        # not finished until it really runs again
        self.failing = set()
        self.w.step()
        self.assertTrue(self.daemon and not p.SNAPSHOT.exists())

    def test_auto_cpufreq_started_by_somebody_during_the_cast(self):
        self.daemon = True
        self.cast()
        self.daemon = True
        self.settings(**SAVING)
        for _ in range(p.LOOK_EVERY):
            self.w.step()
        self.assertEqual((self.now(), self.calls.count('stop')), (SAVING, 1))
        self.end()
        self.assertEqual((self.now(), self.calls.count('start')), (SAVING, 0))

    def test_auto_cpufreq_that_was_off_stays_off(self):
        self.cast()
        self.end()
        self.assertNotIn('start', self.calls)

    def test_after_a_crash(self):
        self.daemon = True
        self.cast()
        self.light.write_text('4')
        p.restore()
        self.assertEqual((self.now(), self.daemon, p.read(self.light)), (SAVING, True, '0'))
        self.calls.clear()
        p.restore()
        self.assertEqual(self.calls, [])

    def test_recognises_the_process(self):
        self.process(20, '/usr/bin/grep', p.CASTING)
        self.process(21, BRAVE, '--type=renderer')
        self.process(22, BRAVE)
        self.w.step()
        self.assertIsNone(self.w.before)
        self.process(22, BRAVE, p.CASTING, between=' ')     # got its real name late, separated by spaces
        self.w.step()
        self.assertIsNotNone(self.w.before)

    def test_lid(self):
        self.lid('closed')
        self.w.step()
        self.assertEqual(p.read(self.light), '0')       # without a cast the lid is not our business
        self.lid('open')
        self.cast()
        self.lid('closed')
        self.w.step()
        self.assertEqual(p.read(self.light), '4')
        self.lid('open')
        self.w.step()
        self.assertEqual(p.read(self.light), '0')
        self.end()
        self.clock += 999
        self.w.step()
        self.assertNotIn('suspend', self.calls)

    def closed_until_the_end(self):
        self.cast()
        self.lid('closed')
        self.w.step()
        self.end()
        self.w.step()
        self.assertNotIn('suspend', self.calls)

    def test_sleeps_if_the_lid_stays_closed(self):
        self.closed_until_the_end()
        self.clock += p.SLEEP_AFTER
        self.w.step()
        self.w.step()
        self.assertEqual(self.calls.count('suspend'), 1)

    def test_does_not_sleep_if_the_lid_opens(self):
        self.closed_until_the_end()
        self.lid('open')
        self.w.step()
        self.clock += 999
        self.w.step()
        self.assertNotIn('suspend', self.calls)

    def test_does_not_sleep_with_an_external_screen(self):
        (p.SCREENS / 'card1-DP-1').mkdir()
        (p.SCREENS / 'card1-DP-1/status').write_text('connected\n')
        self.closed_until_the_end()
        self.clock += 999
        self.w.step()
        self.assertNotIn('suspend', self.calls)


if __name__ == '__main__':
    unittest.main()
