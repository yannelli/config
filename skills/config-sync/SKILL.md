---
name: config-sync
description: Sync local dotfiles and agent configs with the yannelli/config repo. Use when asked to publish, push, pull, install, or check drift on shell, Claude Code, Codex, OpenCode, oh-my-posh, git, or Zed configuration, or when a config file was just edited and should be mirrored to the repo.
---

# config-sync

`yannelli/config` is a public repo. The rules below exist because a mistake
here is published permanently.

Clone it to `~/Projects/config` if it is not already on disk:

```sh
gh repo clone yannelli/config ~/Projects/config
```

All work happens in that clone. `sync.sh` only touches paths listed in
`manifest`.

## The three commands

```sh
./sync.sh status     # what differs, writes nothing
./sync.sh collect    # machine -> repo, redacting, then scans
./sync.sh install    # repo -> machine, both-mode entries only
```

Add `-n` to any of them for a dry run.

## Publishing a local change

1. `./sync.sh status` and read it. Confirm the files it reports as differing
   are the ones the user actually changed.
2. `./sync.sh collect`. It exits non-zero on any gate failure.
3. If it exits non-zero, stop and report. Do not commit. See below.
4. `git diff` and read every hunk. Redaction is mechanical and will sometimes
   rewrite a value that only looked like a credential.
5. Commit with a message naming the applications touched, for example
   `zsh, claude: publish cracked grid and agent defs`.
6. Push only if the user asked you to. Pushing to a public repo is the
   irreversible step.

## Installing onto a machine

1. `./sync.sh install -n` first, always. Read which paths it would overwrite.
2. `./sync.sh install`. Each overwritten file is backed up alongside as
   `<name>.sync-bak`.
3. `collect`-mode entries are skipped by design. Do not work around this.

## When collect fails

Three failures, three different fixes.

**"redaction rewrote a two-way file."** A `both` entry contains something
redaction changed, either a credential shape or the machine's absolute home
path. A file that needs rewriting cannot be installed back verbatim, so the
mode is wrong. Either remove the machine-specific value from the source config
or change that entry to `collect`. Say which you chose and why.

**"contains denylisted terms."** The file contains a term from the private
denylist. Nothing is stripped automatically. Fix the source config on the
machine, then re-run `collect`. The term is usually in a comment or an example
and can be made generic without changing behavior; verify the edit is
comment-only before saying so. If it is load-bearing, mark the entry `collect`
or drop it.

The denylist is read from `~/.config/config-sync/denylist`, outside the repo,
and must stay there. Do not add it to the manifest, commit it, or quote its
contents into a commit message, PR body, or anything else that reaches the
repo.

**"LEAK."** A credential shape reached the repo tree or is present in git
history. History counts, because deleting the line does not unpublish it.
Report the file and line to the user and recommend rotating the credential, on
the basis that anything sitting in a plaintext config should be treated as
already exposed. Then fix the source and re-collect.

Never weaken a rule in `redact()`, `scan_patterns()`, or the denylist to make a
run go green. If a rule is a genuine false positive, say so and let the user
decide.

## Adding a config to the repo

Append a line to `manifest`, then `./sync.sh collect`.

```
both     zsh/cracked.zsh        ~/.config/zsh/cracked.zsh
collect  claude/settings.json   ~/.claude/settings.json
```

Use `collect` when the file carries machine-local state: absolute paths,
credentials, per-host project lists, anything the next machine should not
inherit. Use `both` only when the file is portable as written. A trailing `/`
on both paths syncs a whole directory.

Use `collect` when unsure. The guards will tell you if you marked something
`both` wrongly. Nothing tells you if you marked it `collect` wrongly, and that
mistake costs nothing.

## Do not

- Commit without reading `git diff` in full.
- Push without being asked.
- Write a commit message or PR description that quotes a credential, names a
  denylisted term, or describes where sensitive values live on the machine.
  Those texts are as public as the code.
- Add anything under `~/.claude/skills/` or `~/.codex/skills/` to the manifest.
  Most of it is vendored from installed plugins and is not the user's to
  republish.
- Add agent configs that accumulate per-host state, such as
  `~/.codex/config.toml`. Machine-local project lists and hook state do not
  belong in a shared repo.
- Add credential stores: `~/.cli-proxy-api/*.json`, `~/.aws`, `~/.ssh`,
  `~/.gnupg`, `*.local.json`.
