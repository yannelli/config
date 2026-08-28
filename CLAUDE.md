# Repository Guide

This repo publishes a curated subset of the machine's configuration, one
directory per application. It is public.

Work from the repository root. There is no package manifest, no build, and no
test suite.

## Before Anything Else

Read `skills/config-sync/SKILL.md`. It is the operating procedure for this
repo. `./sync.sh install-skill` installs it into `~/.claude/skills/` and
`~/.codex/skills/`.

## Layout

`manifest` declares every synced path and its direction. `sync.sh` reads it and
touches nothing else. Adding a config means adding a manifest line rather than
copying a file by hand.

Modes are `both`, portable and syncing both ways, and `collect`, machine to
repo only for files carrying an absolute path or per-host state. Use `collect`
when unsure.

## Checks

```sh
./sync.sh status
./sync.sh scan
bash -n sync.sh
python3 -m py_compile claude/statusline.py claude/lifetime-cost.py \
  agent-statusbar/agent-statusbar.py agent-statusbar/gen-iterm-profile.py \
  zsh/plugins/yannelli-boot/splash.py
bash -n claude/statusline-command.sh
zsh -n zsh/zshrc zsh/cracked.zsh zsh/completion.zsh zsh/agent-statusbar.zsh
python3 -m json.tool claude/claude-omp.json >/dev/null
python3 -m json.tool oh-my-posh/claude-minimal.omp.json >/dev/null
```

`opencode/opencode.jsonc` and `zed/settings.json` are JSONC. They carry
comments and trailing commas, so `python3 -m json.tool` rejects them and that
is expected. Each app validates its own file on startup. Check OpenCode field
names against the current schema at <https://opencode.ai/config.json>, then
restart.

`cliproxyapi/config.yaml` is a reference copy with no local counterpart and no
manifest entry. Nothing here starts the proxy.

`claude/lifetime-cost.py` scans `~/.claude/projects/**/*.jsonl` and prints an
estimate rather than a billing figure.

## House Rules

### Design

Write simple, boring units that do one job. Inject dependencies rather than
hiding them behind global state. Add an abstraction only when the current
change requires it.

### Names And Comments

Names must carry meaning. Use comments for constraints, tradeoffs, and why a
decision exists, never to restate what the code already says.

### Pull Requests

One purpose per pull request. When work is blocked or spans concerns, sequence
it and state the required ordering.

### Sources

Trust current official documentation over memory. When searching the web for
technical guidance, include `2026` in the query and verify against official
docs before applying.
