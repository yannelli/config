# Agent chrome.
#
# Neither Claude Code nor Codex can draw a powerline status line of its own, so
# the chrome is an iTerm2 status bar carried by a per-agent dynamic profile
# (~/Library/Application Support/iTerm2/DynamicProfiles/agent-statusbar.json):
# "Sky" for Codex, "Claude" for Claude Code. Both inherit everything from
# Default except the bar, so swapping in and out is invisible apart from it.
#
# Hooks in ~/.codex/config.toml and ~/.claude/settings.json push the live
# values into it via ~/.config/agent-statusbar/agent-statusbar.py.

if [[ "$TERM_PROGRAM" == "iTerm.app" ]]; then
  _agent_statusbar_run() {
    local binary="$1" profile="$2"
    shift 2
    printf '\033]1337;SetProfile=%s\a' "$profile"
    command "$binary" "$@"
    local rc=$?
    # Clear the segments before handing the terminal back. SessionEnd does this
    # too, but not when the agent is killed rather than exited.
    /usr/bin/env python3 "$HOME/.config/agent-statusbar/agent-statusbar.py" --clear 2>/dev/null
    printf '\033]1337;SetProfile=Default\a'
    return $rc
  }

  codex()  { _agent_statusbar_run codex Sky "$@" }
  claude() { _agent_statusbar_run claude Claude "$@" }
  agy()    { _agent_statusbar_run agy Google "$@" }
  grok()   { _agent_statusbar_run grok Grok "$@" }

  # Escape hatch if a crash leaves a session on the wrong profile.
  agent-statusbar-reset() {
    /usr/bin/env python3 "$HOME/.config/agent-statusbar/agent-statusbar.py" --clear 2>/dev/null
    printf '\033]1337;SetProfile=Default\a'
  }
fi
