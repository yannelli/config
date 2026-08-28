# yannelli-boot: an animated YANNELLI title card while the shell starts up.
#
# The splash runs as a background process on the alternate screen, so the rest
# of .zshrc keeps initialising underneath it rather than the animation costing
# three idle seconds. A one-shot precmd hook then closes it just before the
# first prompt is drawn, which is the true end of startup regardless of what
# order the rest of the rc file runs in.
#
# Each boot is timed and appended to a samples file; the rolling average paces
# the progress bar on the next boot, so the bar tracks this machine rather than
# a hardcoded guess.
#
# Nothing here forks a helper process. The wait uses zsh/zselect rather than
# `sleep`, so no stray command shows up in ps, the tab title, or the iTerm
# status bar's job segment while the splash is on screen.
#
# Source this as early as possible in .zshrc. Works as an oh-my-zsh custom
# plugin too: symlink this directory into ~/.oh-my-zsh/custom/plugins/.
#
#   YANNELLI_BOOT=0     disable entirely
#   yannelli-boot       replay it by hand
#   yannelli-boot-stats show the recorded load times
#   spacebar (during the splash) pauses it and makes the Clawds playable;
#   double-space quickly while running skips it; the first prompt simply waits
#   until you resume a paused splash.

YANNELLI_BOOT_DIR="${0:A:h}"
YANNELLI_BOOT_SPLASH="$YANNELLI_BOOT_DIR/splash.py"
YANNELLI_BOOT_PYTHON="${YANNELLI_BOOT_PYTHON:-/usr/bin/python3}"
YANNELLI_BOOT_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/yannelli-boot/load-times"
YANNELLI_BOOT_KEEP="${YANNELLI_BOOT_KEEP:-20}"

zmodload zsh/datetime 2>/dev/null
zmodload zsh/zselect 2>/dev/null

# Wait without forking. Argument is hundredths of a second.
_yannelli_boot_nap() {
  if zmodload -e zsh/zselect; then
    zselect -t "$1" 2>/dev/null
  else
    command sleep $(( $1 / 100.0 ))
  fi
}

# Undo anything the splash could have left behind: disable mouse reporting,
# show the cursor, and leave the alternate screen. Mouse-off is repeated after
# the screen switch because some terminals restore private modes with it.
_yannelli_boot_restore() {
  printf '\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[0m\033[?25h\033[?1049l\033[?1000l\033[?1002l\033[?1003l\033[?1006l'
}

_yannelli_boot_eligible() {
  [[ -o interactive ]]                || return 1  # never in `zsh -lc` from an agent
  [[ "$TERM_PROGRAM" == "iTerm.app" ]] || return 1
  [[ "$YANNELLI_BOOT" != "0" ]]        || return 1
  [[ -t 1 ]]                           || return 1
  (( SHLVL <= 1 ))                     || return 1  # not in nested shells
  [[ -r "$YANNELLI_BOOT_SPLASH" ]]     || return 1
  [[ -x "$YANNELLI_BOOT_PYTHON" ]]     || return 1
  return 0
}

# Mean of the recorded startups. Falls back to 0, which the splash floors to
# its own minimum, so the first ever boot still paces sensibly.
_yannelli_boot_average() {
  local -a samples
  [[ -r "$YANNELLI_BOOT_CACHE" ]] && samples=( ${(f)"$(<$YANNELLI_BOOT_CACHE)"} )
  (( ${#samples} )) || { print -r -- 0; return }
  local total=0 sample
  for sample in $samples; do
    total=$(( total + sample ))
  done
  printf '%.3f' $(( total / ${#samples} ))
}

_yannelli_boot_record() {
  local elapsed="$1"
  # Ignore absurd values: a suspended or resumed shell would otherwise poison
  # the average for the next twenty boots.
  (( elapsed > 0 && elapsed < 30 )) || return 0
  mkdir -p "${YANNELLI_BOOT_CACHE:h}" 2>/dev/null || return 0
  printf '%.3f\n' "$elapsed" >> "$YANNELLI_BOOT_CACHE"
  local -a samples
  samples=( ${(f)"$(<$YANNELLI_BOOT_CACHE)"} )
  if (( ${#samples} > YANNELLI_BOOT_KEEP )); then
    print -rl -- ${samples[-$YANNELLI_BOOT_KEEP,-1]} > "$YANNELLI_BOOT_CACHE"
  fi
}

_yannelli_boot_start() {
  _yannelli_boot_eligible || return 0
  YANNELLI_BOOT_T0=$EPOCHREALTIME
  # &! backgrounds and disowns in one step, so no job-control noise lands on
  # the prompt when it finishes. The splash joins the tty's foreground
  # process group itself so the spacebar pause can read the keyboard.
  YANNELLI_BOOT_EXPECTED="$(_yannelli_boot_average)" \
    "$YANNELLI_BOOT_PYTHON" "$YANNELLI_BOOT_SPLASH" </dev/null >/dev/null 2>&1 &!
  YANNELLI_BOOT_PID=$!
}

_yannelli_boot_finish() {
  local pid="${1:-$YANNELLI_BOOT_PID}"
  [[ -n "$pid" ]] || return 0
  local pause_file="${TMPDIR:-/tmp}/yannelli-boot-pause-$pid"
  local spill_file="${TMPDIR:-/tmp}/yannelli-boot-spill-$pid"
  # The splash enforces its own minimum on-screen time, so this returns as soon
  # as the outro has actually finished playing.
  kill -USR1 "$pid" 2>/dev/null
  local kill_rc=$?
  [[ -n "$YANNELLI_BOOT_DEBUG" ]] && print "finish: pid=$pid usr1_rc=$kill_rc" >> "$YANNELLI_BOOT_DEBUG"
  if (( ! kill_rc )); then
    local waited=0 paused=0 forced=0
    while kill -0 "$pid" 2>/dev/null; do
      _yannelli_boot_nap 5
      if [[ -e "$pause_file" ]]; then
        # Spacebar pause: the user is playing with the Clawds. Hold the prompt
        # for them, up to a hard five minute cap so nothing can wedge forever.
        waited=0
        (( paused += 1 ))
        if (( paused > 6000 )); then
          kill -TERM "$pid" 2>/dev/null
          forced=1
          break
        fi
      else
        (( waited += 1 ))
        if (( waited > 160 )); then
          kill -TERM "$pid" 2>/dev/null
          forced=1
          break
        fi
      fi
    done
    if (( forced )); then
      # Let the splash finish its finally block before reading the spill.
      local settling=0
      while kill -0 "$pid" 2>/dev/null && (( settling < 100 )); do
        _yannelli_boot_nap 1
        (( settling += 1 ))
      done
    fi
  fi
  _yannelli_boot_restore
  # Keys typed over the splash cannot be pushed back into the tty on macOS,
  # so the splash spills them to a file and we preload the first prompt.
  if [[ -s "$spill_file" ]]; then
    print -z -- "$(<$spill_file)"
  fi
  rm -f -- "$pause_file" "$spill_file" 2>/dev/null
}

# One-shot: record how long startup really took, close the splash, then get out
# of the way so every later prompt is untouched.
_yannelli_boot_precmd() {
  precmd_functions=(${precmd_functions:#_yannelli_boot_precmd})
  [[ -n "$YANNELLI_BOOT_T0" ]] && _yannelli_boot_record $(( EPOCHREALTIME - YANNELLI_BOOT_T0 ))
  _yannelli_boot_finish
  unset YANNELLI_BOOT_PID YANNELLI_BOOT_T0
}

# Replay on demand. Stop is requested up front so it plays exactly its minimum.
yannelli-boot() {
  [[ -r "$YANNELLI_BOOT_SPLASH" ]] || { print -u2 "yannelli-boot: splash.py missing"; return 1 }
  YANNELLI_BOOT_EXPECTED="$(_yannelli_boot_average)" \
    "$YANNELLI_BOOT_PYTHON" "$YANNELLI_BOOT_SPLASH" </dev/null >/dev/null 2>&1 &!
  local pid=$!
  _yannelli_boot_nap 20
  _yannelli_boot_finish "$pid"
}

yannelli-boot-stats() {
  if [[ ! -r "$YANNELLI_BOOT_CACHE" ]]; then
    print "no samples yet: $YANNELLI_BOOT_CACHE"
    return 1
  fi
  local -a samples
  samples=( ${(f)"$(<$YANNELLI_BOOT_CACHE)"} )
  local min=${samples[1]} max=${samples[1]} sample
  for sample in $samples; do
    (( sample < min )) && min=$sample
    (( sample > max )) && max=$sample
  done
  printf 'shell startup over last %d boots: avg %.3fs  min %.3fs  max %.3fs\n' \
    ${#samples} "$(_yannelli_boot_average)" $min $max
}

if _yannelli_boot_eligible; then
  _yannelli_boot_start
  autoload -Uz add-zsh-hook 2>/dev/null && add-zsh-hook precmd _yannelli_boot_precmd \
    || precmd_functions+=(_yannelli_boot_precmd)
fi
