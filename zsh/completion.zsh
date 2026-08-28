# Completion behavior.
#
# First TAB completes as far as the candidates agree and stops at the conflict,
# listing what is left. Second TAB drops into an arrow-key menu over that list.
# Sourced from .zshrc after the grok block runs compinit.

zmodload -i zsh/complist

# Safe to source on its own: only runs compinit if nothing else has.
(( $+functions[compdef] )) || { autoload -Uz compinit && compinit -C }

# ---------------------------------------------------------------- behavior ---

setopt COMPLETE_IN_WORD   # complete from the cursor, not only at the end
setopt ALWAYS_TO_END      # once a completion is chosen, move to end of word
setopt AUTO_LIST          # ambiguous? show the candidates instead of beeping
setopt AUTO_MENU          # a second TAB enters the menu over those candidates
setopt AUTO_PARAM_SLASH   # completed a directory? append the /
setopt LIST_PACKED        # denser columns, fewer wasted rows
setopt NO_LIST_BEEP       # ambiguity is normal, not an error
setopt NO_MENU_COMPLETE   # never silently insert the first match on TAB 1
setopt GLOB_COMPLETE      # project-*<TAB> cycles matches instead of expanding

# ------------------------------------------------------------------- menu ----

zstyle ':completion:*' menu select

# Shift-TAB opens the dropdown outright. AUTO_MENU's second-TAB route works
# too, but it depends on the previous keypress also having been TAB, and
# zsh-autosuggestions' async redraw can land in between and reset that.
bindkey '^[[Z' menu-select

# Inside the menu: Shift-TAB walks backwards, Esc leaves without choosing.
bindkey -M menuselect '^[[Z' reverse-menu-complete
bindkey -M menuselect '^[' send-break

# ---------------------------------------------------------------- matching ---

# Tried in order: exact, then case-insensitive, then treat . _ - as separators
# so `p-s<TAB>` reaches `project-service`. Deliberately no substring pass,
# which would make the common prefix stop being common.
zstyle ':completion:*' matcher-list \
  '' \
  'm:{a-zA-Z}={A-Za-z}' \
  'r:|[._-]=* r:|=*'

zstyle ':completion:*' squeeze-slashes true
zstyle ':completion:*' special-dirs true
zstyle ':completion:*' list-dirs-first true

# cd: prefer directories under $PWD over $cdpath and the dir stack.
zstyle ':completion:*:cd:*' tag-order local-directories directory-stack path-directories

# ---------------------------------------------------------------- presentation

zstyle ':completion:*' verbose true
zstyle ':completion:*' group-name ''
zstyle ':completion:*:descriptions' format '%F{#7CC4FF}%B%d%b%f'
zstyle ':completion:*:messages'     format '%F{#5F87A6}%d%f'
zstyle ':completion:*:warnings'     format '%F{#F5C77E}no matches for %d%f'
zstyle ':completion:*:corrections'  format '%F{#F5C77E}%d (errors: %e)%f'

# LS_COLORS is empty on this box, so colour the list directly. Sky palette,
# same one ~/.codex/themes/sky.tmTheme uses.
zstyle ':completion:*' list-colors \
  ${(s.:.)LS_COLORS} \
  'di=38;2;124;196;255' \
  'ln=38;2;87;217;227' \
  'ex=38;2;127;227;196' \
  'ma=48;2;22;50;74;38;2;234;246;255'

zstyle ':completion:*' select-prompt '%F{#5F87A6}match %m%f'

# ------------------------------------------------------------------- caching --

zstyle ':completion:*' use-cache on
zstyle ':completion:*' cache-path "${XDG_CACHE_HOME:-$HOME/.cache}/zsh/compcache"

# ------------------------------------------------------- inline suggestions ---
# zsh-autosuggestions is sourced earlier in .zshrc. Two changes: fall back to
# completion when history has nothing, and allow accepting a suggestion one
# word at a time so an ambiguous path does not arrive whole.

if (( $+ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE )) || [[ -n ${functions[_zsh_autosuggest_start]} ]]; then
  ZSH_AUTOSUGGEST_STRATEGY=(history completion)
  ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE='fg=#5F87A6'
  ZSH_AUTOSUGGEST_PARTIAL_ACCEPT_WIDGETS=(forward-word emacs-forward-word vi-forward-word)

  # Option-Right accepts one word of the grey suggestion. All three encodings,
  # since iTerm sends a different one per key-handling profile.
  bindkey '^[f'      forward-word
  bindkey '^[[1;3C'  forward-word
  bindkey '^[^[[C'   forward-word
fi
