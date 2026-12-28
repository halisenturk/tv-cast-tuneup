# tv-cast-tuneup: test and tune an Android TV, and the way a Linux laptop casts to it

My TV was slow at times, and films I sent to it from my laptop were blurred and stuttered. I had already "optimised" that TV.
**One of my own optimisations was the problem.** This tool runs the measurements that showed it, on *your* TV and *your* computer, and then changes
only what the tests ask for.

> **Built with Claude Code**, an AI coding assistant that wrote much of the code under my direction.

```bash
git clone https://github.com/halisenturk/tv-cast-tuneup && cd tv-cast-tuneup
./tuneup check --tv 192.0.2.10      # test only, changes nothing (use the address of your TV)
./tuneup --tv 192.0.2.10            # test, show the plan, ask, fix, measure again
./tuneup undo                       # put everything back
```

No Python package to install. You need Linux, Python 3.9 or newer and `adb`; for the casting half also `ffmpeg` and Brave, Chrome or Chromium.

## What it tests, and what it does about it

```mermaid
flowchart LR
  T["./tuneup"] --> A["TV<br/>over adb"]
  T --> B["Casting<br/>two real casts of a test film"]
  A --> A1["Limit on background<br/>processes too low?"]
  A --> A2["Apps compiled for the way<br/>you use them?"]
  B --> B1["Does the TV cope when the<br/>browser hands it the film?"]
  B --> B2["Is the computer fast enough<br/>to compress Full HD live?"]
  A1 & A2 & B1 & B2 --> P["Plan"] --> Q{"You say yes"} --> F["Fix, measure again,<br/>keep only what helps"]
```

| Test | What I found on my TV | What the tool does |
|---|---|---|
| **Limit on cached processes** | I had set it to 8 to save memory. Android then *never* counts memory as normal, so it keeps telling the app on screen to give memory back, with 850 MB free | Raises it to 24, only if yours is in that trap |
| **Compiled apps** | I had compiled everything completely (`speed`). Compiling only what is really used (`speed-profile`) started five of six apps **14 to 27% faster**; the sixth showed no clear difference | Measures each app, compiles, measures again, and puts it back if it became slower |
| **The handover** | For a full-screen film the browser first lets the TV play the file itself. My TV could not keep up: more than 200 lost pictures in 10 seconds, sound that stuttered, then a "poor quality" message | Casts a test film with and without the handover, and switches it off if only that one fails |
| **The laptop on battery** | Power saving made it too slow to compress the film, so the browser went down to 478×270 and stayed there | Measures how busy the encoder is. If it is close to the limit, offers `cast-power` |

## Results

Cold start on a TCL TV with Android 11, 2 GB of memory and four 900 MHz cores. The first start of each series does not count:

| App | `speed` | `speed-profile` |
|---|---|---|
| YouTube | 1369 ms | **1125 ms** |
| Video app A | 3464 ms | **2669 ms** |
| Video app B | 2586 ms | 2500 ms (no clear difference) |
| Video app C | 1699 ms | **1320 ms** |
| Video app D | 1413 ms | **1212 ms** |
| Video app E | 1192 ms | **869 ms** |

The same film, sent from the same laptop on battery, on the same evening:

| | Before | With `cast-power` | And without the handover |
|---|---|---|---|
| Picture | 798×450, falling to 478×270 | 1268×714, rising to 1758×990 in two minutes | starts at **1910×1074**, stays between 900p and 990p |
| Pictures lost in the first 10 seconds | more than 200 | 223 | **about 15** |
| Sound | | stuttered at the start | **clean** |

One TV, one laptop. Yours will be different, and that is why the tool measures instead of copying my settings.

## Prepare the TV

1. Settings → Device Preferences → About → press OK seven times on **Build**.
2. Developer options → switch on **USB debugging** (on some TVs also *Network debugging*).
3. Find the address of the TV in its network settings and run `./tuneup check --tv <address>`. The TV asks for permission once: choose
   **Always allow from this computer**.

Debugging gives a computer a lot of power over the TV. Do this only on your home network, never open port 5555 on your router, and switch it off
again if you do not use `keep`.

## Keep it that way

A TV forgets part of this when it restarts, and apps are updated. This looks at the TV every five minutes, and does nothing while somebody is watching:

```bash
./tuneup keep on
./tuneup keep on --close-now org.example.player --close-later org.example.radio --restart-days 7
./tuneup keep off
```

- `--close-now` closes an app a few seconds after you leave it. For players that keep the TV's only video decoder: the next app then has a black
  picture. *Paused does not mean stopped.*
- `--close-later` closes an app after 10 minutes in the background. An app that is recording or downloading is left alone.
- `--restrict` forbids an app to work in the background. `--restart-days` restarts the TV, only when nobody used it for 30 minutes.

## cast-power

Full speed while you cast, your own battery settings the rest of the time. It works by itself: it notices that Brave, Chrome or Chromium is casting.

- **It only raises.** A setting that is already faster stays as it is. At the end every value goes back, unless you changed it in the meantime.
- **You can close the lid.** The film goes on and only the backlight goes off. If the lid is still closed a minute after the film, the laptop sleeps.
- **auto-cpufreq** rewrites its settings every few seconds, so it is paused during the cast. Its configuration file is never touched.

```bash
sudo bash power/install.sh          # ./tuneup offers this when your laptop needs it
cast-power status
sudo bash power/install.sh remove
```

On my laptop a film takes 14 to 17 watts, about three hours on a full battery.

## Good to know

- **"The TV is stuck on the Cast logo."** That is often the cast button *inside a website*: the TV must then fetch the film itself, and some sites refuse it.
  Use the browser menu instead: Cast → Sources → Cast tab.
- **The TV opens and closes apps by itself** while it measures. Use the remote during a measurement and that result is thrown away.
- **Your browser profile** is not used for the tests; they run in a temporary one. The change itself is one value, and the browser must be closed for it.
- **Give the TV a fixed address** in your router. If it changed anyway, `./tuneup undo --tv <new address>` still finds what to put back.
- **Nothing leaves your home.** No account, no statistics. What was there before is kept in `~/.local/state/tv-cast-tuneup/`.

## Tests

```bash
python3 -m unittest discover -s tests      # 43 tests, about half a minute, no TV needed
```

They run against a pretend TV, a pretend `/proc` and `/sys`, and pretend Android commands: an app that becomes slower is put back, a TV in use is never
touched, a phone is refused, silence from the TV is never read as "nothing found", and `undo` really ends where it began.

**What was tried for real:** both halves on the TV above, with Brave 1.101 on Fedora 45 (KDE, Wayland, Intel): the casts, the compilation of six apps, the
watcher on the TV, and `cast-power` with and without auto-cpufreq. Closing the lid was tried with the original on my laptop, not with this version.
**Not tried:** Chrome and Chromium (they share the code, not the testing), other TV brands, Android versions other than 11, AMD processors, GNOME,
power-profiles-daemon, TLP. Reports are welcome.

## What I learned

- **An optimisation needs a measurement, or it is a superstition.** The limit I had set to save memory made the TV worse for sixteen days, and I was sure it helped.
- **A good rule still has exceptions.** The same compilation that made most apps faster made one that I rarely open 21% slower (3254 → 3924 ms):
  Android knew too little about how it is used. The tool noticed and put that one back.
- **A test can be too kind.** With a hidden browser window the same film needed *half* the computing time, because drawing without a graphics card kept the
  processor awake and fast. The test would have hidden the very problem it was written for. It now uses a real window.
- **"No error" is not "it works".** My first test film was exactly 60 seconds long. The browser only hands over films that are longer, so the test
  passed without testing anything. Now the tool says when it could not judge.
- **Look on both sides.** The TV said "poor quality", and the main cause was the power saving of the laptop.

## En français

Un outil pour Linux qui teste une télévision Android et la diffusion depuis l'ordinateur (Cast), puis corrige uniquement ce que les mesures montrent. Côté télé :
la limite de processus en arrière-plan (souvent réglée trop bas par les guides) et la compilation des applications, mesurée avant et après. Côté ordinateur :
deux vraies diffusions d'un film d'essai, le réglage du navigateur qui faisait saccader le son, et un petit service qui donne toute la puissance pendant la
diffusion seulement, même capot fermé. Il demande avant de changer quoi que ce soit, et `./tuneup undo` remet tout comme avant.

## License

[MIT](LICENSE)
