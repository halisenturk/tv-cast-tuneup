#!/system/bin/sh
# VERSION=1
# Runs ON the TV, with the rights of the adb shell. Closes the apps you chose after you leave them.
# It sleeps until Android reports an event (another app on screen, screen off); it does not poll.
#   NOW    apps to close a few seconds after leaving (players that keep the TV's only video decoder)
#   LATER  apps to close after LATER_S seconds in the background
# "am kill" spares an app that is recording, downloading or playing music, and keeps its planned jobs.
# Settings: tv-cast-tuneup.conf next to this file, written by `tuneup keep on`.
# Stop it:  kill -- -$(cat /data/local/tmp/tv-cast-tuneup.pid)
D=${D:-/data/local/tmp}
NAME=tv-cast-tuneup
PIDF=$D/$NAME.pid
LOG=$D/$NAME.log
NOW="" LATER="" APPS="" HOME_APP="" LATER_S=600 SWEEP_S=900
# shellcheck source=/dev/null
. "$D/$NAME.conf" || exit 1

log(){
  [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 65536 ] && { tail -n 200 "$LOG" > "$LOG.1"; mv "$LOG.1" "$LOG"; }
  echo "$(date '+%F %T') [watcher] $*" >> "$LOG"
}
has(){ case " $1 " in *" $2 "*) return 0;; esac; return 1; }

old=$(cat "$PIDF" 2>/dev/null)
if [ -n "$old" ] && [ "$old" != "$$" ] && tr '\0' ' ' < "/proc/$old/cmdline" 2>/dev/null | grep -q tv-watcher; then exit 0; fi
echo $$ > "$PIDF"

TOP=""        # the app on screen
WAIT=""       # planned closings: "package:time package:time"
SWEPT=0

drop(){ local y="" w; for w in $WAIT; do [ "${w%%:*}" = "$1" ] || y="$y $w"; done; WAIT="$y"; }
plan(){ drop "$1"; WAIT="$WAIT $1:$((SECONDS + $2))"; }

close_app(){
  [ "$1" = "$TOP" ] && return
  [ -z "$(pidof "$1")" ] && return
  cmd activity kill "$1" >/dev/null 2>&1
  sleep 1
  if [ -z "$(pidof "$1")" ]; then log "closed $1"; return; fi
  # Still there. Only an app from NOW that holds the video decoder is stopped by force.
  has "$NOW" "$1" || return
  local p
  for p in $(pidof "$1"); do
    if dumpsys media.resource_manager | sed -n "/^    Pid: $p\$/,/^    Pid: /p" | grep -q video-codec; then
      cmd activity force-stop "$1" >/dev/null 2>&1
      log "stopped $1: it kept the video decoder in the background"; return
    fi
  done
}

on_screen(){
  local new="$1" last="$TOP"
  [ "$new" = "$last" ] && return
  # Menus, voice search and permission windows open on top of an app that is still in use: ignore them.
  [ "$new" = "$HOME_APP" ] || has "$APPS" "$new" || return
  TOP="$new"; drop "$new"
  if has "$NOW" "$last"; then plan "$last" 3
  elif has "$LATER" "$last"; then plan "$last" "$LATER_S"; fi
}

look(){ TOP=$(dumpsys activity activities 2>/dev/null | grep -E '(mR|topR)esumedActivity' | head -n 1 | sed 's/.* u[0-9]* //; s/\/.*//'); }

sweep(){      # chosen apps that woke up by themselves in the background
  local p
  for p in $NOW $LATER; do
    case "$WAIT" in *" $p:"*) continue;; esac
    close_app "$p"
  done
  SWEPT=$SECONDS
}

look
log "started (version $(grep -m1 -o 'VERSION=.*' "$0" | cut -d= -f2), pid $$)"
while :; do
  logcat -b events -v brief -T 1 -s wm_set_resumed_activity am_set_resumed_activity screen_toggled 2>/dev/null | while :; do
    t=$((SWEPT + SWEEP_S - SECONDS))
    for w in $WAIT; do left=$((${w##*:} - SECONDS)); [ $left -lt $t ] && t=$left; done
    [ $t -lt 1 ] && t=1
    IFS= read -r -t $t line; rc=$?
    if [ $rc -eq 0 ]; then
      case "$line" in
        *set_resumed_activity*) a="${line#*\[}"; a="${a#*,}"; on_screen "${a%%/*}";;
        *screen_toggled*": 0"*) for p in $NOW $LATER; do cmd activity kill "$p" >/dev/null 2>&1; done; log "screen off";;
      esac
    elif [ $rc -le 128 ]; then break; fi        # above 128: only the time ran out. Otherwise logcat ended.
    for w in $WAIT; do
      if [ "${w##*:}" -le $SECONDS ]; then drop "${w%%:*}"; close_app "${w%%:*}"; fi
    done
    [ $((SECONDS - SWEPT)) -ge $SWEEP_S ] && sweep
  done
  [ -n "${ONCE:-}" ] && exit 0
  sleep 5
  look
done
