#!/usr/bin/env python3
"""Feed the iTerm2 status bar from Claude Code and Codex hook events.

Neither agent can draw the chrome itself. Codex renders a fixed status line
with one flat colour per item and no template. Claude Code's status line is a
single text row from one command. So the chrome lives in iTerm2's status bar,
and both agents push into it as OSC 1337 SetUserVar user variables.

Both agents write to the same six variables, so one layout shape serves both
and only the running agent's segments appear:

    agentModel   ✳ opus-5 · 1m        /  ◈ gpt-5.6-sol · max
    agentCtx     ◔ 41% · 82k/1.0M
    agentLimits   5h 23%   7d 57%   percent REMAINING; empty if stale
    agentCost     $1.24   $3.8k   session then lifetime; Claude only
    agentBusy    ◍ shell · 12s        (empty when idle)
    agentIdle    ✓ 1m34s              (empty when busy)

Hook events are edge-triggered, so a detached ticker keeps the elapsed timer
and the token counter moving in the gaps between them.

Usage:
    agent-statusbar.py --agent codex|claude    hook handler, JSON on stdin
    agent-statusbar.py --tick SESSION_ID       ticker daemon for one session
    agent-statusbar.py --clear                 blank every segment
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

# realpath, not abspath: ~/.codex/statusbar/codex-statusbar.py is a symlink to
# this file so that Codex sessions started before the move keep working, and
# the ticker has to respawn from the real location.
SELF = os.path.realpath(__file__)
HERE = os.path.dirname(SELF)
STATE_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp").rstrip("/"), "agent-statusbar")

# Every variable this script owns. Listed so a session can clear all of them in
# one write instead of flickering through a half-cleared bar.
VARS = ("agentModel", "agentCtx", "agentLimits", "agentCost", "agentBusy", "agentIdle")

# Claude caches its rate limits in ~/.claude.json but refreshes them rarely, so
# anything older than this is hidden rather than shown as if it were current.
CLAUDE_LIMIT_MAX_AGE = 2 * 60 * 60

GLYPH = {"claude": "✳", "codex": "◈", "agy": "", "grok": "𝕏"}  # fa-google, double-struck X

# Nerd Font (FontAwesome 4 range), all verified present in
# JetBrainsMonoNerdFont-Regular, which is what the status bar renders with.
CLOCK = ""  # fa-clock, rolling window
WINDOW_GLYPH = {"5h": CLOCK, "7d": ""}  # fa-calendar
COST_SESSION = ""  # fa-money
COST_LIFETIME = ""  # fa-line-chart

TICK_SECONDS = 1.0
TOKEN_REFRESH_TICKS = 4
TICKER_MAX_LIFETIME = 6 * 60 * 60


# --------------------------------------------------------------------- tty ---


def resolve_tty():
    """Find the terminal the agent is drawing on.

    Hooks are spawned with stdin bound to the event payload, so ttyname(0) is
    useless. /dev/tty works whenever the hook keeps the agent's controlling
    terminal; if it does not, walk the parent chain and take the first tty ps
    reports.
    """
    try:
        fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY)
    except OSError:
        pass
    else:
        try:
            return os.ttyname(fd)
        except OSError:
            return "/dev/tty"
        finally:
            os.close(fd)

    pid = os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        try:
            fields = subprocess.run(
                ["ps", "-o", "tty=,ppid=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=2,
            ).stdout.split()
        except (OSError, subprocess.SubprocessError):
            break
        if len(fields) < 2:
            break
        name, parent = fields[0], fields[1]
        if name not in ("??", "-"):
            return "/dev/" + name
        try:
            pid = int(parent)
        except ValueError:
            break
    return None


def emit(tty, values):
    """Write user variables as one OSC burst.

    One write syscall for the whole burst: the agent is painting the same tty,
    and a single short write will not be torn mid escape sequence.
    """
    if not tty:
        return
    chunks = []
    for name, value in values.items():
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        chunks.append("\033]1337;SetUserVar={}={}\a".format(name, encoded))
    try:
        fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return
    try:
        os.write(fd, "".join(chunks).encode("ascii"))
    except OSError:
        pass
    finally:
        os.close(fd)


# ------------------------------------------------------------------- state ---


def state_path(session_id):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", session_id or "unknown")
    return os.path.join(STATE_DIR, safe + ".json")


def load_state(session_id):
    try:
        with open(state_path(session_id)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_state(session_id, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    path = state_path(session_id)
    tmp = "{}.{}.tmp".format(path, os.getpid())
    with open(tmp, "w") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


# ------------------------------------------------------------------ render ---


def human_duration(seconds):
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "{}s".format(seconds)
    if seconds < 3600:
        return "{}m{:02d}s".format(seconds // 60, seconds % 60)
    return "{}h{:02d}m".format(seconds // 3600, (seconds % 3600) // 60)


def human_tokens(count):
    if count >= 1_000_000:
        return "{:.1f}M".format(count / 1_000_000)
    if count >= 1_000:
        return "{:.0f}k".format(count / 1_000)
    return str(count)


def tail_text(path, size=262_144):
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            total = handle.tell()
            handle.seek(max(0, total - size))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def usage_codex(blob):
    """Codex rollouts carry explicit token_count events."""
    windows = re.findall(r'"model_context_window":\s*(\d+)', blob)
    window = int(windows[-1]) if windows else 0

    def last(key):
        found = re.findall(r'"{}":\s*(\{{[^}}]*\}})'.format(key), blob)
        if not found:
            return {}
        try:
            return json.loads(found[-1])
        except ValueError:
            return {}

    total = last("total_token_usage")
    # total_token_usage is cumulative across the session and would climb past
    # the window; the newest request is what actually occupies context.
    recent = last("last_token_usage") or total
    context = int(recent.get("input_tokens", 0)) + int(recent.get("output_tokens", 0))
    return (context, window, int(total.get("total_tokens", 0)), "")


def usage_claude(blob):
    """Claude transcripts carry per-message usage; the newest real one wins."""
    lines = blob.split("\n")[1:]  # first line is probably a partial record
    model = ""
    for line in reversed(lines):
        line = line.strip()
        if not line or '"usage"' not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        usage = message.get("usage") or {}
        context = (
            int(usage.get("input_tokens", 0))
            + int(usage.get("cache_read_input_tokens", 0))
            + int(usage.get("cache_creation_input_tokens", 0))
            + int(usage.get("output_tokens", 0))
        )
        if context <= 0:
            continue  # synthetic entries report zeroes
        model = str(message.get("model") or "")
        window = claude_window(model, context)
        label = pretty_claude_model(model)
        if window >= 1_000_000 and "1m" not in label:
            label += " · 1m"
        return (context, window, 0, label)
    return (0, 0, 0, model)


_SETTINGS_MODEL = None


def claude_settings_model():
    """The configured model string, e.g. "opus[1m]". Read once per process."""
    global _SETTINGS_MODEL
    if _SETTINGS_MODEL is None:
        _SETTINGS_MODEL = ""
        try:
            with open(os.path.expanduser("~/.claude/settings.json")) as handle:
                _SETTINGS_MODEL = str(json.load(handle).get("model") or "")
        except (OSError, ValueError):
            pass
    return _SETTINGS_MODEL


def claude_window(model_id, context=0):
    """Claude publishes the window nowhere, so infer it.

    Transcript model ids drop the [1m] suffix even on 1M sessions, so fall back
    to the configured model, then to the observed context: anything past 200k
    could only be running on the larger window.
    """
    if "1m" in (model_id or "").lower():
        return 1_000_000
    if "1m" in claude_settings_model().lower():
        return 1_000_000
    if context > 200_000:
        return 1_000_000
    return 200_000


def pretty_claude_model(model_id):
    name = re.sub(r"^claude-", "", model_id or "")
    name = re.sub(r"-\d{8}$", "", name)  # drop the date stamp
    match = re.match(r"(.*?)[\[\-]1m\]?$", name)
    if match:
        return match.group(1).rstrip("-") + " · 1m"
    return name


def head_text(path, size=65_536):
    try:
        with open(path, "rb") as handle:
            return handle.read(size).decode("utf-8", "replace")
    except OSError:
        return ""


def usage_grok(blob):
    """grok stamps modelId and a running totalTokens into each session update.

    It never publishes a context window, so the window stays 0 and the bar
    shows a bare token count rather than a percentage of a guessed limit.
    """
    totals = re.findall(r'"totalTokens":\s*(\d+)', blob)
    models = re.findall(r'"modelId":\s*"([^"]+)"', blob)
    context = int(totals[-1]) if totals else 0
    return (context, 0, context, models[-1] if models else "")


def grok_transcript(state):
    """grok stores updates under ~/.grok/sessions/<urlencoded cwd>/<id>/."""
    cwd, session_id = state.get("cwd"), state.get("session_id")
    if not cwd or not session_id:
        return None
    path = os.path.expanduser("~/.grok/sessions/{}/{}/updates.jsonl".format(
        urllib.parse.quote(cwd, safe=""), session_id))
    return path if os.path.exists(path) else None


def read_usage(state):
    if state.get("agent") == "grok" and not state.get("transcript_path"):
        found = grok_transcript(state)
        if found:
            state["transcript_path"] = found
    blob = tail_text(state.get("transcript_path"))
    if not blob:
        return (0, 0, 0, "")
    agent = state.get("agent")
    if agent == "claude":
        return usage_claude(blob)
    if agent == "grok":
        result = usage_grok(blob)
        if not result[3]:
            # modelId is stamped on the first message only.
            models = re.findall(r'"modelId":\s*"([^"]+)"',
                                head_text(state.get("transcript_path")))
            if models:
                result = (result[0], result[1], result[2], models[0])
        return result
    return usage_codex(blob)


# ------------------------------------------------------------------ limits ---


def window_label(minutes):
    if minutes <= 360:
        return "5h"
    if minutes >= 10080:
        return "7d"
    return "{}h".format(int(round(minutes / 60)))


def limits_codex(state):
    """Codex stamps a rate_limits snapshot into the rollout every turn."""
    blob = tail_text(state.get("transcript_path"))
    found = re.findall(r'"rate_limits":\s*(\{.*?"plan_type")', blob)
    if not found:
        return []
    try:
        snapshot = json.loads(found[-1].rsplit(',', 1)[0] + "}")
    except ValueError:
        return []
    windows = []
    for key in ("secondary", "primary"):
        entry = snapshot.get(key)
        if not isinstance(entry, dict):
            continue
        minutes = entry.get("window_minutes")
        used = entry.get("used_percent")
        if minutes is None or used is None:
            continue
        windows.append([window_label(minutes), max(0, 100 - float(used))])
    # 5h before weekly regardless of which slot each landed in.
    windows.sort(key=lambda w: 0 if w[0] == "5h" else 1)
    return windows


def limits_claude(state):
    """Claude's cache is only trustworthy while it is fresh; see the constant."""
    try:
        with open(os.path.expanduser("~/.claude.json")) as handle:
            cache = json.load(handle).get("cachedUsageUtilization") or {}
    except (OSError, ValueError):
        return []
    fetched = cache.get("fetchedAtMs") or 0
    if time.time() - fetched / 1000.0 > CLAUDE_LIMIT_MAX_AGE:
        return []
    utilization = cache.get("utilization") or {}
    windows = []
    for key, label in (("five_hour", "5h"), ("seven_day", "wk")):
        entry = utilization.get(key)
        if isinstance(entry, dict) and entry.get("utilization") is not None:
            windows.append([label, max(0, 100 - float(entry["utilization"]))])
    return windows


def read_limits(state):
    try:
        if state.get("agent") == "claude":
            return limits_claude(state)
        return limits_codex(state)
    except Exception:
        return []


# -------------------------------------------------------------------- cost ---

_PRICING = None


def claude_pricing():
    """Borrow the price table from ~/.claude/lifetime-cost.py.

    Importing it keeps a single source of truth for per-MTok rates instead of a
    second copy that silently drifts.
    """
    global _PRICING
    if _PRICING is None:
        _PRICING = (None, None)
        try:
            import importlib.util

            path = os.path.expanduser("~/.claude/lifetime-cost.py")
            spec = importlib.util.spec_from_file_location("lifetime_cost", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _PRICING = (module.price_for, module.fmt)
        except Exception:
            pass
    return _PRICING


def claude_session_cost(state):
    """Price this session's transcript, reading only what is new each time.

    Transcripts run to megabytes and this refreshes on a timer, so the byte
    offset and running total are carried in the state file.
    """
    price_for, _ = claude_pricing()
    path = state.get("transcript_path")
    if not price_for or not path:
        return state.get("cost_session", 0.0)
    try:
        size = os.path.getsize(path)
    except OSError:
        return state.get("cost_session", 0.0)

    offset = state.get("cost_offset", 0)
    if size < offset:  # transcript rotated or truncated
        offset = 0
        state["cost_session"] = 0.0
    if size == offset:
        return state.get("cost_session", 0.0)

    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            chunk = handle.read()
    except OSError:
        return state.get("cost_session", 0.0)

    cut = chunk.rfind(b"\n")
    if cut < 0:
        return state.get("cost_session", 0.0)  # no complete line yet

    total = state.get("cost_session", 0.0)
    for line in chunk[:cut].decode("utf-8", "replace").split("\n"):
        line = line.strip()
        if not line or '"usage"' not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        rate_in, rate_out = price_for(message.get("model"))
        total += (
            (usage.get("input_tokens") or 0) * rate_in
            + (usage.get("cache_creation_input_tokens") or 0) * rate_in * 1.25
            + (usage.get("cache_read_input_tokens") or 0) * rate_in * 0.10
            + (usage.get("output_tokens") or 0) * rate_out
        ) / 1_000_000

    state["cost_offset"] = offset + cut + 1
    state["cost_session"] = total
    return total


def claude_lifetime_cost():
    """Reuse the figure the status line already keeps warm."""
    try:
        with open(os.path.expanduser("~/.claude/.lifetime-cost")) as handle:
            return handle.read().strip()
    except OSError:
        return ""


def read_cost(state):
    """Returns a display string. Codex is subscription priced, so nothing."""
    if state.get("agent") != "claude":
        return ""
    _, fmt = claude_pricing()
    session = claude_session_cost(state)
    if not fmt:
        return ""
    parts = ["{} {}".format(COST_SESSION, fmt(session))]
    lifetime = claude_lifetime_cost()
    if lifetime:
        parts.append("{} {}".format(COST_LIFETIME, lifetime))
    return "  ".join(parts)


def render(state):
    now = time.time()
    values = dict.fromkeys(VARS, "")

    model = state.get("model") or ""
    effort = state.get("effort") or ""
    if model:
        label = model
        if effort and effort not in ("medium", "default"):
            label = "{} · {}".format(model, effort)
        values["agentModel"] = "{} {}".format(GLYPH.get(state.get("agent"), "◈"), label)

    usage = state.get("usage") or (0, 0, 0)
    context, window, total = usage[0], usage[1], usage[2]
    if window and context:
        pct = min(999, round(100 * context / window))
        values["agentCtx"] = "◔ {}% · {}/{}".format(pct, human_tokens(context), human_tokens(window))
    elif total:
        values["agentCtx"] = "◔ {}".format(human_tokens(total))

    limits = state.get("limits") or []
    if limits:
        values["agentLimits"] = "  ".join(
            "{} {} {:.0f}%".format(WINDOW_GLYPH.get(label, CLOCK), label, pct)
            for label, pct in limits
        )

    if state.get("cost"):
        values["agentCost"] = state["cost"]

    if state.get("busy"):
        since = state.get("busy_since") or now
        what = state.get("activity") or "thinking"
        values["agentBusy"] = "◍ {} · {}".format(what, human_duration(now - since))
    else:
        last = state.get("last_turn_seconds")
        values["agentIdle"] = "✓ {}".format(human_duration(last)) if last else "✓ ready"

    return values


# ------------------------------------------------------------------- hooks ---

# Events that mean "the agent is working again". Tool calls are handled apart
# because the tool name is worth showing.
BUSY_EVENTS = {
    "UserPromptSubmit": "thinking",
    "PostToolUse": "thinking",
    "PreCompact": "compacting",
    "PostCompact": "thinking",
    "SubagentStart": "subagent",
}

IDLE_EVENTS = {"Stop", "SubagentStop"}

TOOL_NAMES = {
    "shell": "shell",
    "bash": "shell",
    "Bash": "shell",
    "local_shell": "shell",
    "apply_patch": "editing",
    "edit_file": "editing",
    "Edit": "editing",
    "Write": "writing",
    "read_file": "reading",
    "Read": "reading",
    "Grep": "grepping",
    "Glob": "globbing",
    "update_plan": "planning",
    "TodoWrite": "planning",
    "web_search": "searching",
    "WebSearch": "searching",
    "WebFetch": "fetching",
    "Task": "subagent",
    "Agent": "subagent",
    "view_image": "looking",
    "run_terminal_command": "shell",
    "search_replace": "editing",
    "list_dir": "listing",
    "spawn_subagent": "subagent",
    "todo_write": "planning",
    "create_file": "writing",
}


def friendly_tool(name):
    if not name:
        return "working"
    name = str(name)
    if name in TOOL_NAMES:
        return TOOL_NAMES[name]
    if name.startswith("mcp__"):
        parts = name.split("__")
        return parts[1][:16] if len(parts) > 1 else "mcp"
    if "__" in name:
        name = name.split("__", 1)[0]
    return name[:16]


def codex_effort():
    """Codex reasoning effort is config, not payload."""
    home = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
    try:
        with open(os.path.join(home, "config.toml")) as handle:
            for line in handle:
                match = re.match(r'\s*model_reasoning_effort\s*=\s*"([^"]+)"', line)
                if match:
                    return match.group(1)
    except OSError:
        pass
    return ""


def handle_hook(agent):
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0

    event = payload.get("hook_event_name") or ""
    session_id = payload.get("session_id") or "unknown"
    state = load_state(session_id)
    now = time.time()

    state["agent"] = agent
    state["session_id"] = session_id
    state["tty"] = state.get("tty") or resolve_tty()
    for key in ("cwd", "transcript_path", "permission_mode"):
        if payload.get(key):
            state[key] = payload[key]
    if payload.get("model"):
        state["model"] = payload["model"]
    if agent == "codex":
        state.setdefault("effort", codex_effort())
    state["updated"] = now

    if event == "SessionEnd":
        emit(state.get("tty"), dict.fromkeys(VARS, ""))
        try:
            os.remove(state_path(session_id))
        except OSError:
            pass
        return 0

    if event == "PreToolUse":
        if not state.get("busy"):
            state["busy_since"] = now
        state["busy"] = True
        state["activity"] = friendly_tool(payload.get("tool_name"))
    elif event in IDLE_EVENTS:
        if state.get("busy") and state.get("busy_since"):
            state["last_turn_seconds"] = now - state["busy_since"]
        state["busy"] = False
        state.pop("busy_since", None)
        state["activity"] = ""
    elif event == "SessionStart":
        state["busy"] = False
        state.pop("busy_since", None)
        state.pop("last_turn_seconds", None)
    elif event in BUSY_EVENTS:
        if not state.get("busy"):
            state["busy_since"] = now
        state["busy"] = True
        state["activity"] = BUSY_EVENTS[event]

    usage = read_usage(state)
    state["usage"] = list(usage[:3])
    # Claude never sends the model in a hook payload; the transcript has it.
    if usage[3] and not payload.get("model"):
        state["model"] = usage[3]
    state["limits"] = read_limits(state)
    state["cost"] = read_cost(state)  # also advances the incremental cost cursor

    save_state(session_id, state)
    emit(state.get("tty"), render(state))
    ensure_ticker(session_id, state)
    return 0


def ensure_ticker(session_id, state):
    pid = state.get("ticker_pid")
    if pid and process_alive(int(pid)):
        return
    try:
        child = subprocess.Popen(
            [sys.executable, SELF, "--tick", session_id],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return
    state["ticker_pid"] = child.pid
    save_state(session_id, state)


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# ------------------------------------------------------------------ ticker ---


def run_ticker(session_id):
    started = time.time()
    ticks = 0
    last_sent = {}

    while time.time() - started < TICKER_MAX_LIFETIME:
        state = load_state(session_id)
        if not state:
            return 0
        if state.get("ticker_pid") and int(state["ticker_pid"]) != os.getpid():
            return 0  # a newer ticker took over

        ticks += 1
        if ticks % TOKEN_REFRESH_TICKS == 0:
            usage = read_usage(state)
            changed = False
            if list(usage[:3]) != state.get("usage"):
                state["usage"] = list(usage[:3])
                changed = True
            if usage[3] and usage[3] != state.get("model"):
                state["model"] = usage[3]
                changed = True
            limits = read_limits(state)
            if limits != state.get("limits"):
                state["limits"] = limits
                changed = True
            before = state.get("cost_offset", 0)
            cost = read_cost(state)
            if cost != state.get("cost") or state.get("cost_offset", 0) != before:
                state["cost"] = cost
                changed = True
            if changed:
                save_state(session_id, state)

        values = render(state)
        # Push only what moved. Every SetUserVar repaints the bar, and an idle
        # session would otherwise redraw once a second forever.
        delta = {k: v for k, v in values.items() if last_sent.get(k) != v}
        if delta:
            emit(state.get("tty"), delta)
            last_sent = values

        time.sleep(TICK_SECONDS)

    return 0


# --------------------------------------------------------------- statusline ---
#
# agy (Antigravity) has no public lifecycle hooks outside plugins, but it does
# have a settings.json `statusLine` command that is handed a JSON payload. Its
# schema is undocumented, so this digs for the fields by name and records the
# first payload it sees so the mapping can be tightened against reality.


def deep_find(node, names, depth=0):
    """First value in the payload whose key matches, searched breadth-ish."""
    if depth > 6 or not isinstance(node, (dict, list)):
        return None
    if isinstance(node, dict):
        for name in names:
            if name in node and node[name] not in (None, "", {}, []):
                return node[name]
        for value in node.values():
            found = deep_find(value, names, depth + 1)
            if found is not None:
                return found
    else:
        for value in node:
            found = deep_find(value, names, depth + 1)
            if found is not None:
                return found
    return None


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def handle_statusline(agent):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        payload = {}

    # Keep the first payload so the field mapping can be corrected against a
    # real one instead of guessed at twice.
    if isinstance(payload, dict) and payload:
        os.makedirs(STATE_DIR, exist_ok=True)
        sample = os.path.join(STATE_DIR, "statusline-sample-{}.json".format(agent))
        if not os.path.exists(sample):
            try:
                with open(sample, "w") as handle:
                    handle.write(raw)
            except OSError:
                pass

    session_id = str(
        deep_find(payload, ["session_id", "sessionId", "conversation_id",
                            "conversationId", "cascade_id", "id"]) or "agy"
    )
    state = load_state(session_id)
    state["agent"] = agent
    state["session_id"] = session_id
    state["tty"] = state.get("tty") or resolve_tty()

    model = deep_find(payload, ["display_name", "displayName", "model_name",
                                "modelName", "model", "agent"])
    if isinstance(model, dict):
        model = model.get("display_name") or model.get("displayName") or model.get("name")
    if model:
        state["model"] = str(model)

    cwd = deep_find(payload, ["cwd", "workingDirectory", "working_directory", "workspace"])
    if isinstance(cwd, str):
        state["cwd"] = cwd

    used = as_int(deep_find(payload, ["context_used", "contextUsed", "used_tokens",
                                      "usedTokens", "total_tokens", "totalTokens",
                                      "input_tokens", "tokens"]))
    window = as_int(deep_find(payload, ["context_window", "contextWindow", "max_tokens",
                                        "maxTokens", "window", "limit"]))
    if used or window:
        state["usage"] = [used, window, used]

    # No lifecycle signal here, so never claim a busy timer that is not real.
    state.setdefault("busy", False)
    state["updated"] = time.time()
    save_state(session_id, state)

    values = render(state)
    emit(state.get("tty"), values)

    # Stdout becomes agy's own status line. Plain text: it is not known whether
    # agy passes ANSI through, and a garbled line is worse than a plain one.
    line = " ".join(v for v in (values["agentModel"], values["agentCtx"]) if v)
    sys.stdout.write(line)
    return 0


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["--statusline"]:
        return handle_statusline(argv[1] if len(argv) >= 2 else "agy")
    if argv[:1] == ["--tick"] and len(argv) >= 2:
        return run_ticker(argv[1])
    if argv[:1] == ["--clear"]:
        emit(resolve_tty(), dict.fromkeys(VARS, ""))
        return 0
    if argv[:1] == ["--agent"] and len(argv) >= 2:
        return handle_hook(argv[1])
    return handle_hook("codex")


if __name__ == "__main__":
    sys.exit(main())
