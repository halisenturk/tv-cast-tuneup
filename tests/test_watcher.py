"""The script that runs on the TV, with pretend Android commands. Runs for about half a minute."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / 'watcher/tv-watcher.sh'
FAKES = {
    # $D/running holds the names of the apps that are alive
    'pidof': 'grep -qx "$1" "$D/running" && echo 4242; true',
    'cmd': 'echo "$2 $3" >> "$D/commands"; grep -qx "$3" "$D/stubborn" && [ "$2" = kill ] && exit 0\n'
           'grep -vx "$3" "$D/running" > "$D/r"; mv "$D/r" "$D/running"',
    'dumpsys': 'case "$1" in activity) echo "    mResumedActivity: ActivityRecord{7 u0 org.example.home/.Main t1}";;\n'
               'media.resource_manager) printf "    Pid: 4242\\n        video-codec\\n    Pid: 7\\n";; esac',
    'logcat': 'tail -n +1 -f "$D/events" --pid=$PPID',
}


class Watcher(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Path(folder.name)
        (self.d / 'bin').mkdir()
        for name, body in FAKES.items():
            (self.d / 'bin' / name).write_text(f'#!/bin/bash\n{body}\n')
            (self.d / 'bin' / name).chmod(0o755)
        for name in ('events', 'commands', 'stubborn', 'running'):
            (self.d / name).write_text('')
        (self.d / 'tv-cast-tuneup.conf').write_text(
            'NOW="org.example.now"\nLATER="org.example.later"\nAPPS="org.example.now org.example.later org.example.tv"\n'
            'HOME_APP="org.example.home"\nLATER_S=5\n')
        (self.d / 'running').write_text('org.example.now\norg.example.later\norg.example.tv\n')
        self.process = subprocess.Popen(
            ['bash', str(SCRIPT)], env={**os.environ, 'D': str(self.d), 'PATH': f'{self.d}/bin:' + os.environ['PATH']},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(self.stop)
        time.sleep(1)
        (self.d / 'commands').write_text('')        # the first sweep
        (self.d / 'running').write_text('org.example.now\norg.example.later\norg.example.tv\n')

    def stop(self):
        os.killpg(self.process.pid, 15)
        self.process.wait()

    def event(self, line):
        with open(self.d / 'events', 'a') as file:
            file.write(line + '\n')

    def show(self, app):
        self.event(f'I/wm_set_resumed_activity(  520): [0,{app}/.Main,reason]')

    def commands(self):
        return (self.d / 'commands').read_text().split('\n')[:-1]

    def test_closes_now_and_later(self):
        self.show('org.example.now')
        self.show('org.example.later')
        self.show('org.example.home')
        time.sleep(4.5)
        self.assertEqual(self.commands(), ['kill org.example.now'])
        time.sleep(3)
        self.assertEqual(self.commands(), ['kill org.example.now', 'kill org.example.later'])

    def test_leaves_alone_what_is_in_use(self):
        self.show('org.example.now')
        self.show('com.example.voicesearch')        # a window on top; the app below is still in use
        time.sleep(4.5)
        self.assertEqual(self.commands(), [])
        self.show('org.example.home')
        self.show('org.example.now')                # came back in time
        time.sleep(4.5)
        self.assertEqual(self.commands(), [])

    def test_force_only_for_the_video_decoder(self):
        (self.d / 'stubborn').write_text('org.example.now\norg.example.later\n')
        self.show('org.example.now')
        self.show('org.example.later')
        self.show('org.example.home')
        time.sleep(8.5)
        self.assertEqual(self.commands(), ['kill org.example.now', 'force-stop org.example.now', 'kill org.example.later'])

    def test_screen_off(self):
        self.show('org.example.now')
        time.sleep(.5)
        self.event('I/screen_toggled(  520): 0')
        time.sleep(.7)
        self.assertEqual(self.commands(), ['kill org.example.now', 'kill org.example.later'])


if __name__ == '__main__':
    unittest.main()
