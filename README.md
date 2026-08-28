# config

Configs I use, one directory per application, kept in sync with a script.

```
zsh/                 shell rc, completion, the cracked agent grid, boot splash
agent-statusbar/     iTerm2 status bar fed by Claude Code and Codex hooks
oh-my-posh/          prompt themes
claude/              Claude Code settings, global CLAUDE.md, agents, status line
codex/               Codex hooks and agent definitions
opencode/            OpenCode config
git/                 gitconfig and global ignore
zed/                 Zed settings
cliproxyapi/         local CLI proxy config, reference only
skills/config-sync/  the skill that drives all of the above
```

## Sync

```sh
./sync.sh status     # what differs between repo and machine
./sync.sh collect    # machine -> repo
./sync.sh install    # repo -> machine
./sync.sh scan       # check the tree and git history
./sync.sh -h         # usage
```

`-n` on any of them is a dry run. Every path is declared in
[`manifest`](manifest), and the script touches nothing else.

## Modes

Each manifest entry is `both` or `collect`.

`both` is portable as written and moves in both directions. `collect` goes
machine to repo only, for files carrying something the next machine should not
inherit, such as an absolute home path or a per-host list. `install` skips
those.

## Gates

The repo is public, so `collect` runs three checks before anything lands.

`redact()` rewrites credential shapes and the machine's home path into
placeholders. If it rewrites a `both` entry, collect fails. A file that needs
rewriting is not safe to install back, so its mode is wrong.

`scan_patterns()` looks for credential shapes in the working tree and in git
history. History counts, because deleting a line does not unpublish it. Every
commit that carried it is still served.

The denylist holds literal terms that should never be published. It is read
from `~/.config/config-sync/denylist`, or `$CONFIG_SYNC_DENYLIST`, and lives
outside the repo, since committing such a list here would publish the terms
themselves. Matches are never stripped automatically. Collect refuses the file
and you edit the source.

`gitleaks` runs too when it is installed.

## Agent use

`skills/config-sync/SKILL.md` covers running this from Claude Code or Codex.

```sh
./sync.sh install-skill    # copies it to ~/.claude/skills and ~/.codex/skills
```
