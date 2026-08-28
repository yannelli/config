#!/usr/bin/env bash
#
# sync.sh - move configs between this repo and the local machine.
#
#   ./sync.sh status         show what differs, change nothing
#   ./sync.sh collect        machine -> repo, redacting as it goes
#   ./sync.sh install        repo -> machine (skips collect-only entries)
#   ./sync.sh scan           secret-scan the tree and git history
#   ./sync.sh install-skill  drop the config-sync skill into Claude and Codex
#
# -n / --dry-run reports what would happen without writing.
#
# Everything is driven by ./manifest. This script never touches a path that
# is not listed there.

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="$REPO/manifest"
# Literal terms that must never be published. Kept outside the repo, because a
# denylist committed to a public repo discloses the words it protects.
DENYLIST="${CONFIG_SYNC_DENYLIST:-$HOME/.config/config-sync/denylist}"
DRY=0
FAILFILE="$(mktemp)"
trap 'rm -f "$FAILFILE"' EXIT

if [ -t 1 ]; then
  RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; DIM=$'\033[2m'; OFF=$'\033[0m'
else
  RED=''; GRN=''; YEL=''; DIM=''; OFF=''
fi

say()  { printf '%s\n' "$*"; }
ok()   { printf '  %sok%s      %s\n'   "$GRN" "$OFF" "$*"; }
chg()  { printf '  %schanged%s %s\n'   "$YEL" "$OFF" "$*"; }
skip() { printf '  %sskip%s    %s\n'   "$DIM" "$OFF" "$*"; }
err()  { printf '  %sFAIL%s    %s\n'   "$RED" "$OFF" "$*"; printf fail >> "$FAILFILE"; }

# Junk that must never reach the repo or the machine.
is_junk() {
  case "$(basename "$1")" in
    .DS_Store|*.pyc|*.bak|*.bak-*|*.backup|.git) return 0 ;;
  esac
  case "$1" in
    */__pycache__/*|*/node_modules/*|*/.git/*) return 0 ;;
  esac
  return 1
}

# ---------------------------------------------------------------- redaction --
#
# Two jobs: strip credentials, and replace this machine's home path with a
# portable $HOME. If either fires on a `both` entry, collect hard-fails rather
# than publishing a file that would be wrong to install back.

redact() {
  SYNC_USER="$(id -un)" perl -pe '
    s{/Users/\Q$ENV{SYNC_USER}\E}{\$HOME}g;
    s/((?:api_?key|_key|_token|token|secret|password|passwd)"?\s*[:=]\s*)"[^"]{8,}"/$1"<REDACTED>"/gi;
    s/^(\s*signing_?key\s*=\s*)\S+/$1<REDACTED>/gim;
    s/(Bearer\s+)[A-Za-z0-9._~+\/-]{16,}={0,2}/$1<REDACTED>/g;
    s/\b(?:sk|fc)-[A-Za-z0-9_-]{20,}/<REDACTED>/g;
    s/\bgh[pousr]_[A-Za-z0-9]{30,}/<REDACTED>/g;
    s/\bgithub_pat_[A-Za-z0-9_]{40,}/<REDACTED>/g;
    s/\bAIza[A-Za-z0-9_-]{30,}/<REDACTED>/g;
    s/\bAKIA[0-9A-Z]{16}\b/<REDACTED>/g;
    s/\bxox[baprs]-[A-Za-z0-9-]{10,}/<REDACTED>/g;
    s/\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/<REDACTED>/g;
  '
}

# Credential shapes. A match in the tree or in history stops the run, and
# callers must not proceed past it.
scan_patterns() {
  cat <<'PAT'
(sk|fc)-[A-Za-z0-9_-]{20,}
gh[pousr]_[A-Za-z0-9]{30,}
github_pat_[A-Za-z0-9_]{40,}
AIza[A-Za-z0-9_-]{30,}
AKIA[0-9A-Z]{16}
xox[baprs]-[A-Za-z0-9-]{10,}
eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}
-----BEGIN [A-Z ]*PRIVATE KEY-----
PAT
}

# One term per line, # comments and blanks dropped. Matched case-insensitively
# as a substring, so "acme" catches "acme-web" and "AcmeCorp".
denylist_terms() {
  [ -f "$DENYLIST" ] || return 0
  grep -vE '^[[:space:]]*(#|$)' "$DENYLIST" 2>/dev/null
}

# Report which denylisted terms a file contains. Emits the term, never the
# surrounding line, to keep matches out of stdout and CI logs.
denylist_hits() {
  local f="$1" term
  [ -f "$f" ] || return 0
  while IFS= read -r term; do
    [ -n "$term" ] || continue
    grep -qiF -- "$term" "$f" 2>/dev/null && printf '%s\n' "$term"
  done < <(denylist_terms)
}

# ----------------------------------------------------------------- manifest --

expand() {
  case "$1" in
    "~/"*) printf '%s/%s\n' "$HOME" "${1#\~/}" ;;
    *)     printf '%s\n' "$1" ;;
  esac
}

# Emit "mode<TAB>repo<TAB>local" per entry, comments and blanks dropped.
entries() {
  if [ ! -f "$MANIFEST" ]; then
    printf 'sync.sh: no manifest at %s\n' "$MANIFEST" >&2
    exit 2
  fi
  awk '!/^[[:space:]]*(#|$)/ { print $1 "\t" $2 "\t" $3 }' "$MANIFEST"
}

# List files inside a directory entry, relative to it.
list_dir() {
  local root="$1" f rel
  [ -d "$root" ] || return 0
  find "$root" -type f 2>/dev/null | while IFS= read -r f; do
    is_junk "$f" && continue
    rel="${f#$root}"
    rel="${rel#/}"
    printf '%s\n' "$rel"
  done | sort
}

# ------------------------------------------------------------------ collect --
#
# Copies with cp -p first so the destination inherits the source's mode, then
# overwrites the bytes in place so the exec bit on the scripts survives.

collect_file() {
  local src="$1" dst="$2" mode="$3" label="$4" tmp rc=0

  if [ ! -f "$src" ]; then
    skip "$label ${DIM}(no local file at $src)${OFF}"
    return 0
  fi

  tmp="$(mktemp)" || return 1
  redact < "$src" > "$tmp"

  # Redaction handles credentials and paths. It cannot recognise a private term,
  # so the denylist is checked separately and never auto-fixed. Refusing to
  # publish beats silently rewriting someone's comment.
  local hits
  hits="$(denylist_hits "$tmp" | tr '\n' ' ')"
  if [ -n "$hits" ]; then
    err "$label contains denylisted terms: ${hits% }"
    printf '          edit the source at %s, then re-run\n' "$src"
    rm -f "$tmp"
    return 1
  fi

  if ! cmp -s "$tmp" "$src"; then
    if [ "$mode" = both ]; then
      err "$label redaction rewrote a two-way file; mark it collect-only or fix the source"
      diff "$src" "$tmp" | sed 's/^/          /' | head -12
      rm -f "$tmp"
      return 1
    fi
  fi

  if cmp -s "$tmp" "$dst" 2>/dev/null; then
    ok "$label"
  else
    if [ "$DRY" = 1 ]; then
      chg "$label ${DIM}(dry run)${OFF}"
    else
      mkdir -p "$(dirname "$dst")"
      cp -p "$src" "$dst" && cat "$tmp" > "$dst" || rc=1
      [ $rc = 0 ] && chg "$label" || err "$label write failed"
    fi
  fi

  rm -f "$tmp"
  return $rc
}

install_file() {
  local src="$1" dst="$2" label="$3" rc=0

  if [ ! -f "$src" ]; then
    skip "$label ${DIM}(not in repo)${OFF}"
    return 0
  fi
  if grep -q '<REDACTED>' "$src" 2>/dev/null; then
    err "$label contains <REDACTED>; refusing to install a placeholder over a real config"
    return 1
  fi

  if cmp -s "$src" "$dst" 2>/dev/null; then
    ok "$label"
  else
    if [ "$DRY" = 1 ]; then
      chg "$label ${DIM}(dry run -> $dst)${OFF}"
    else
      mkdir -p "$(dirname "$dst")"
      [ -f "$dst" ] && cp -p "$dst" "$dst.sync-bak"
      cp -p "$src" "$dst" || rc=1
      [ $rc = 0 ] && chg "$label ${DIM}-> $dst${OFF}" || err "$label write failed"
    fi
  fi
  return $rc
}

# --------------------------------------------------------------- subcommands --

cmd_collect() {
  say "collect  machine -> repo"
  local mode repo loc abs rel
  while IFS=$'\t' read -r mode repo loc; do
    abs="$(expand "$loc")"
    case "$repo" in
      */)
        list_dir "${abs%/}" | while IFS= read -r rel; do
          collect_file "${abs%/}/$rel" "$REPO/${repo}$rel" "$mode" "${repo}$rel"
        done
        [ -d "${abs%/}" ] || skip "$repo ${DIM}(no local dir at $abs)${OFF}"
        ;;
      *)
        collect_file "$abs" "$REPO/$repo" "$mode" "$repo"
        ;;
    esac
  done < <(entries)
}

cmd_install() {
  say "install  repo -> machine"
  local mode repo loc abs rel
  while IFS=$'\t' read -r mode repo loc; do
    abs="$(expand "$loc")"
    if [ "$mode" != both ]; then
      skip "$repo ${DIM}(collect-only)${OFF}"
      continue
    fi
    case "$repo" in
      */)
        list_dir "$REPO/${repo%/}" | while IFS= read -r rel; do
          install_file "$REPO/${repo}$rel" "${abs%/}/$rel" "${repo}$rel"
        done
        ;;
      *)
        install_file "$REPO/$repo" "$abs" "$repo"
        ;;
    esac
  done < <(entries)
}

cmd_status() {
  say "status   repo vs machine"
  local mode repo loc abs rel tmp
  while IFS=$'\t' read -r mode repo loc; do
    abs="$(expand "$loc")"
    case "$repo" in
      */)
        { list_dir "${abs%/}"; list_dir "$REPO/${repo%/}"; } | sort -u | while IFS= read -r rel; do
          status_one "${abs%/}/$rel" "$REPO/${repo}$rel" "$mode" "${repo}$rel"
        done
        ;;
      *)
        status_one "$abs" "$REPO/$repo" "$mode" "$repo"
        ;;
    esac
  done < <(entries)
}

status_one() {
  local src="$1" dst="$2" mode="$3" label="$4" tmp
  local tag=""
  [ "$mode" = both ] || tag=" ${DIM}[collect-only]${OFF}"

  if [ ! -f "$src" ] && [ ! -f "$dst" ]; then return 0; fi
  if [ ! -f "$src" ]; then chg "$label${tag} ${DIM}repo only${OFF}";  return 0; fi
  if [ ! -f "$dst" ]; then chg "$label${tag} ${DIM}machine only${OFF}"; return 0; fi

  tmp="$(mktemp)"; redact < "$src" > "$tmp"
  if cmp -s "$tmp" "$dst"; then ok "$label${tag}"; else chg "$label${tag} ${DIM}differs${OFF}"; fi
  rm -f "$tmp"
}

cmd_scan() {
  say "scan     looking for live credentials in the tree and git history"
  local pat hits found=0

  # Every added line in every commit, dumped once. Built up front because
  # `git log -p | grep -q` under `set -o pipefail` reports failure even on a
  # match: grep -q exits at the first hit, git dies of SIGPIPE, and pipefail
  # takes git's 141 as the pipeline's status. Grepping a file avoids the whole
  # class of problem.
  local added=""
  if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
    added="$(mktemp)"
    git -C "$REPO" log -p --all -- . 2>/dev/null | grep -E "^\+" | sort -u > "$added"
  fi

  while IFS= read -r pat; do
    hits="$(grep -rInE --exclude-dir=.git --exclude=sync.sh -- "$pat" "$REPO" 2>/dev/null)"
    if [ -n "$hits" ]; then
      found=1
      printf '  %sLEAK%s    /%s/\n' "$RED" "$OFF" "$pat"
      printf '%s\n' "$hits" | sed 's/^/          /'
    fi
  done < <(scan_patterns)

  hits="$(grep -rIn --exclude-dir=.git --exclude=sync.sh -- "/Users/$(id -un)" "$REPO" 2>/dev/null)"
  if [ -n "$hits" ]; then
    found=1
    printf '  %sLEAK%s    un-redacted home path\n' "$RED" "$OFF"
    printf '%s\n' "$hits" | sed 's/^/          /'
  fi

  if [ -f "$DENYLIST" ]; then
    local term dhits="" n_tree n_hist
    while IFS= read -r term; do
      [ -n "$term" ] || continue
      n_tree="$(grep -rliF --exclude-dir=.git --exclude=sync.sh -- "$term" "$REPO" 2>/dev/null | wc -l | tr -d ' ')"
      n_hist=0
      [ -n "$added" ] && n_hist="$(grep -ciF -- "$term" "$added" 2>/dev/null || true)"
      if [ "$n_tree" != 0 ]; then
        dhits="$dhits $term(tree)"
      elif [ "${n_hist:-0}" != 0 ]; then
        dhits="$dhits $term(history)"
      fi
    done < <(denylist_terms)
    if [ -n "$dhits" ]; then
      found=1
      printf '  %sLEAK%s    denylisted terms:%s\n' "$RED" "$OFF" "$dhits"
    else
      ok "denylist clean (tree and history)"
    fi
  else
    skip "no denylist at $DENYLIST"
  fi

  # A secret removed from the working tree is still served by GitHub from every
  # commit that carried it, so the tree passing on its own means nothing.
  if [ -n "$added" ]; then
    local hist
    hist="$(grep -F -- "/Users/$(id -un)" "$added" 2>/dev/null | head -20)"
    while IFS= read -r pat; do
      [ -n "$pat" ] || continue
      hist="$hist
$(grep -E -- "$pat" "$added" 2>/dev/null | head -20)"
    done < <(scan_patterns)
    hist="$(printf '%s\n' "$hist" | grep -v '^$' | sort -u)"
    if [ -n "$hist" ]; then
      found=1
      printf '  %sLEAK%s    present in git history (already public if pushed)\n' "$RED" "$OFF"
      printf '%s\n' "$hist" | cut -c1-140 | sed 's/^/          /'
    else
      ok "git history clean"
    fi
    rm -f "$added"
  fi

  if command -v gitleaks >/dev/null 2>&1; then
    # No --no-git: let gitleaks walk the history too.
    if gitleaks detect --source "$REPO" --redact --no-banner >/dev/null 2>&1; then
      ok "gitleaks clean (tree and history)"
    else
      found=1
      printf '  %sLEAK%s    gitleaks found something; rerun for detail:\n' "$RED" "$OFF"
      printf '          gitleaks detect --source %s --redact\n' "$REPO"
    fi
  else
    skip "gitleaks not installed (brew install gitleaks)"
  fi

  if [ "$found" = 0 ]; then ok "no credential shapes found"; return 0; fi
  printf fail >> "$FAILFILE"
  return 1
}

cmd_install_skill() {
  say "install-skill"
  local src="$REPO/skills/config-sync" d
  if [ ! -d "$src" ]; then err "no skill at $src"; return 1; fi
  for d in "$HOME/.claude/skills/config-sync" "$HOME/.codex/skills/config-sync"; do
    if [ "$DRY" = 1 ]; then
      chg "$d ${DIM}(dry run)${OFF}"
    else
      mkdir -p "$d" && cp -p "$src"/* "$d"/ && chg "$d" || err "$d"
    fi
  done
}

# ---------------------------------------------------------------------- main --

CMD=""
for a in "$@"; do
  case "$a" in
    -n|--dry-run) DRY=1 ;;
    -h|--help)    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)           printf 'sync.sh: unknown flag %s\n' "$a" >&2; exit 2 ;;
    *)            CMD="$a" ;;
  esac
done

case "$CMD" in
  collect)       cmd_collect; say ""; cmd_scan ;;
  install)       cmd_install ;;
  status)        cmd_status ;;
  scan)          cmd_scan ;;
  install-skill) cmd_install_skill ;;
  ""|*)          sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac

[ -s "$FAILFILE" ] && exit 1
exit 0
