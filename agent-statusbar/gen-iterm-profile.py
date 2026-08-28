#!/usr/bin/env python3
"""Generate the iTerm2 dynamic profiles that carry the agent status bar.

One profile per agent, because each agent has its own identity:

    Sky     Codex    sky blue, matching ~/.codex/themes/sky.tmTheme
    Google  agy      Google brand blue/red/yellow/green on grey 900
    Claude  Claude   terracotta, matching ~/.config/oh-my-posh/claude-minimal.omp.json

Both read the same four user variables (agentModel, agentCtx, agentBusy,
agentIdle), so ~/.config/agent-statusbar/agent-statusbar.py stays
agent-agnostic and only the colours differ. Rerun after editing:

    python3 ~/.config/agent-statusbar/gen-iterm-profile.py

iTerm watches the DynamicProfiles directory and reloads within a second, so no
restart is needed.
"""

import json
import os

FONT = "JetBrainsMonoNF-Regular 12"

# Each theme names a colour per role rather than per palette entry, so the
# layout below is written once and both profiles fall out of it.
THEMES = {
    "Sky": {
        "guid": "codex-sky-statusbar",
        "bar_bg": "#08131F",
        "bar_text": "#A8D8FF",
        "separator": "#16324A",
        "model": ("#08131F", "#7CC4FF"),
        "ctx": ("#EAF6FF", "#1D5F94"),
        "limits": ("#EAF6FF", "#5F87A6"),
        "cost": ("#08131F", "#57D9E3"),
        "busy": ("#08131F", "#F5C77E"),
        "idle": ("#08131F", "#7FE3C4"),
        "cwd": ("#A8D8FF", "#16324A"),
        "git": ("#EAF6FF", "#2F7FBF"),
        "cpu": ("#57D9E3", "#08131F"),
        "mem": ("#7FE3C4", "#08131F"),
        "clock": ("#EAF6FF", "#16324A"),
    },
    # xAI is strictly monochrome, so this is a grey ramp on true black with
    # white as the only accent, rather than inventing a brand colour.
    "Grok": {
        "guid": "grok-xai-statusbar",
        "bar_bg": "#000000",
        "bar_text": "#D4D4D4",
        "separator": "#262626",
        "model": ("#000000", "#FFFFFF"),
        "ctx": ("#D4D4D4", "#1A1A1A"),
        "limits": ("#000000", "#8A8A8A"),
        "cost": ("#000000", "#5C5C5C"),
        "busy": ("#000000", "#B4B4B4"),
        "idle": ("#000000", "#6E6E6E"),
        "cwd": ("#8A8A8A", "#000000"),
        "git": ("#000000", "#D4D4D4"),
        "cpu": ("#FFFFFF", "#000000"),
        "mem": ("#8A8A8A", "#000000"),
        "clock": ("#D4D4D4", "#1A1A1A"),
    },
    # Google brand palette: blue 500, red 500, yellow 500, green 500 on the
    # grey 900 surface Google uses for dark UI.
    "Google": {
        "guid": "agy-google-statusbar",
        "bar_bg": "#202124",
        "bar_text": "#E8EAED",
        "separator": "#3C4043",
        "model": ("#FFFFFF", "#4285F4"),
        "ctx": ("#E8EAED", "#3C4043"),
        "limits": ("#202124", "#FBBC04"),
        "cost": ("#202124", "#34A853"),
        "busy": ("#FFFFFF", "#EA4335"),
        "idle": ("#202124", "#34A853"),
        "cwd": ("#9AA0A6", "#202124"),
        "git": ("#FFFFFF", "#1A73E8"),
        "cpu": ("#4285F4", "#202124"),
        "mem": ("#34A853", "#202124"),
        "clock": ("#E8EAED", "#3C4043"),
    },
    "Claude": {
        "guid": "claude-terracotta-statusbar",
        "bar_bg": "#1F1F1E",
        "bar_text": "#E8DCC4",
        "separator": "#3D3D3A",
        "model": ("#1F1F1E", "#D97757"),
        "ctx": ("#E8DCC4", "#3D3D3A"),
        "limits": ("#F5F0E6", "#6A8CAF"),
        "cost": ("#1F1F1E", "#E8DCC4"),
        "busy": ("#F5F0E6", "#A24E5A"),
        "idle": ("#1F1F1E", "#8BA888"),
        "cwd": ("#8C8A82", "#1F1F1E"),
        "git": ("#F5F0E6", "#BF5B3F"),
        "cpu": ("#8BA888", "#1F1F1E"),
        "mem": ("#6A8CAF", "#1F1F1E"),
        "clock": ("#E8DCC4", "#3D3D3A"),
    },
}


def color(hex_value, alpha=1.0):
    raw = hex_value.lstrip("#")
    red, green, blue = (int(raw[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return {
        "Red Component": red,
        "Green Component": green,
        "Blue Component": blue,
        "Alpha Component": alpha,
        "Color Space": "sRGB",
    }


def advanced(theme):
    return {
        "background color": color(theme["bar_bg"]),
        "default text color": color(theme["bar_text"]),
        "separator color 2": color(theme["separator"]),
        "font": FONT,
        "algorithm": 1,
        "auto-rainbow style": 0,
        # Agent segments are empty when no agent is running, and the busy/idle
        # pair is mutually exclusive. Drop the blanks instead of leaving empty
        # slabs in the bar.
        "remove empty components": True,
    }


def component(theme, cls, knobs, role=None, priority=5.0):
    knobs = dict(knobs)
    if role:
        fg, bg = theme[role]
        knobs["shared text color"] = color(fg)
        knobs["shared background color"] = color(bg)
    knobs.setdefault("base: priority", priority)
    knobs.setdefault("base: compression resistance", 1)
    return {
        "class": cls,
        "configuration": {
            "knobs": knobs,
            "layout advanced configuration dictionary value": advanced(theme),
        },
    }


def interpolated(theme, var, role, priority=5.0):
    expression = "\\(user.{})".format(var)
    return component(
        theme,
        "iTermStatusBarSwiftyStringComponent",
        {
            # iTerm reads whichever of these it knows; the others are inert.
            # Written three ways because the knob key for this component is not
            # documented and differs across iTerm versions.
            "expression": expression,
            "text": expression,
            "format": expression,
            "shared font": FONT,
            "minwidth": 0,
        },
        role=role,
        priority=priority,
    )


def components(theme):
    return [
        interpolated(theme, "agentModel", "model", priority=12),
        interpolated(theme, "agentCtx", "ctx", priority=10),
        interpolated(theme, "agentBusy", "busy", priority=12),
        interpolated(theme, "agentIdle", "idle", priority=8),
        component(
            theme,
            "iTermStatusBarWorkingDirectoryComponent",
            {"path": "path", "shared font": FONT, "minwidth": 0},
            role="cwd",
            priority=7,
        ),
        component(
            theme,
            "iTermStatusBarGitComponent",
            {
                "iTermStatusBarGitComponentPollingIntervalKey": 2.0,
                "shared font": FONT,
                "minwidth": 0,
            },
            role="git",
            priority=9,
        ),
        component(
            theme,
            "iTermStatusBarSpringComponent",
            {"iTermStatusBarSpringComponentSpringConstantKey": 0.01},
        ),
        # Budget cluster sits right of the spring: it is reference material, not
        # something to track turn by turn like the busy timer.
        interpolated(theme, "agentLimits", "limits", priority=11),
        interpolated(theme, "agentCost", "cost", priority=11),
        component(theme, "iTermStatusBarCPUUtilizationComponent", {}, role="cpu", priority=4),
        component(theme, "iTermStatusBarMemoryUtilizationComponent", {}, role="mem", priority=4),
        component(
            theme,
            "iTermStatusBarClockComponent",
            {
                "format": "h:mm",
                "localize": 1,
                "ssh_tz": 1,
                "ssh_offset": 1,
                "shared font": FONT,
                "minwidth": 0,
            },
            role="clock",
            priority=6,
        ),
    ]


def profile(name, theme):
    return {
        "Name": name,
        # Stable guid: iTerm updates the profile in place on regeneration.
        "Guid": theme["guid"],
        # Everything else (font, colours, keys) comes from Default, so
        # switching in and out is invisible apart from the bar.
        "Dynamic Profile Parent Name": "Default",
        "Show Status Bar": True,
        "Status Bar Layout": {
            "components": components(theme),
            "advanced configuration": advanced(theme),
        },
    }


def main():
    dest = os.path.expanduser(
        "~/Library/Application Support/iTerm2/DynamicProfiles/agent-statusbar.json"
    )
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    payload = {"Profiles": [profile(name, theme) for name, theme in THEMES.items()]}
    with open(dest, "w") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")

    # The single-profile file this replaced.
    legacy = os.path.expanduser(
        "~/Library/Application Support/iTerm2/DynamicProfiles/codex-sky.json"
    )
    if os.path.exists(legacy):
        os.remove(legacy)
        print("removed legacy", legacy)

    print("wrote {} ({} bytes)".format(dest, os.path.getsize(dest)))
    for name in THEMES:
        print("  profile:", name)


if __name__ == "__main__":
    main()
