"""Everything that is asked of the TV, over adb."""
import re
import statistics
import subprocess
import time

PORT = 5555
LIMIT = 24      # cached processes; see limit_trap()
RUNS = 4        # cold starts that count, after one that does not
WORSE = 1.03    # keep a new compilation unless the app starts more than 3% slower


class TvError(Exception):
    pass


class TvGone(TvError):
    """The TV is off or left the network. Normal for a TV, so never a crash."""


def limit_trap(settings):
    """Is the limit on cached processes so low that Android always believes memory is short?

    Android calls memory "normal" only when it keeps more than CUR_TRIM_EMPTY empty processes or more than
    CUR_TRIM_CACHED cached ones. A limit below that can never be "normal": the app on screen is told again and
    again to give memory back, with hundreds of MB free. The developer option "Background process limit" does the same.
    """
    v = {k: int(n) for k, n in re.findall(r'(CUR_\w+)=(\d+)', settings)}
    try:
        empty, total = v['CUR_MAX_EMPTY_PROCESSES'], v['CUR_MAX_CACHED_PROCESSES']
        return empty <= v['CUR_TRIM_EMPTY_PROCESSES'] and total - empty <= v['CUR_TRIM_CACHED_PROCESSES']
    except KeyError:
        return None     # this Android version does not say


def compile_status(dexopt):
    """{package: status} from `dumpsys package dexopt`."""
    found, name = {}, None
    for line in dexopt.splitlines():
        header = re.match(r'\s*\[([\w.]+)\]\s*$', line)
        if header:
            name = header.group(1)
        status = re.search(r'\[status=([\w-]+)\]', line)
        if status and name and name not in found:
            found[name] = status.group(1)
    return found


class Tv:
    def __init__(self, address):
        self.address = f'{address}:{PORT}' if re.fullmatch(r'[\d.]+', address) else address

    # --- talking to it ---

    def adb(self, *args, timeout=25):
        try:
            return subprocess.run(['adb', *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  errors='replace', timeout=timeout)
        except FileNotFoundError:
            raise TvError('adb is not installed. Fedora: sudo dnf install android-tools · '
                          'Debian/Ubuntu: sudo apt install adb') from None
        except subprocess.TimeoutExpired:
            raise TvGone('the TV stopped answering') from None

    def sh(self, command, timeout=25):
        """Run a command on the TV. The mark at the end proves that the TV was there until the end:
        without it, "nothing found" and "TV switched off" would look the same."""
        done = self.adb('-s', self.address, 'shell', command + '\necho "::done"', timeout=timeout)
        output, mark, _ = done.stdout.replace('\r', '').rpartition('::done')
        if not mark:
            raise TvGone('the TV stopped answering')
        return output.strip('\n')

    def connect(self):
        if ':' in self.address:
            self.adb('connect', self.address, timeout=15)
        try:
            self.sh('true', timeout=10)
        except TvGone:
            if re.search(re.escape(self.address) + r'\s+unauthorized', self.adb('devices').stdout):
                raise TvError('the TV asks for permission: look at its screen and choose "Always allow"') from None
            raise TvGone(f'no answer from {self.address}. Is the TV on, and is debugging allowed on it?') from None
        if 'tv' not in self.sh('getprop ro.build.characteristics').split(','):
            raise TvError(f'{self.address} is not a TV (a phone, maybe). Give the address of the TV with --tv.')
        return self

    # --- looking ---

    def facts(self):
        prop = dict(re.findall(r'\[(ro\.[\w.]+)\]: \[(.*)\]', self.sh('getprop')))
        memory = dict(re.findall(r'(\w+):\s+(\d+) kB', self.sh('cat /proc/meminfo')))
        wifi = self.sh('dumpsys wifi | grep mWifiInfo')
        disk = re.search(r'(\d+)%', self.sh('df /data'))
        level = re.search(r'mLastMemoryLevel=(\d)', self.sh('dumpsys activity processes | grep mLastMemoryLevel'))
        return {
            'model': f"{prop.get('ro.product.manufacturer', '')} {prop.get('ro.product.model', '?')}".strip(),
            'android': prop.get('ro.build.version.release', '?'),
            'sdk': int(prop.get('ro.build.version.sdk') or 0),
            'realtek': any('rtd' in prop.get(k, '').lower() or 'realtek' in prop.get(k, '').lower()
                           for k in ('ro.hardware', 'ro.board.platform', 'ro.product.board')),
            'ram': int(memory.get('MemTotal', 0)) // 1024, 'free': int(memory.get('MemAvailable', 0)) // 1024,
            'disk': int(disk.group(1)) if disk else None,
            'level': int(level.group(1)) if level else None,
            'signal': self._number(r'RSSI: (-?\d+)', wifi), 'frequency': self._number(r'Frequency: (\d+)', wifi)}

    @staticmethod
    def _number(pattern, text):
        found = re.search(pattern, text)
        return int(found.group(1)) if found else None

    def home(self):
        return self.sh('cmd package resolve-activity --brief -a android.intent.action.MAIN '
                       '-c android.intent.category.HOME').split('\n')[-1].split('/')[0]

    def on_screen(self):
        found = re.search(r'esumedActivity\W.*? u\d+ ([\w.]+)/',
                          self.sh('dumpsys activity activities | grep -E "(mR|topR)esumedActivity"'))
        return found.group(1) if found else None

    def playing(self):
        return 'state:started' in self.sh('dumpsys audio | grep AudioPlaybackConfiguration | grep android.media')

    def idle_seconds(self):
        """Seconds since the remote was last used, or None if this Android version does not say."""
        found = self._number(r'mLastUserActivityTime=.*?\((\d+) ms ago', self.sh('dumpsys power'))
        return None if found is None else found / 1000

    def busy(self):
        """Why the TV should be left alone now, or None."""
        top = self.on_screen()
        if top and top != self.home():
            return f'{top} is open'
        return 'something is playing' if self.playing() else None

    def apps(self):
        """{package: activity} of the installed or updated apps that have an icon."""
        own = set(re.findall(r'^package:/data/.*=([\w.]+)$', self.sh('pm list packages -f'), re.M))
        icons = self.sh('cmd package query-activities --brief -a android.intent.action.MAIN '
                        '-c android.intent.category.LEANBACK_LAUNCHER')
        found = {p: a for p, a in re.findall(r'^\s*([\w.]+)/([\w.$]+)\s*$', icons, re.M)}
        return {p: a for p, a in found.items() if p in own and p not in (self.home(), 'com.android.vending')}

    def compiled(self):
        return compile_status(self.sh('dumpsys package dexopt'))

    def webview(self):
        found = re.search(r'Current WebView package.*\(([\w.]+), ', self.sh('dumpsys webviewupdate'))
        return found.group(1) if found else None

    # --- limit on cached processes ---

    def limit(self):
        value = self.sh('cmd device_config get activity_manager max_cached_processes')
        return None if value in ('null', '') else value

    def set_limit(self, value):
        name = 'activity_manager max_cached_processes'
        self.sh(f'cmd device_config delete {name}' if value is None else f'cmd device_config put {name} {value}')

    # --- apps ---

    def go_home(self):
        self.sh('am start -a android.intent.action.MAIN -c android.intent.category.HOME')

    def cold_start(self, package, activity):
        """Milliseconds until the app shows its first picture, or None if it cannot be measured.

        `am kill` instead of `force-stop`: it spares an app that is recording or downloading, and it does not
        erase the app's planned jobs and alarms.
        """
        self.go_home()
        self.sh(f'sleep 2; am kill {package}; sleep 1')
        if self.sh(f'pidof {package}'):
            return None
        return self._number(r'TotalTime: (\d+)', self.sh(f'am start -W -n {package}/{activity}'))

    def start_time(self, package, activity, runs=RUNS):
        times = [self.cold_start(package, activity) for _ in range(runs + 1)][1:]
        self.go_home()
        return None if None in times else round(statistics.median(times))

    def compile(self, package, mode):
        return 'Success' in self.sh(f'cmd package compile -m {mode} -f {package}', timeout=900)

    def tune_app(self, package, activity, status):
        """Compile for the way the app is really used, measure before and after, keep only what helps."""
        started = time.monotonic()
        before = self.start_time(package, activity)
        if before is None:
            return {'result': 'skipped', 'why': 'it keeps working in the background, or did not start'}
        if not self.compile(package, 'speed-profile'):
            return {'result': 'skipped', 'why': 'the TV refused to compile it'}
        after = self.start_time(package, activity)
        idle = self.idle_seconds()
        touched = idle is not None and idle < time.monotonic() - started
        kept = after is not None and not touched and after <= before * WORSE
        if not kept:
            self.compile(package, status if status.startswith(('speed', 'quicken', 'space')) else 'verify')
        return {'result': 'kept' if kept else 'put back', 'before': before, 'after': after,
                'why': 'somebody used the remote during the test' if touched else None}

    def restrict(self, package, mode='ignore'):
        self.sh(f'cmd appops set {package} RUN_ANY_IN_BACKGROUND {mode}; cmd appops write-settings')

    def restriction(self, package):
        found = re.search(r'RUN_ANY_IN_BACKGROUND: (\w+)', self.sh(f'cmd appops get {package} RUN_ANY_IN_BACKGROUND'))
        return found.group(1) if found else 'default'

    # --- while casting ---

    def name(self):
        """The name the TV shows in the Cast menu."""
        return self.sh('settings get global device_name').strip()

    def log_mark(self):
        return self.sh("date '+%m-%d %H:%M:%S.000'")

    def dropped_frames(self, mark):
        """Pictures the TV threw away. Only Realtek TVs write this down."""
        return int(self.sh(f"logcat -d -b main -T '{mark}' | grep -c 'dvo frame dropped'") or 0)

    def video_size(self):
        """Size of the picture that arrives. Two layers of the Cast screen itself are always Full HD."""
        sizes = [(int(w), int(h)) for w, h in
                 re.findall(r'sourceCrop=.0\.0+ +0\.0+ +(\d+)\.\d+ +(\d+)', self.sh('dumpsys SurfaceFlinger'))]
        for own in ((1920, 1080), (1919, 1079)):
            if own in sizes:
                sizes.remove(own)
        return '{}x{}'.format(*sizes[0]) if len(sizes) == 1 else None
