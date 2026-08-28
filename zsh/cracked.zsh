# cracked: 2x2 grid of coding agents in a new iTerm2 window.
#   cracked                          one keypress per pane
#   cracked 1 2 3 4                  by menu index
#   cracked codex claude agy agent   by name
cracked() {
  local -a menu=(codex claude agy agent)
  local -a picks

  if (( $# )); then
    (( $# == 4 )) || { print -u2 "cracked: need 4 agents, got $#"; return 1 }
    picks=("$@")
  else
    print -r -- "  1 codex   2 claude   3 agy   4 agent   (enter = default, q = quit)"
    local i key
    for i in 1 2 3 4; do
      while true; do
        printf '  pane %d ▸ ' $i
        read -sk 1 key
        case $key in
          [1-4])        picks+=("${menu[$key]}"); print -r -- "${menu[$key]}"; break ;;
          $'\n'|$'\r')  picks+=("${menu[$i]}");   print -r -- "${menu[$i]}";   break ;;
          q|$'\e')      print -r -- "quit"; return 1 ;;
          *)            print -r -- "?" ;;
        esac
      done
    done
  fi

  local -a cmds
  local p
  for p in "${picks[@]}"; do
    [[ $p == [1-4] ]] && p=${menu[$p]}
    command -v "${p%% *}" >/dev/null 2>&1 || { print -u2 "cracked: not on PATH: ${p%% *}"; return 1 }
    cmds+=("cd ${(q)PWD} && $p")
  done

  osascript - "${cmds[@]}" "${picks[@]}" <<'OSA'
on run argv
	tell application "iTerm2"
		activate
		set w to (create window with default profile)
		tell w
			try
				set zoomed to true
			end try
			set s1 to current session
			tell s1 to set s2 to (split vertically with same profile)
			tell s1 to set s3 to (split horizontally with same profile)
			tell s2 to set s4 to (split horizontally with same profile)
			set panes to {s1, s2, s3, s4}
			repeat with i from 1 to 4
				tell (item i of panes)
					try
						set name to (item (i + 4) of argv)
					end try
					write text (item i of argv)
				end tell
			end repeat
			tell s1 to select
		end tell
	end tell
end run
OSA
}
