#!/usr/bin/env python3
"""Boot splash: a cinematic "YANNELLI" title card on the alternate screen.

Sequence: a point of light ignites and stars streak outward (warp), every
letter pixel flies in as a glowing particle behind a scan beam (assembly),
the word ignites with a flash, shockwave rings, camera shake and a lens
streak (ignition), then holds with an iridescent gradient, neon rim, floor
reflection, rising embers and the odd micro-glitch until the shell is ready.
The outro dissolves the word into particles sucked into a collapsing core.

Runs in the background while the rest of the shell initialises, then exits on
SIGUSR1 once it has been on screen for at least MIN_SECONDS. Everything is
drawn into a half-block pixel canvas (two pixel rows per terminal row) and
written straight to the controlling tty, so shell startup output underneath is
never disturbed: it lands on the normal screen, which is restored on exit.

The progress bar is paced by YANNELLI_BOOT_EXPECTED, the rolling average of
this shell's own measured startup time, floored at MIN_SECONDS.

The scene is deterministic (no RNG), so the show itself looks the same twice.
The two Clawds are the exception: they draw a fresh choreography seed every
boot (YANNELLI_BOOT_SEED pins it for testing) and act independently, so what
they get up to differs from startup to startup.

Signals:
    SIGUSR1   finish gracefully (plays the outro, honouring MIN_SECONDS)
    SIGTERM   restore the terminal immediately and quit

Keys: spacebar pauses the show (the scene freezes, the Clawds stay live), and
a fast double-space started while running skips it. While paused, the controls
shown in the badge apply: arrows herd them, j jump, d dance, z nap, space
resumes. Printable keys typed while unpaused are spilled to a file the shell
hook loads into the first prompt via print -z, so typing ahead a command during
boot still works (macOS forbids TIOCSTI, so the tty input queue itself cannot
be refilled).

Mouse (SGR reporting, only where the terminal is known to speak it): the
Clawds watch the pointer wherever it goes, and a faint glow trails it.
Clicking one gets you a delighted hop, clicking anywhere else throws sparks.
While paused the pair also walk after the pointer, and a click drops a treat
that falls to the floor for them to race over, scored in the bottom corners.
Reports are stripped from the input stream before any key handling, so a
motion flood can never reach the spill or trip the pause.

`splash.py --bench` renders the full timeline headless and prints frame times.
"""

import colorsys
import fcntl
import math
import os
import select
import signal
import struct
import sys
import termios
import time

MIN_SECONDS = 3.0
MAX_SECONDS = 12.0  # hard stop, so a lost SIGUSR1 can never wedge a shell
FPS = 30.0
OUTRO_SECONDS = 0.70
DOUBLE_SPACE_SECONDS = 0.35

SCAN_START, SCAN_END = 0.75, 1.70  # assembly window: scan beam sweep
IGNITE = 1.78                      # flash / rings / shake / sparks

# SGR reports (1006) plus any-motion tracking (1003): the pointer has to be
# followed while no button is down, which the button-only modes never report.
MOUSE_ON = "\033[?1006h\033[?1003h"
MOUSE_OFF = "\033[?1000l\033[?1002l\033[?1003l\033[?1006l"
TREATS_MAX = 3
GRAVITY = 62.0

DEBUG = os.environ.get("YANNELLI_BOOT_DEBUG")


def dbg(msg):
    """Appends to $YANNELLI_BOOT_DEBUG when set; the tty is busy being art."""
    if DEBUG:
        try:
            with open(DEBUG, "a") as f:
                f.write("{:.3f} {}\n".format(time.time() % 1000, msg))
        except OSError:
            pass

# 12 rows tall, 9 columns wide. Only the six letters of YANNELLI are defined.
FONT = {
    "Y": ["##.....##", "##.....##", ".##...##.", ".##...##.", "..##.##..",
          "..#####..", "...###...", "...###...", "...###...", "...###...",
          "...###...", "...###..."],
    "A": ["...###...", "..##.##..", "..##.##..", ".##...##.", ".##...##.",
          ".#######.", ".#######.", "##.....##", "##.....##", "##.....##",
          "##.....##", "##.....##"],
    "N": ["##.....##", "###....##", "###....##", "####...##", "##.##..##",
          "##.##..##", "##..##.##", "##..##.##", "##...####", "##....###",
          "##....###", "##.....##"],
    "E": ["#########", "#########", "##.......", "##.......", "########.",
          "########.", "##.......", "##.......", "##.......", "##.......",
          "#########", "#########"],
    "L": ["##.......", "##.......", "##.......", "##.......", "##.......",
          "##.......", "##.......", "##.......", "##.......", "##.......",
          "#########", "#########"],
    "I": ["#########", "#########", "...###...", "...###...", "...###...",
          "...###...", "...###...", "...###...", "...###...", "...###...",
          "#########", "#########"],
}
WORD = "YANNELLI"
GLYPH_W, GLYPH_H = 9, 12

# 3x5 readout font, for the progress percentage only.
SMALL = {
    "0": ["###", "#.#", "#.#", "#.#", "###"],
    "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["###", "..#", "###", "#..", "###"],
    "3": ["###", "..#", "###", "..#", "###"],
    "4": ["#.#", "#.#", "###", "..#", "..#"],
    "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"],
    "7": ["###", "..#", "..#", "..#", "..#"],
    "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "###"],
    "%": ["#.#", "..#", ".#.", "#..", "#.#"],
    " ": ["...", "...", "...", "...", "..."],
}
SMALL_W, SMALL_H = 3, 5

# Clawd, modelled on the actual desk figure: a wide orange slab, two square
# black eyes set high and wide, stub arms poking out of the sides, four post
# legs. Drawn procedurally, so a pose is parameters (arm lift, leg frame,
# lean, gaze) instead of hand-drawn frames.
CLAWD_W = 15                      # arm tip to arm tip
CLAWD_BODY_W, CLAWD_BODY_H = 11, 8  # slab only, cols 2..12 of the sprite
CLAWD_INK = (232, 128, 86)
CLAWD_EYE = (30, 26, 24)
CLAWD_DARK = (112, 52, 36)
# Top-lit: crown brightest, underside darkest. This plus the offset dark
# extrusion and the contact shadow is what makes the sprite read as a solid.
CLAWD_SHADE_ROWS = (1.15, 1.06, 1.06, 1.0, 1.0, 0.9, 0.85, 0.8)
CLAWD_LEGS = {
    "stand": (3, 6, 8, 11),
    "walk_a": (2, 5, 9, 12),
    "walk_b": (4, 6, 8, 10),
    "tuck": (4, 6, 8, 10),
}
# Idle repertoire with weights (summing 100), rolled per activity slot.
CLAWD_ACTS = (("bounce", 20), ("jack", 12), ("shuffle", 15), ("gaze", 15),
              ("wave", 12), ("patrol", 12), ("nap", 8), ("flip", 6))


def pick_act(roll):
    acc = 0.0
    for name, weight in CLAWD_ACTS:
        acc += weight
        if roll * 100.0 < acc:
            return name
    return "gaze"


# ------------------------------------------------------------------ terminal --


class Terminal:
    def __init__(self):
        self.fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY)
        self.cols, self.rows = self._size()
        self.buf = []

    def _size(self):
        try:
            packed = fcntl.ioctl(self.fd, termios.TIOCGWINSZ, b"\0" * 8)
            rows, cols = struct.unpack("HHHH", packed)[:2]
            return (cols or 80, rows or 24)
        except OSError:
            return (80, 24)

    def write(self, text):
        self.buf.append(text)

    def flush(self):
        if not self.buf:
            return
        data = "".join(self.buf).encode("utf-8")
        self.buf = []
        try:
            while data:
                data = data[os.write(self.fd, data):]
        except OSError:
            pass

    def enter(self):
        # Alternate screen + hidden cursor. Startup chatter from the rest of
        # .zshrc goes to the normal screen and reappears intact on exit.
        self.write("\033[?1049h\033[?25l\033[2J")
        self.flush()

    def enable_mouse(self):
        """Turns on pointer reporting, but only where it is understood.

        Enabling is harmless in most terminals; a terminal that echoed the
        request back, or reported at us with nobody reading, would leave
        escape soup on the first prompt, so stay with the two we know.
        """
        if os.environ.get("TERM_PROGRAM") != "iTerm.app" \
                and "xterm" not in os.environ.get("TERM", ""):
            return False
        self.write(MOUSE_ON)
        self.flush()
        dbg("mouse reporting on")
        return True

    def disable_mouse(self):
        # Sent unconditionally on the way out: cheaper than remembering
        # whether it took, and a terminal left reporting would spray the
        # prompt with escapes for as long as the pointer keeps moving.
        self.write(MOUSE_OFF)
        self.flush()
        try:
            termios.tcdrain(self.fd)
        except (OSError, termios.error):
            pass

    def restore(self):
        # Repeat mouse-off after leaving the alternate screen because some
        # emulators restore private modes along with the normal screen.
        self.write(MOUSE_OFF + "\033[0m\033[?25h\033[?1049l" + MOUSE_OFF)
        self.flush()
        try:
            termios.tcdrain(self.fd)
        except (OSError, termios.error):
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


class Input:
    """Raw, non-blocking reads from the controlling tty.

    Only ICANON and ECHO are cleared (ISIG stays, so ctrl-C still works).
    Reading needs the tty's foreground process group: zsh forks background
    jobs into their own pgrp, where reads return EIO, so we join the
    foreground group ourselves (same session, so setpgid allows it).
    Printable keys we swallow while unpaused are spilled to a file the shell
    hook feeds into the first prompt with print -z, because macOS denies
    TIOCSTI and the tty queue cannot be repaired directly. If any of this
    fails the feature degrades to inert rather than breaking boot.
    """

    def __init__(self):
        self.fd = os.open("/dev/tty", os.O_RDONLY | os.O_NONBLOCK)
        # Join the launching shell's process group: our parent is the zsh
        # sourcing the plugin, and its group owns the tty whenever no
        # foreground command runs. The session leader is NOT it in real
        # terminals (iTerm shells sit under login(1), which leads the session
        # but never holds the tty), and sampling tcgetpgrp mid-fork is a
        # trap: it can briefly name our own fresh job group.
        self.shell_pg = os.getpgrp()
        joined = False
        try:
            target = os.getpgid(os.getppid())
            if target != os.getpgrp():
                os.setpgid(0, target)
            self.shell_pg = target
            joined = True
        except OSError as e:
            dbg("parent-group join failed: {!r}".format(e))
        if not joined:
            try:
                fg = os.tcgetpgrp(self.fd)
                if fg == os.getpgrp():
                    self.shell_pg = fg  # we already hold the tty
                elif fg > 0:
                    os.setpgid(0, fg)
                    self.shell_pg = fg
            except OSError as e:
                dbg("fg-group join failed: {!r}".format(e))
        self.old = termios.tcgetattr(self.fd)
        raw = termios.tcgetattr(self.fd)
        raw[3] &= ~(termios.ICANON | termios.ECHO)
        raw[6][termios.VMIN] = 0
        raw[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, raw)
        self.suspended = False
        dbg("input up: pid={} pgrp={} shell_pg={} fg={}".format(
            os.getpid(), os.getpgrp(), self.shell_pg, os.tcgetpgrp(self.fd)))

    def read(self):
        # Drained in big bites, several per frame: any-motion mouse reporting
        # can put hundreds of bytes in the queue between two frames, and a
        # backlog would make the pointer lag behind the actual cursor.
        chunks = []
        try:
            for _ in range(8):
                data = os.read(self.fd, 4096)
                if not data:
                    break
                chunks.append(data)
                if len(data) < 4096:
                    break
            self.suspended = False
            return b"".join(chunks)
        except BlockingIOError:
            self.suspended = False
            return b"".join(chunks)
        except OSError:
            # A foreground command of the booting shell owns the tty right
            # now (rc files run plenty). Wait it out. If that group is
            # already dead, zsh will not reclaim the tty until zle starts,
            # so hand it back to the shell's group ourselves; and if the
            # fork put us outside the shell's group, slip back in.
            self.suspended = True
            try:
                fg = os.tcgetpgrp(self.fd)
                alive = True
                try:
                    os.killpg(fg, 0)
                except (ProcessLookupError, PermissionError):
                    alive = False
                if not alive:
                    os.tcsetpgrp(self.fd, self.shell_pg)
                elif fg == self.shell_pg and os.getpgrp() != self.shell_pg:
                    os.setpgid(0, self.shell_pg)
            except OSError as e:
                dbg("rejoin failed: {!r}".format(e))
            return b"".join(chunks)

    def wait(self, seconds):
        if self.suspended:
            time.sleep(seconds)
            return
        try:
            select.select([self.fd], [], [], seconds)
        except (OSError, ValueError):
            time.sleep(seconds)

    def close(self):
        try:
            termios.tcsetattr(self.fd, termios.TCSANOW, self.old)
        except (OSError, termios.error):
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


# -------------------------------------------------------------------- canvas --


class Canvas:
    """RGB pixel grid, two pixel rows per terminal row, drawn with U+2580."""

    def __init__(self, cols, rows):
        self.w = cols
        self.h = rows * 2
        self.rows = rows
        self.clear()

    def clear(self):
        self.px = [[(0, 0, 0)] * self.w for _ in range(self.h)]

    def blend(self, x, y, color, alpha=1.0):
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        if alpha >= 1.0:
            self.px[y][x] = color
            return
        old = self.px[y][x]
        self.px[y][x] = (
            int(old[0] + (color[0] - old[0]) * alpha),
            int(old[1] + (color[1] - old[1]) * alpha),
            int(old[2] + (color[2] - old[2]) * alpha),
        )

    def add(self, x, y, color, gain=1.0):
        """Additive light, for glow that stacks instead of overwriting."""
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        old = self.px[y][x]
        self.px[y][x] = (
            min(255, old[0] + int(color[0] * gain)),
            min(255, old[1] + int(color[1] * gain)),
            min(255, old[2] + int(color[2] * gain)),
        )

    def emit(self, term):
        """Serialise the frame, batching runs that share both colours."""
        out = ["\033[H"]
        for row in range(self.rows):
            top = self.px[row * 2]
            bottom = self.px[row * 2 + 1]
            out.append("\033[{};1H".format(row + 1))
            run_fg = run_bg = None
            count = 0
            for x in range(self.w):
                fg, bg = top[x], bottom[x]
                if fg == run_fg and bg == run_bg:
                    count += 1
                    continue
                if count:
                    out.append("▀" * count)
                run_fg, run_bg, count = fg, bg, 1
                out.append("\033[38;2;{};{};{};48;2;{};{};{}m".format(
                    fg[0], fg[1], fg[2], bg[0], bg[1], bg[2]))
            if count:
                out.append("▀" * count)
        out.append("\033[0m")
        term.write("".join(out))
        term.flush()


# ------------------------------------------------------------------- helpers --


def hsv(hue, sat, val):
    r, g, b = colorsys.hsv_to_rgb(hue % 1.0, sat, max(0.0, min(1.0, val)))
    return (int(r * 255), int(g * 255), int(b * 255))


def arc_hue(v):
    """Ping-pong across the cyan..azure..periwinkle sky arc, never past blue.

    A full rainbow reads like 2015. Constraining the palette to one sky-blue
    arc keeps the whole card in a single, deliberate colour language; the only
    warm things on screen are the embers and the Clawds, on purpose.
    """
    v %= 2.0
    if v > 1.0:
        v = 2.0 - v
    return 0.485 + 0.175 * v


def ease_out_cubic(t):
    return 1 - (1 - t) ** 3


def clamp01(value):
    return 0.0 if value < 0 else (1.0 if value > 1 else value)


def tint(color, k):
    return (min(255, int(color[0] * k)), min(255, int(color[1] * k)),
            min(255, int(color[2] * k)))


def h01(i, salt=0):
    """Deterministic hash to [0, 1). Replaces RNG so every boot is identical.

    lowbias32 mixing: the previous multiply-xor scheme clustered around 0.45,
    which visibly bunched the starfield toward one side of the screen.
    """
    n = (i + 1 + salt * 0x9E3779B9) & 0xFFFFFFFF
    n = ((n ^ (n >> 16)) * 0x7FEB352D) & 0xFFFFFFFF
    n = ((n ^ (n >> 15)) * 0x846CA68B) & 0xFFFFFFFF
    n ^= n >> 16
    return n / 4294967296.0


def sprite(radius, step):
    """Precomputed soft radial glow: list of (dx, dy, gain) worth blitting."""
    pts = []
    for dy in range(-radius, radius + 1, step):
        for dx in range(-radius, radius + 1, step):
            d = math.sqrt(dx * dx + dy * dy)
            if d > radius:
                continue
            gain = (1.0 - d / radius) ** 2
            if gain > 0.03:
                pts.append((dx, dy, gain))
    return pts


# --------------------------------------------------------------------- stars --


class Stars:
    """Radial starfield: streaks out of the core during the warp, then settles
    into a twinkling field. One set of stars does both, so the transition is a
    deceleration rather than a cut."""

    def __init__(self, canvas, cx, cy, count):
        self.cx, self.cy = cx, cy
        self.items = []
        r_max = canvas.w * 0.75
        for i in range(count):
            angle = h01(i, 21) * math.tau
            radius = r_max * (0.22 + 0.78 * h01(i, 22) ** 0.7)
            depth = 0.3 + 0.7 * h01(i, 23)
            self.items.append((math.cos(angle), math.sin(angle), radius, depth, i))

    def draw(self, canvas, elapsed, alpha):
        if alpha <= 0.01:
            return
        settle = ease_out_cubic(clamp01((elapsed - 0.05) / 1.25))
        streak = 1.0 - settle
        for ca, sa, radius, depth, i in self.items:
            r = radius * (0.10 + 0.90 * settle)
            if streak > 0.02:
                # Warp: draw a short tail back toward the core.
                length = 2 + int(9 * streak * depth)
                for k in range(length):
                    rr = r - k * 1.7
                    if rr < 2:
                        break
                    gain = (1.0 - k / length) * (0.5 + 0.5 * depth) * alpha
                    canvas.add(int(self.cx + ca * rr), int(self.cy + sa * rr * 0.55),
                               (110, 150, 255), gain * 0.65)
                canvas.add(int(self.cx + ca * r), int(self.cy + sa * r * 0.55),
                           (235, 245, 255), (0.4 + 0.6 * depth) * alpha)
            else:
                drift = math.sin(elapsed * 0.4 + i) * depth * 1.5
                twinkle = 0.55 + 0.45 * math.sin(elapsed * 2.6 + i * 1.7)
                level = int(62 * depth * twinkle * alpha)
                canvas.add(int(self.cx + ca * r + drift), int(self.cy + sa * r * 0.55),
                           (level, int(level * 1.05), int(level * 1.35)))


# -------------------------------------------------------------------- splash --


class Splash:
    def __init__(self, term):
        self.term = term
        self.canvas = Canvas(term.cols, term.rows)

        # Widest layout that still fits, rather than a fixed guess that clips
        # the extrusion off the right edge on an 80 column window.
        self.gap, self.depth = 1, 1
        for gap, depth in ((2, 4), (2, 3), (1, 3), (1, 2), (1, 1), (0, 1)):
            if len(WORD) * GLYPH_W + (len(WORD) - 1) * gap + depth <= self.canvas.w:
                self.gap, self.depth = gap, depth
                break
        self.word_w = len(WORD) * GLYPH_W + (len(WORD) - 1) * self.gap

        # Vertical stack: word, reflection, bar, percentage. Drop pieces from
        # the bottom up on short windows instead of clipping them mid-glyph.
        refl_h = 6
        need_full = GLYPH_H + 1 + refl_h + 1 + 3 + 2 + SMALL_H
        need_barpct = GLYPH_H + 2 + 3 + 2 + SMALL_H
        need_bar = GLYPH_H + 2 + 3
        h = self.canvas.h
        self.show_refl = self.show_bar = self.show_pct = False
        if h >= need_full + 2:
            self.show_refl = self.show_bar = self.show_pct = True
            stack = need_full
        elif h >= need_barpct + 2:
            self.show_bar = self.show_pct = True
            stack = need_barpct
        elif h >= need_bar + 1:
            self.show_bar = True
            stack = need_bar
        else:
            stack = GLYPH_H
        self.refl_h = refl_h
        self.origin_x = max(0, (self.canvas.w - self.word_w - self.depth) // 2)
        self.origin_y = max(0, (h - stack) // 2)
        self.baseline = self.origin_y + GLYPH_H
        self.bar_y = self.baseline + (refl_h + 2 if self.show_refl else 2)
        self.pct_y = self.bar_y + 5
        self.cx = self.origin_x + self.word_w / 2.0
        self.cy = self.origin_y + GLYPH_H / 2.0
        # Ground plane the Clawds stand on and treats land on. The last
        # terminal row below it stays free for the pause badge.
        self.feet_y = self.canvas.h - 4

        # Pre-resolve every lit pixel once; the per-frame loops only transform.
        self.pixels = []
        lit = set()
        for index, letter in enumerate(WORD):
            base = index * (GLYPH_W + self.gap)
            for gy, line in enumerate(FONT[letter]):
                for gx, cell in enumerate(line):
                    if cell == "#":
                        self.pixels.append((base + gx, gy))
                        lit.add((base + gx, gy))

        # Neon rim: the halo around the letters, two pixels deep. Precomputed
        # by dilating the glyph mask so the per-frame cost is plots only.
        rim1, rim2 = set(), set()
        for px, py in lit:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    p = (px + dx, py + dy)
                    if p not in lit:
                        rim1.add(p)
        for px, py in rim1:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    p = (px + dx, py + dy)
                    if p not in lit and p not in rim1:
                        rim2.add(p)
        self.rim1, self.rim2 = sorted(rim1), sorted(rim2)

        # Assembly and outro flight paths, one particle per lit pixel.
        span = SCAN_END - SCAN_START
        radius = self.canvas.w * 0.70
        self.parts = []
        for i, (px, py) in enumerate(self.pixels):
            hx, hy = self.origin_x + px, self.origin_y + py
            u = px / max(1, self.word_w - 1)
            t_arr = SCAN_START + u * span * 0.97 + h01(i, 1) * 0.10
            dur = 0.50 + h01(i, 2) * 0.22
            t0 = max(0.08, t_arr - dur)
            theta = math.atan2((hy - self.cy) * 1.9, hx - self.cx) \
                + (h01(i, 3) - 0.5) * 2.6
            p0x = self.cx + math.cos(theta) * radius
            p0y = self.cy + math.sin(theta) * radius * 0.5
            vx, vy = hx - p0x, hy - p0y
            vlen = math.hypot(vx, vy) or 1.0
            off = (h01(i, 4) - 0.5) * vlen * 0.5
            cqx = (p0x + hx) / 2 - vy / vlen * off
            cqy = (p0y + hy) / 2 + vx / vlen * off
            # Outro: outermost pixels get sucked into the core first.
            dcx, dcy = self.cx - hx, self.cy - hy
            dlen = math.hypot(dcx, dcy) or 1.0
            dnorm = clamp01(dlen / (self.word_w * 0.5))
            t0o = 0.04 + (1.0 - dnorm) * 0.36 + h01(i, 5) * 0.05
            swirl = (h01(i, 6) - 0.5) * 22.0
            self.parts.append((px, py, u, hx, hy, t0, t_arr - t0, t_arr,
                               p0x, p0y, cqx, cqy,
                               t0o, -dcy / dlen, dcx / dlen, swirl))

        self.stars = Stars(self.canvas, self.cx, self.cy,
                           max(36, self.canvas.w // 3))
        # Step 1: a step-2 grid renders as a visible dot lattice, not a glow.
        self.blob = sprite(24, 1)
        self.bloom = sprite(40, 1)
        self.pointer = sprite(6, 1)  # pointer halo
        self.pip = sprite(3, 1)      # treat
        # Mostly sky sparks; roughly one in six is coral, echoing the Clawds.
        self.sparks = [(i / 110.0 * math.tau + (h01(i, 7) - 0.5) * 0.2,
                        26.0 + 36.0 * h01(i, 8),
                        0.045 if h01(i, 9) > 0.84 else arc_hue(h01(i, 9)),
                        0.55 + 0.5 * h01(i, 10)) for i in range(110)]
        self.embers = [(h01(i, 11) * self.canvas.w,
                        2.5 + 3.0 * h01(i, 12),
                        h01(i, 13)) for i in range(22)]
        # Two Clawds in the bottom corners, each with its own personality seed
        # drawn fresh every boot: entry timing, tempo, gaze habits, and an
        # endless procedural activity roll, so the pair never sync up and no
        # two startups look the same.
        self.show_clawds = self.show_refl and self.canvas.w >= self.word_w + 26
        try:
            boot_seed = int(os.environ.get("YANNELLI_BOOT_SEED", ""))
        except ValueError:
            boot_seed = (os.getpid() * 7919) ^ (int(time.time() * 997) & 0xFFFFF)
        self.bots = []
        for b in (0, 1):
            seed = (boot_seed & 0x7FFFFF) + b * 7717
            rr = lambda k, s=seed: h01(k, s)
            side = -1 if b == 0 else 1
            inset = 2 + int(rr(1) * 4)
            self.bots.append({
                "side": side, "seed": seed, "rr": rr,
                "home": float(inset if side < 0 else
                              self.canvas.w - CLAWD_W - inset),
                "entry_x": float(-CLAWD_W - 2 if side < 0 else self.canvas.w + 2),
                "entry": 0.30 + rr(2) * 0.75,
                "walk_dur": 0.6 + rr(3) * 0.4,
                "tempo": 0.85 + rr(4) * 0.5,
                "slot": 2.2 + rr(11) * 1.2,   # seconds per activity slot
                "blink": rr(5) * 2.9,
                "react_t": IGNITE + rr(6) * 0.12,
                "notice": 0.02 + rr(7) * 0.20,
                "jump": 3.0 + rr(9) * 2.0,
                "run": 34.0 + rr(10) * 14.0,
                "pre_act": ("watch", "watch", "watch", "gaze",
                            "bounce")[int(rr(8) * 4.999)],
                "force": None,      # (act, start, dur) from pause interactions
                "goto": None,       # herd target x while paused
                "presses": 0,
                "last_live": 0.0,
                # Pointer play. Following is a lagged pursuit so the two never
                # move as one unit; racing for a treat is faster than idling
                # after a cursor, and the gap between the two dash speeds is
                # what decides most of the game.
                "walk": 11.0 + rr(12) * 8.0,
                "lag": 0.14 + rr(13) * 0.30,
                "dash": 17.0 + rr(14) * 13.0,
                "aim": float(inset if side < 0 else
                             self.canvas.w - CLAWD_W - inset),
                "score": 0,
                "box": None,        # last drawn bounds, for click hit tests
            })

        # How long the bar should take to fill. The shell measures its own real
        # startup and passes the rolling average; the floor keeps the bar in
        # step with the animation when startup is faster than the minimum.
        try:
            measured = float(os.environ.get("YANNELLI_BOOT_EXPECTED", "0") or 0)
        except ValueError:
            measured = 0.0
        self.expected = max(MIN_SECONDS, min(measured, MAX_SECONDS - 1.0))

        self.stop_requested = False
        self.skip_requested = False
        self.started = time.time()
        self.outro_at = None

        # Spacebar pause: the scene clock freezes, the Clawds stay live. The
        # flag file tells the shell hook to keep waiting instead of reaping us.
        self.input = None
        self.paused = False
        self.pause_total = 0.0
        self.pause_started = 0.0
        self.running_space_at = None
        self.spill = bytearray()
        self.last_type = -9.9

        # Pointer play. `mouse` is the last reported position in canvas
        # pixels and survives a parked cursor; `mouse_at` only drives how hot
        # the glow looks. `mouse_tail` holds half a report split across reads.
        self.mouse = None
        self.mouse_at = -9.9
        self.mouse_tail = b""
        self.bursts = []   # (x, y, born, kind) click sparks and happy pips
        self.treats = []   # [x, y, vy, born] snacks, paused game only
        tmp = (os.environ.get("TMPDIR") or "/tmp").rstrip("/") or "/"
        self.pause_flag = os.path.join(
            tmp, "yannelli-boot-pause-{}".format(os.getpid()))
        self.spill_file = os.path.join(
            tmp, "yannelli-boot-spill-{}".format(os.getpid()))
        # A reused PID must not inherit a spill or pause marker from a process
        # that died before the shell hook could clean up.
        for path in (self.pause_flag, self.spill_file):
            try:
                os.unlink(path)
            except OSError:
                pass

    def request_stop(self, *_):
        dbg("USR1 received")
        self.stop_requested = True

    def set_paused(self, state, live=0.0):
        if state == self.paused:
            return
        dbg("set_paused {} at live={:.2f}".format(state, live))
        self.paused = state
        if state:
            self.pause_started = live
            try:
                with open(self.pause_flag, "w"):
                    pass
            except OSError:
                pass
        else:
            self.treats = []  # the feeding game belongs to the pause
            try:
                os.unlink(self.pause_flag)
            except OSError:
                pass

    # ------------------------------------------------------------ primitives --

    def blit(self, cx, cy, pts, color, gain):
        """Additive sprite blit with inlined bounds checks: the glow workhorse."""
        if gain <= 0.01:
            return
        px = self.canvas.px
        w, h = self.canvas.w, self.canvas.h
        r, g, b = color
        for dx, dy, k in pts:
            x, y = cx + dx, cy + dy
            if 0 <= x < w and 0 <= y < h:
                old = px[y][x]
                kk = k * gain
                px[y][x] = (min(255, old[0] + int(r * kk)),
                            min(255, old[1] + int(g * kk)),
                            min(255, old[2] + int(b * kk)))

    def col_hues(self, elapsed):
        """One hue per word column per frame; every letter effect shares it."""
        base = elapsed * 0.11
        w = self.word_w
        return [arc_hue((lx - 2) / w * 0.9 + base)
                for lx in range(w + self.depth + 5)]

    # ---------------------------------------------------------------- layers --

    def draw_ambient(self, elapsed, alpha):
        canvas = self.canvas
        w, h = canvas.w, canvas.h
        # Two deep colour fields so the background is space, not vantablack.
        self.blit(int(w * 0.24 + 5 * math.sin(elapsed * 0.23)),
                  int(h * 0.30 + 3 * math.sin(elapsed * 0.31 + 2.0)),
                  self.blob, (22, 30, 88), 0.55 * alpha)
        self.blit(int(w * 0.76 + 6 * math.sin(elapsed * 0.19 + 1.0)),
                  int(h * 0.62 + 3 * math.sin(elapsed * 0.27 + 4.0)),
                  self.blob, (10, 42, 92), 0.50 * alpha)
        cx, cy = int(self.cx), int(self.cy)
        if elapsed < 0.9:
            # The seed of light everything else grows out of.
            env = clamp01(elapsed / 0.30) * (1.0 - clamp01((elapsed - 0.45) / 0.40))
            if env > 0.02:
                self.blit(cx, cy, self.bloom, (120, 150, 255), 0.9 * env * alpha)
                arm = int(26 * env)
                for k in range(1, arm):
                    fall = (1.0 - k / arm) ** 2 * env * alpha
                    canvas.add(cx + k, cy, (200, 225, 255), fall * 0.8)
                    canvas.add(cx - k, cy, (200, 225, 255), fall * 0.8)
                    canvas.add(cx, cy + k // 2, (200, 225, 255), fall * 0.5)
                    canvas.add(cx, cy - k // 2, (200, 225, 255), fall * 0.5)
                canvas.add(cx, cy, (255, 255, 255), env * alpha)
        if elapsed > IGNITE:
            # Breathing glow behind the held word.
            breath = 0.10 + 0.05 * math.sin(elapsed * 1.05)
            self.blit(cx, cy, self.bloom, (24, 42, 86), breath * alpha)

    def draw_scan(self, elapsed):
        if not (SCAN_START <= elapsed <= SCAN_END + 0.12):
            return
        appear = min(1.0, (elapsed - SCAN_START) / 0.08) \
            * (1.0 - clamp01((elapsed - SCAN_END) / 0.12))
        sweep = clamp01((elapsed - SCAN_START) / (SCAN_END - SCAN_START))
        xs = self.origin_x + int(self.word_w * sweep)
        canvas = self.canvas
        for y in range(self.origin_y - 2, self.baseline + 2):
            fall = max(0.0, 1.0 - abs(y - self.cy) / (GLYPH_H * 0.85))
            canvas.add(xs, y, (150, 230, 255), 0.85 * fall * appear)
            canvas.add(xs + 1, y, (255, 255, 255), 0.45 * fall * appear)
            canvas.add(xs + 2, y, (110, 160, 255), 0.22 * fall * appear)
            canvas.add(xs - 1, y, (80, 140, 255), 0.30 * fall * appear)

    def draw_assembly(self, elapsed, hues):
        """In-flight particles converging on their letter pixels."""
        canvas = self.canvas
        for part in self.parts:
            px, py, u, hx, hy, t0, dur, t_arr = part[:8]
            p0x, p0y, cqx, cqy = part[8:12]
            if elapsed >= t_arr:
                continue
            s = (elapsed - t0) / dur
            if s <= 0.0:
                # Faint hint of the letter to come, so the scan reveals over it.
                canvas.blend(hx, hy, hsv(hues[px + 2], 0.6, 0.30), 0.08)
                continue
            color = hsv(hues[px + 2], 0.65, 0.9)
            for ghost in (0.0, 0.05, 0.10, 0.15):
                e = ease_out_cubic(max(0.0, s - ghost))
                a = 1.0 - e
                x = int(a * a * p0x + 2 * a * e * cqx + e * e * hx)
                y = int(a * a * p0y + 2 * a * e * cqy + e * e * hy)
                if ghost == 0.0:
                    canvas.add(x, y, (255, 255, 255), 0.55)
                    canvas.add(x, y, color, 0.8)
                else:
                    canvas.add(x, y, color, 0.30 / (ghost * 20))

    def draw_word(self, elapsed, tc, sx, sy, hues):
        canvas = self.canvas
        assembling = elapsed < SCAN_END + 0.25
        rim_env = clamp01((elapsed - IGNITE) / 0.40)
        if tc > 0:
            rim_env *= max(0.0, 1.0 - tc * 2.2)
        pulse = 1.0 + 0.15 * math.sin(elapsed * 2.4)
        if rim_env > 0.03:
            for px, py in self.rim1:
                color = hsv(hues[min(len(hues) - 1, max(0, px + 2))], 0.9, 0.32 * pulse)
                canvas.add(self.origin_x + px + sx, self.origin_y + py + sy,
                           color, rim_env)
            for px, py in self.rim2:
                color = hsv(hues[min(len(hues) - 1, max(0, px + 2))], 0.9, 0.30 * pulse)
                canvas.add(self.origin_x + px + sx, self.origin_y + py + sy,
                           color, rim_env * 0.38)

        # Sheen band sweeps every couple of seconds; pauses in between.
        sheen_pos = ((elapsed - 2.1) * 0.55) % 1.7 - 0.35
        ignite_flare = math.exp(-(elapsed - IGNITE) * 5.5) if elapsed > IGNITE else 0.0
        refl_rows = self.show_refl and tc < 0.2

        for part in self.parts:
            px, py, u, hx, hy = part[:5]
            t_arr = part[7]
            if assembling and elapsed < t_arr:
                continue

            if tc > 0:
                t0o, perpx, perpy, swirl = part[12], part[13], part[14], part[15]
                s = (tc - t0o) / 0.34
                if s >= 1.0:
                    continue
                if s > 0.0:
                    # Dissolving: whip toward the core along a slight arc.
                    e = s * s * s
                    wob = math.sin(e * math.pi) * swirl
                    x = int(hx + (self.cx - hx) * e + perpx * wob)
                    y = int(hy + (self.cy - hy) * e + perpy * wob)
                    fade = 1.0 - e
                    white = min(1.0, s * 1.6)
                    color = hsv(hues[px + 2], 0.65 * (1 - white), 0.9)
                    canvas.add(x, y, color, fade)
                    canvas.add(x, y, (255, 255, 255), fade * white * 0.7)
                    eg = max(0.0, s - 0.08) ** 3
                    canvas.add(int(hx + (self.cx - hx) * eg),
                               int(hy + (self.cy - hy) * eg), color, fade * 0.25)
                    continue

            hue = hues[px + 2]
            value = 0.74 + 0.10 * math.sin(elapsed * 2.6 + py * 0.33 + px * 0.05)
            value += 0.06 * (1.0 - py / GLYPH_H)  # lit from above
            born = t_arr + 0.0
            if assembling:
                value += 0.5 * max(0.0, 1.0 - (elapsed - born) / 0.25)
            if tc > 0:
                value = min(1.0, value + tc * 1.2)  # flare before leaving
            face = hsv(hue, 0.68, value)
            xi, yi = hx + sx, hy + sy

            # Extruded side first, so the face overwrites its top-left edge.
            for step in range(self.depth, 0, -1):
                shade = 0.10 + 0.05 * (self.depth - step)
                canvas.blend(xi + step, yi + step, hsv(hue + 0.05, 0.9, shade))
            canvas.blend(xi, yi, face)

            if ignite_flare > 0.02:
                canvas.add(xi, yi, (255, 255, 255), ignite_flare * 0.55)
            band = 1.0 - min(1.0, abs(u - sheen_pos) * 9.0)
            if band > 0 and elapsed > IGNITE:
                canvas.add(xi, yi, (255, 255, 255), band * 0.5)

            if refl_rows:
                ry = 2 * self.baseline - hy + 1
                d = ry - self.baseline
                if 0 < d <= self.refl_h:
                    a = 0.26 * (1.0 - d / (self.refl_h + 2.0)) * (1.0 - tc * 5.0)
                    if a > 0.01:
                        rx = hx + int(round(0.9 * math.sin(elapsed * 2.2 + ry * 0.7)))
                        canvas.blend(rx, ry, face, a)

    def draw_ignition(self, elapsed, sx, sy):
        age = elapsed - IGNITE
        if not (0.0 <= age <= 1.1):
            return
        canvas = self.canvas
        cx, cy = int(self.cx) + sx, int(self.cy) + sy

        flash = math.exp(-age * 7.5)
        if flash > 0.03:
            self.blit(cx, cy, self.bloom, (255, 255, 255), flash * 1.1)

        for delay, tint in ((0.0, (140, 230, 255)), (0.10, (150, 165, 255))):
            a = (age - delay) / 0.62
            if not (0.0 <= a <= 1.0):
                continue
            radius = ease_out_cubic(a) * self.canvas.w * 0.55
            gain = (1.0 - a) * 0.55
            steps = max(60, int(radius * 3.5))
            for i in range(steps):
                angle = i / steps * math.tau
                canvas.add(int(cx + math.cos(angle) * radius),
                           int(cy + math.sin(angle) * radius * 0.42), tint, gain)

        streak = math.exp(-age * 6.0) * min(1.0, age / 0.06)
        if streak > 0.03:
            length = int(self.word_w * 0.68)
            for dxp in range(-length, length + 1):
                fall = (1.0 - abs(dxp) / length) ** 2.5 * streak
                canvas.add(cx + dxp, cy, (255, 255, 255), fall * 0.9)
                canvas.add(cx + dxp, cy - 1, (150, 200, 255), fall * 0.35)
                canvas.add(cx + dxp, cy + 1, (150, 200, 255), fall * 0.35)

        for theta, speed, hue, life in self.sparks:
            k = age / life
            if k >= 1.0:
                continue
            r = speed * age * (1.0 - 0.35 * k)
            x = int(self.cx + math.cos(theta) * r)
            y = int(self.cy + math.sin(theta) * r * 0.5)
            gain = (1.0 - k) ** 2
            canvas.add(x, y, hsv(hue, 0.55, 1.0), gain * 0.75)
            canvas.add(x, y, (255, 255, 255), gain * 0.30)

    def draw_clawds(self, scene_t, live_t, tc):
        """Two independent Clawds in the bottom corners, following the show.

        Show events (scan, ignition, run-off) key off the scene clock; the
        bots themselves animate on the live clock, so they keep going when the
        spacebar freezes the scene. Idle time is an endless per-bot activity
        roll (dance, shuffle, wave, patrol, nap...), reseeded every boot.
        """
        canvas = self.canvas
        feet_y = self.feet_y
        if feet_y - CLAWD_BODY_H - 6 < 0:
            return
        sweep = clamp01((scene_t - SCAN_START) / (SCAN_END - SCAN_START))
        scan_x = self.origin_x + self.word_w * sweep
        te = tc * OUTRO_SECONDS
        # The pointer stays authoritative while paused; unpaused it only holds
        # the gaze while it is actually moving, so a parked cursor does not
        # freeze the idle choreography.
        mouse_x = self.mouse[0] if self.mouse else None
        warm = mouse_x is not None and \
            (self.paused or live_t - self.mouse_at < 3.0)
        x_max = float(canvas.w - CLAWD_W)  # `span` is taken, see patrol below

        for index, bot in enumerate(self.bots):
            if live_t < bot["entry"]:
                continue
            side, seed, rr = bot["side"], bot["seed"], bot["rr"]
            tempo = bot["tempo"]
            dt = max(0.0, min(0.2, live_t - bot["last_live"]))
            bot["last_live"] = live_t
            walk_end = bot["entry"] + bot["walk_dur"]

            x0f = bot["home"]
            hop = 0.0
            arm_l = arm_r = 0
            legs, leg_h = "stand", 3
            look_target = self.cx
            eyes_open = True
            lean = 0
            dust = 0.0
            gaze_locked = False
            act, act_a, act_dur, act_p = None, 0.0, 1.0, 0.5

            force = bot["force"]
            if force and live_t >= force[1] + force[2]:
                bot["force"] = force = None
            # A snack outranks everything idle; following the pointer yields to
            # anything the keyboard asked for, so an explicit d/z still wins.
            chase = self.nearest_treat(bot) if self.treats and self.paused \
                else None
            follow = self.paused and mouse_x is not None and not force

            if tc > 0 and te >= bot["notice"]:
                tn = te - bot["notice"]
                if tn < 0.20:
                    arm_l = arm_r = -4  # the 100% cheer
                    hop = 3.0 * math.sin(math.pi * tn / 0.20)
                else:
                    sprint = (tn - 0.20) / 0.40
                    legs = ("walk_a", "walk_b")[int(live_t * 16) % 2]
                    x0f += side * sprint * sprint * bot["run"]
                    hop = float(int(live_t * 16) % 2)
                    lean = side
                    arm_l = arm_r = 1  # arms trailing behind the sprint
                    look_target = x0f + side * 50
                    dust = max(0.0, 1.0 - sprint)
            elif live_t < walk_end:
                k = clamp01((live_t - bot["entry"]) / bot["walk_dur"])
                x0f = bot["entry_x"] + (bot["home"] - bot["entry_x"]) \
                    * ease_out_cubic(k)
                legs = ("walk_a", "walk_b")[int(live_t * 7) % 2]
                hop = float(int(live_t * 7) % 2)
                lean = -side  # leaning into the walk, toward centre
            elif bot["react_t"] <= scene_t < bot["react_t"] + 0.5:
                a = (scene_t - bot["react_t"]) / 0.5
                arm_l = arm_r = -4
                hop = bot["jump"] * math.sin(math.pi * a)
                if a < 0.4:
                    x0f += side  # shockwave knocks them outward a step
            elif chase is not None:
                # The race. Both go flat out for the nearest snack, and the
                # gap between their seeded dash speeds settles most of it.
                delta = max(0.0, min(x_max, chase[0] - CLAWD_W / 2.0)) \
                    - bot["home"]
                bot["home"] += max(-bot["dash"] * dt,
                                   min(bot["dash"] * dt, delta))
                x0f = bot["home"]
                look_target = chase[0]
                gaze_locked = True
                if abs(delta) > 0.6:
                    legs = ("walk_a", "walk_b")[int(live_t * 11) % 2]
                    hop = float(int(live_t * 11) % 2)
                    lean = 1 if delta > 0 else -1
            elif bot["goto"] is not None:
                # Herded: scuttle toward where the user sent them.
                delta = bot["goto"] - bot["home"]
                step = max(-12.0 * dt, min(12.0 * dt, delta))
                bot["home"] += step
                x0f = bot["home"]
                if abs(delta) < 0.7:
                    bot["goto"] = None
                else:
                    legs = ("walk_a", "walk_b")[int(live_t * 9) % 2]
                    hop = float(int(live_t * 9) % 2)
                    lean = 1 if delta > 0 else -1
                    look_target = x0f + (60 if delta > 0 else -60)
            elif follow:
                # Trailing the pointer along the floor. Each bot aims at its
                # own lagged copy of it, so they never move as one unit, and
                # gives the other one a body width of room instead of stacking.
                want = mouse_x - CLAWD_W / 2.0
                other = self.bots[1 - index]["home"]
                if abs(want - other) < CLAWD_W + 2:
                    want = other + (CLAWD_W + 2) * \
                        (1 if bot["home"] >= other else -1)
                want = max(0.0, min(x_max, want))
                bot["aim"] += (want - bot["aim"]) * min(1.0, dt / bot["lag"])
                delta = bot["aim"] - bot["home"]
                bot["home"] += max(-bot["walk"] * dt,
                                   min(bot["walk"] * dt, delta))
                x0f = bot["home"]
                if abs(delta) > 0.8:
                    legs = ("walk_a", "walk_b")[int(live_t * 8) % 2]
                    hop = float(int(live_t * 8) % 2)
                    lean = 1 if delta > 0 else -1
            elif force and live_t >= force[1]:
                act, act_a, act_dur, act_p = force[0], live_t - force[1], \
                    force[2], h01(bot["presses"], seed + 51)
            elif scene_t < IGNITE:
                act = bot["pre_act"]
                act_a = live_t
            else:
                slot = int(live_t / bot["slot"])
                act = pick_act(h01(slot, seed + 41))
                if act == pick_act(h01(slot - 1, seed + 41)):
                    act = pick_act(h01(slot, seed + 45))
                act_a = live_t - slot * bot["slot"]
                act_dur = bot["slot"]
                act_p = h01(slot, seed + 42)

            if act:
                beat = live_t * 2.6 * tempo
                if act == "watch":
                    hop = 1.0 if math.sin(live_t * 1.6 * tempo) > 0.6 else 0.0
                    if SCAN_START <= scene_t <= SCAN_END:
                        look_target = scan_x
                elif act == "gaze":
                    g = h01(int((live_t + act_p * 9) / 0.8), seed + 3)
                    look_target = x0f + (g - 0.5) * 90
                elif act == "bounce":
                    hop = 1.8 * abs(math.sin(beat * math.pi))
                    if int(beat) % 2:
                        arm_l = -3
                    else:
                        arm_r = -3
                elif act == "jack":
                    ph = (beat * 0.9) % 1.0
                    air = math.sin(math.pi * ph)
                    hop = 2.6 * air
                    if ph < 0.5:
                        arm_l = arm_r = -4
                    if air > 0.5:
                        legs, leg_h = "tuck", 2
                elif act == "shuffle":
                    amp = 2.0 + act_p * 3.0
                    x0f += amp * math.sin(act_a * 2.0 * tempo)
                    vel = math.cos(act_a * 2.0 * tempo)
                    legs = ("walk_a", "walk_b")[int(live_t * 8) % 2]
                    look_target = x0f + (60 if vel > 0 else -60)
                elif act == "wave":
                    bob = -3 + int(round(math.sin(act_a * 7.0 * tempo)))
                    if side < 0:
                        arm_r = bob  # the arm that faces the title
                    else:
                        arm_l = bob
                elif act == "patrol":
                    span = (act_p - 0.5) * 14.0
                    k = clamp01(act_a / act_dur)
                    tri = 1.0 - abs(1.0 - 2.0 * k)
                    x0f += span * tri
                    if 0.05 < tri < 0.95:
                        legs = ("walk_a", "walk_b")[int(live_t * 7) % 2]
                        lean = (1 if span > 0 else -1) * (1 if k < 0.5 else -1)
                elif act == "nap":
                    leg_h = 1
                    eyes_open = False
                elif act == "flip":
                    look_target = x0f + (60 if int(act_a / 0.22) % 2 else -60)
                    hop = 0.8 * abs(math.sin(beat * math.pi))
                elif act == "jump":
                    a = clamp01(act_a / act_dur)
                    hop = bot["jump"] * math.sin(math.pi * a)
                    if a < 0.6:
                        arm_l = arm_r = -4

            # The pointer owns the gaze, mid-routine and all, so the pair read
            # as aware of you. The entry walk and the run-off keep their own
            # look, since there it is part of the motion.
            if warm and not gaze_locked and tc == 0 and live_t >= walk_end:
                look_target = mouse_x

            if ((live_t + bot["blink"]) % 2.9) < 0.12:
                eyes_open = False

            x0 = int(round(x0f))
            if x0 >= canvas.w or x0 + CLAWD_W <= 0:
                bot["box"] = None
                continue
            lift = int(round(hop))
            body_top = feet_y - leg_h - CLAWD_BODY_H + 1 - lift
            bot["box"] = (
                x0,
                body_top,
                body_top + CLAWD_BODY_H + leg_h - 1,
            )
            if chase is not None:
                self.eat_check(bot, index, x0, body_top, live_t)
            centre = x0 + CLAWD_W / 2.0
            look = 0 if abs(look_target - centre) < 6 \
                else (1 if look_target > centre else -1)

            # Contact shadow, lighter the higher the hop: the ground reference
            # that sells the jumps.
            shadow = 0.40 / (1.0 + hop * 0.6)
            for dxp in range(-5, 6):
                canvas.blend(x0 + CLAWD_W // 2 + dxp, feet_y + 1, (0, 0, 0),
                             shadow * (1.0 - abs(dxp) / 6.0))

            cells = []
            for gy in range(CLAWD_BODY_H):
                row_dx = lean if gy <= 3 else 0
                shade = CLAWD_SHADE_ROWS[gy]
                for gx in range(2, 2 + CLAWD_BODY_W):
                    cells.append((x0 + gx + row_dx, body_top + gy, shade))
            for r in range(2):
                ly = body_top + 4 + arm_l + r
                ry = body_top + 4 + arm_r + r
                cells.append((x0, ly, 0.95))
                cells.append((x0 + 1, ly, 0.95))
                cells.append((x0 + 13, ry, 0.95))
                cells.append((x0 + 14, ry, 0.95))
            for col in CLAWD_LEGS[legs]:
                for r in range(leg_h):
                    cells.append((x0 + col, body_top + CLAWD_BODY_H + r, 0.72))

            # Dark extrusion pass first; the lit pass overwrites all but the
            # lower-right edge, which is what reads as depth.
            for x, y, _ in cells:
                canvas.blend(x + 1, y + 1, CLAWD_DARK)
            for x, y, shade in cells:
                canvas.blend(x, y, tint(CLAWD_INK, shade))
            for ex in (4, 9):
                for r in (1, 2):
                    for c in (0, 1):
                        x = x0 + ex + c + lean + (look if eyes_open else 0)
                        if eyes_open:
                            canvas.blend(x, body_top + r, CLAWD_EYE)
                        elif r == 2:  # closed lids
                            canvas.blend(x, body_top + r,
                                         tint(CLAWD_INK, 0.78))

            if dust > 0.05:
                trail = x0 + CLAWD_W + 1 if side < 0 else x0 - 2
                for k in range(3):
                    flicker = 0.5 + 0.5 * math.sin(live_t * 21.0 + k * 2.1)
                    canvas.add(trail + k * -side, feet_y - (k % 2),
                               (140, 152, 176), 0.28 * dust * flicker)

    def draw_embers(self, elapsed):
        canvas = self.canvas
        h = self.canvas.h
        for x0, speed, phase in self.embers:
            y = h - ((elapsed * speed + phase * h) % (h * 0.9))
            x = x0 + math.sin(elapsed * 0.9 + phase * 6.0) * 3.0
            flicker = 0.5 + 0.5 * math.sin(elapsed * 5.0 + phase * 40.0)
            canvas.add(int(x), int(y), (255, 179, 92), 0.30 * flicker)

    # ------------------------------------------------------------- progress --

    def progress(self, elapsed):
        """Fraction filled. Holds just shy of full until startup really ends."""
        if self.outro_at is not None:
            return 1.0
        return min(0.985, clamp01(elapsed / self.expected))

    def draw_small(self, x, y, text, color):
        for index, char in enumerate(text):
            glyph = SMALL.get(char)
            if not glyph:
                continue
            for gy, line in enumerate(glyph):
                for gx, cell in enumerate(line):
                    if cell == "#":
                        self.canvas.blend(x + index * (SMALL_W + 1) + gx, y + gy, color)

    def draw_progress(self, elapsed, tc):
        if not self.show_bar or elapsed < 1.05:
            return
        appear = ease_out_cubic(clamp01((elapsed - 1.05) / 0.40))
        if tc > 0:
            appear *= max(0.0, 1.0 - clamp01((tc - 0.45) / 0.30))
        if appear <= 0.01:
            return
        fraction = self.progress(elapsed)
        filled = int(round(self.word_w * fraction))
        canvas = self.canvas
        tick_every = max(1, self.word_w // 10)

        for i in range(self.word_w):
            x = self.origin_x + i
            if i < filled:
                hue = arc_hue(i / max(1, self.word_w) * 0.9 + elapsed * 0.07)
                for row, shade in ((0, 0.55), (1, 0.95), (2, 0.55)):
                    canvas.blend(x, self.bar_y + row, hsv(hue, 0.75, shade * appear))
            else:
                tick = i % tick_every == 0 and i > 0
                level = int((30 if tick else 12) * appear)
                for row in range(3):
                    dim = 1.0 if row == 1 else 0.75
                    canvas.blend(x, self.bar_y + row,
                                 (int(level * 0.8 * dim), int(level * dim),
                                  int(level * 2.0 * dim)))

        if 0 < filled < self.word_w:
            for spread in range(4):
                glow = (1.0 - spread / 4.0) * 0.7 * appear
                for row in range(3):
                    canvas.add(self.origin_x + filled - spread,
                               self.bar_y + row, (255, 255, 255), glow)
            for j in range(1, 6):  # comet fading into the unfilled track
                if filled + j < self.word_w:
                    for row in range(3):
                        canvas.add(self.origin_x + filled + j, self.bar_y + row,
                                   (90, 200, 255), 0.22 * (1.0 - j / 6.0) * appear)

        if self.show_pct:
            text = "{}%".format(int(round(fraction * 100)))
            width = len(text) * (SMALL_W + 1) - 1
            value = (0.55 + 0.45 * appear) * max(0.2, 1.0 - tc * 1.5)
            self.draw_small(self.origin_x + (self.word_w - width) // 2, self.pct_y,
                            text, hsv(arc_hue(0.2 + fraction * 0.6), 0.35, value))

    # ---------------------------------------------------------------- glitch --

    def glitch(self, elapsed, tc):
        """Displace a few horizontal slices with an RGB split for two frames.
        Post-processes the finished framebuffer, so it distorts everything at
        once, which is what makes it read as a signal fault."""
        strength = 0
        if 0.0 < tc < 0.16:
            strength = 2
        elif tc == 0 and elapsed > 2.9 and ((elapsed - 2.9) % 2.3) < 0.07:
            strength = 1
        if not strength:
            return
        canvas = self.canvas
        w = canvas.w
        frame = int(elapsed * FPS)
        for k in range(3 * strength):
            seed = frame * 7 + k
            y0 = self.origin_y - 3 + int(h01(seed, 31) * (GLYPH_H + 10))
            height = 1 + int(h01(seed, 32) * 2)
            dx = int((h01(seed, 33) - 0.5) * 7 * strength)
            if dx == 0:
                dx = 2
            for y in range(y0, y0 + height):
                if not (0 <= y < canvas.h):
                    continue
                row = canvas.px[y]
                row = row[-dx:] + row[:-dx]
                canvas.px[y] = [(row[(x + 2) % w][0], row[x][1],
                                 row[(x - 2) % w][2]) for x in range(w)]

    # --------------------------------------------------------------- pointer --

    def take_mouse(self, data, live):
        """Strips SGR mouse reports out of a read and returns the rest.

        Motion coalesces for free: only the last position reported in the
        chunk is kept. `live` is None while draining at exit, which parses
        positions but fires no clicks.
        """
        fresh = bool(data)
        if self.mouse_tail:
            data = self.mouse_tail + data
            self.mouse_tail = b""
        if b"\x1b[<" not in data:
            return self.hold_stub(data, fresh)
        out = bytearray()
        i, n = 0, len(data)
        while i < n:
            j = data.find(b"\x1b[<", i)
            if j < 0:
                out.extend(data[i:])
                break
            out.extend(data[i:j])
            k = j + 3
            limit = min(n, k + 24)  # a real report is far shorter than this
            while k < limit and data[k] not in (0x4D, 0x6D):  # 'M' down, 'm' up
                k += 1
            if k >= limit:
                if k >= n:
                    if fresh:
                        self.mouse_tail = bytes(data[j:])  # rest arrives next
                    break
                i = k  # not a report after all: drop it rather than spill it
                continue
            self.mouse_event(data[j + 3:k], data[k] == 0x4D, live)
            i = k + 1
        return self.hold_stub(bytes(out), fresh)

    def hold_stub(self, data, fresh):
        """Keeps a trailing bare escape back for one frame.

        A report (or an arrow) split across two reads would otherwise leave a
        lone ESC in the stream, which reads as "resume". Only held when this
        read actually had bytes, so an empty read always releases it.
        """
        if fresh and (data.endswith(b"\x1b") or data.endswith(b"\x1b[")):
            self.mouse_tail = data
            return b""
        return data

    def mouse_event(self, body, pressed, live):
        try:
            btn, col, row = (int(v) for v in body.split(b";"))
        except (ValueError, TypeError):
            return
        # Cells are 1-based and hold two pixel rows; aim at the lower one, so
        # a click reads as landing where the pointer tip is drawn.
        self.mouse = (max(0, min(self.canvas.w - 1, col - 1)),
                      max(0, min(self.canvas.h - 1, (row - 1) * 2 + 1)))
        if live is None:
            return
        self.mouse_at = live
        if pressed and not btn & 0x60 and btn & 3 != 3:  # not motion, not wheel
            self.click(self.mouse[0], self.mouse[1], live)

    def bot_at(self, px, py):
        """Whichever Clawd was drawn under this point, if any."""
        for bot in self.bots:
            box = bot["box"]
            if box and box[0] - 1 <= px <= box[0] + CLAWD_W \
                    and box[1] - 1 <= py <= box[2] + 1:
                return bot
        return None

    def click(self, px, py, live):
        """A click is a pet, a treat, or a spark, in that order."""
        bot = self.bot_at(px, py)
        if bot is not None:
            bot["presses"] += 1
            bot["force"] = ("jump", live, 0.55)
            self.bursts.append((px, py - 3, live, 1))
            dbg("click pet at {},{}".format(px, py))
            return
        if self.paused and self.show_clawds and len(self.treats) < TREATS_MAX:
            self.treats.append([float(px), float(py), 0.0, live])
            dbg("treat drop at {},{} ({} out)".format(px, py, len(self.treats)))
            return
        self.bursts.append((px, py, live, 0))
        dbg("click spark at {},{}".format(px, py))

    def step_world(self, live, dt):
        """Treat gravity and burst expiry: the bits that need a real clock.

        Kept out of render_frame because the bench renders frames without one.
        """
        if self.treats:
            floor = float(self.feet_y - 1)
            for treat in self.treats:
                if treat[1] < floor:
                    treat[2] = min(80.0, treat[2] + GRAVITY * dt)
                    treat[1] = min(floor, treat[1] + treat[2] * dt)
                else:
                    treat[2] = 0.0
        if self.bursts:
            self.bursts = [b for b in self.bursts if live - b[2] < 0.9]

    def nearest_treat(self, bot):
        centre = bot["home"] + CLAWD_W / 2.0
        return min(self.treats, key=lambda t: abs(t[0] - centre))

    def eat_check(self, bot, index, x0, top, live):
        """Whoever gets a paw over a treat first eats it."""
        for treat in self.treats:
            if x0 <= treat[0] <= x0 + CLAWD_W - 1 and treat[1] >= top:
                self.treats.remove(treat)
                bot["score"] += 1
                bot["presses"] += 1
                bot["force"] = ("jump", live, 0.45)
                self.bursts.append((int(treat[0]), int(treat[1]) - 2, live, 1))
                dbg("treat eaten by clawd {} score={}".format(
                    index, bot["score"]))
                return

    def draw_pointer(self, live):
        if self.mouse is None:
            return
        x, y = self.mouse
        # Cools off when the pointer parks, so a forgotten cursor never sits
        # as a bright blob over the word.
        heat = 1.0 - 0.62 * clamp01((live - self.mouse_at) / 1.1)
        breath = 0.86 + 0.14 * math.sin(live * 3.1)
        self.blit(x, y, self.pointer, (54, 112, 188), 0.30 * heat * breath)
        self.canvas.add(x, y, (140, 195, 255), 0.5 * heat)

    def draw_bursts(self, live):
        canvas = self.canvas
        for x, y, born, kind in self.bursts:
            k = (live - born) / (0.85 if kind else 0.55)
            if k >= 1.0 or k < 0.0:
                continue
            if kind:
                # Petted or fed: a few warm pips floating off the top.
                for i in range(5):
                    px = int(x + (i - 2) * 1.7 + math.sin(h01(i, 71) * 6.0) * 4.0 * k)
                    py = int(y - (8.0 + 4.0 * h01(i, 72)) * k)
                    gain = (1.0 - k) ** 1.5
                    canvas.add(px, py, (255, 148, 126), gain * 0.85)
                    canvas.add(px, py - 1, (255, 214, 196), gain * 0.35)
                continue
            ring = ease_out_cubic(k) * 9.0
            for i in range(16):
                angle = i / 16.0 * math.tau
                canvas.add(int(x + math.cos(angle) * ring),
                           int(y + math.sin(angle) * ring * 0.6),
                           (110, 190, 255), (1.0 - k) * 0.30)
            for i in range(12):
                angle = i / 12.0 * math.tau + h01(i, 73)
                r = (14.0 + 12.0 * h01(i, 74)) * (live - born) * (1.0 - 0.4 * k)
                px = int(x + math.cos(angle) * r)
                py = int(y + math.sin(angle) * r * 0.6)
                gain = (1.0 - k) ** 2
                canvas.add(px, py, (170, 220, 255), gain * 0.8)
                canvas.add(px, py, (255, 255, 255), gain * 0.3)

    def draw_treats(self, live):
        canvas = self.canvas
        for x, y, vy, born in self.treats:
            xi, yi = int(x), int(y)
            twinkle = 0.85 + 0.15 * math.sin(live * 9.0 + born * 7.0)
            self.blit(xi, yi, self.pip, (255, 176, 74), 0.75 * twinkle)
            canvas.add(xi, yi, (255, 242, 208), 0.9)
            if vy > 4.0:  # a short tail, only while it is still dropping
                canvas.add(xi, yi - 1, (255, 190, 110), 0.35)
                canvas.add(xi, yi - 2, (255, 190, 110), 0.16)

    def draw_scores(self):
        y = self.feet_y - SMALL_H
        if y < 0:
            return
        for bot in self.bots:
            text = str(bot["score"])
            width = len(text) * (SMALL_W + 1) - 1
            x = 2 if bot["side"] < 0 else self.canvas.w - 2 - width
            self.draw_small(x, y, text, (236, 158, 112))

    # ----------------------------------------------------------------- pause --

    def spill_key(self, key, live):
        if not isinstance(key, bytes) or len(self.spill) >= 200:
            return
        value = key[0]
        if 0x20 <= value <= 0x7E or value == 9:
            self.spill.extend(key)
            self.last_type = live

    def spill_data(self, data, live):
        """Keeps printable input while discarding terminal escape sequences."""
        i = 0
        while i < len(data):
            if data[i] != 0x1B:
                self.spill_key(data[i:i + 1], live)
                i += 1
                continue
            i += 1
            if i >= len(data) or data[i] not in (0x4F, 0x5B):  # O or [
                continue
            i += 1
            while i < len(data):
                value = data[i]
                i += 1
                if 0x40 <= value <= 0x7E:
                    break

    def drain_input(self):
        """Strips queued mouse reports before restoring the tty."""
        if not self.input:
            return
        data = self.take_mouse(self.input.read(), None)
        if self.mouse_tail:
            data += self.take_mouse(b"", None)
        self.mouse_tail = b""
        self.spill_data(data, max(0.0, time.time() - self.started))

    def handle_keys(self, data, live):
        # Mouse first, always: a motion flood must never reach the type-ahead
        # spill or land on the cold-space pause test below.
        data = self.take_mouse(data, live)
        if not data:
            return
        dbg("keys {!r}".format(data))
        arrows = {
            b"\x1b[C": "right", b"\x1b[D": "left",
            b"\x1b[A": "up", b"\x1b[B": "down",
            b"\x1bOC": "right", b"\x1bOD": "left",
            b"\x1bOA": "up", b"\x1bOB": "down",
        }
        i = 0
        while i < len(data):
            seq = data[i:i + 3]
            if seq in arrows:
                key, i = arrows[seq], i + 3
            else:
                key, i = data[i:i + 1], i + 1

            # Preserve command text coalesced into the same tty read as the
            # skip gesture. The two gesture spaces themselves stay consumed.
            if self.skip_requested:
                self.spill_key(key, live)
                continue

            if not self.paused:
                # A cold spacebar is the pause command. A space right after
                # other typing is just part of a typed-ahead command line.
                if key == b" " and live - self.last_type > 1.0:
                    self.running_space_at = live
                    self.set_paused(True, live)
                else:
                    # Type-ahead: keep printable keys for the first prompt.
                    self.spill_key(key, live)
                continue

            if key == b" ":
                # The first press pauses immediately. Its timestamp preserves
                # the running-state origin of a double press after that flip.
                if self.running_space_at is not None:
                    gap = live - self.running_space_at
                    if 0.0 <= gap <= DOUBLE_SPACE_SECONDS:
                        dbg("double-space skip at live={:.2f}".format(live))
                        self.skip_requested = True
                        continue
                self.running_space_at = None
                self.set_paused(False, live)
            else:
                self.running_space_at = None

            if key in (b"q", b"Q", b"\x1b", b"\r", b"\n"):
                self.set_paused(False, live)
            elif key in (b"j", b"J"):
                for n, bot in enumerate(self.bots):
                    bot["presses"] += 1
                    delay = h01(bot["presses"], bot["seed"] + 61) * 0.18 * n
                    bot["force"] = ("jump", live + delay, 0.6)
            elif key in (b"d", b"D"):
                for bot in self.bots:
                    bot["presses"] += 1
                    style = "jack" if h01(bot["presses"],
                                          bot["seed"] + 62) < 0.45 else "bounce"
                    bot["force"] = (style, live, 3.0 + h01(
                        bot["presses"], bot["seed"] + 63) * 2.0)
            elif key in (b"z", b"Z"):
                for bot in self.bots:
                    if bot["force"] and bot["force"][0] == "nap":
                        bot["force"] = None
                    else:
                        bot["force"] = ("nap", live, 3600.0)
            elif key in ("left", "right", b"<", b">"):
                step = -9.0 if key in ("left", b"<") else 9.0
                for n, bot in enumerate(self.bots):
                    bot["presses"] += 1
                    spread = (h01(bot["presses"], bot["seed"] + 64) - 0.5) * 4
                    base = bot["goto"] if bot["goto"] is not None else bot["home"]
                    bot["goto"] = max(1.0, min(
                        float(self.canvas.w - CLAWD_W - 1),
                        base + step + spread))
                    bot["force"] = None

    def draw_badge(self):
        msg = "  PAUSED   [space] resume   [</>] herd   [j] jump" \
              "   [d] dance   [z] nap   [click] feed  "
        cols = self.term.cols
        if len(msg) > cols:
            msg = "  PAUSED   [space] resume   [click] feed  "
        if len(msg) > cols:
            msg = "  PAUSED  "
        pad = max(0, (cols - len(msg)) // 2)
        self.term.write("\033[{};1H\033[2K\033[{}G"
                        "\033[38;2;140;170;220;48;2;12;16;34m{}\033[0m".format(
                            self.term.rows, pad + 1, msg))
        self.term.flush()

    # ----------------------------------------------------------------- frame --

    def render_frame(self, elapsed, tc, live=None):
        if live is None:
            live = elapsed
        canvas = self.canvas
        canvas.clear()

        sx = sy = 0
        age = elapsed - IGNITE
        if 0.0 < age < 0.55:
            amp = 3.4 * (1.0 - age / 0.55) ** 1.6
            sx = int(round(amp * math.sin(elapsed * 67.0)))
            sy = int(round(amp * 0.55 * math.sin(elapsed * 53.0 + 1.7)))

        bg_alpha = 1.0 if tc == 0 else max(0.0, 1.0 - tc * 1.6)
        self.draw_ambient(elapsed, bg_alpha)
        self.stars.draw(canvas, elapsed, bg_alpha)

        hues = self.col_hues(elapsed)
        if tc == 0 and elapsed < SCAN_END + 0.25:
            self.draw_scan(elapsed)
            self.draw_assembly(elapsed, hues)
        self.draw_word(elapsed, tc, sx, sy, hues)
        if self.show_clawds:
            self.draw_clawds(elapsed, live, tc)
        if tc == 0:
            self.draw_ignition(elapsed, sx, sy)
            if self.show_refl and elapsed > 2.2:
                self.draw_embers(elapsed)
        else:
            # The core swallowing the word, then one last flash as it collapses.
            core = clamp01((tc - 0.05) / 0.40) * (1.0 - clamp01((tc - 0.50) / 0.12))
            if core > 0.02:
                self.blit(int(self.cx), int(self.cy), self.blob,
                          (190, 220, 255), core * 0.9)
                canvas.add(int(self.cx), int(self.cy), (255, 255, 255), core)
            if 0.50 <= tc <= 0.70:
                f = (tc - 0.50) / 0.20
                self.blit(int(self.cx), int(self.cy), self.bloom,
                          (255, 255, 255), math.sin(f * math.pi) * 1.2)

        self.draw_progress(elapsed, tc)
        if self.show_clawds:
            self.draw_treats(live)
            if self.paused:
                self.draw_scores()
        self.draw_bursts(live)
        self.draw_pointer(live)
        self.glitch(elapsed, tc)
        canvas.emit(self.term)

    def run(self):
        frame_time = 1.0 / FPS
        last = time.time()
        while True:
            now = time.time()
            frame_delta = max(0.0, now - last)
            if self.paused:
                self.pause_total += frame_delta
            last = now
            live = now - self.started
            scene = live - self.pause_total

            if self.input:
                data = self.input.read()
                self.handle_keys(data, live)
                if self.skip_requested:
                    return
            self.step_world(live, min(0.2, frame_delta))
            # A forgotten pause auto-resumes rather than wedging the prompt.
            if self.paused and live - self.pause_started > 300.0:
                self.set_paused(False, live)

            if self.outro_at is None and not self.paused:
                # A pause counts toward the minimum: whoever paused has seen
                # plenty, so resume goes straight to the outro if the shell
                # is already waiting.
                min_done = scene >= MIN_SECONDS or \
                    (self.pause_total > 0 and live >= MIN_SECONDS)
                if (min_done and self.stop_requested) or scene >= MAX_SECONDS:
                    self.outro_at = now
            tc = 0.0
            if self.outro_at is not None:
                tc = clamp01((now - self.outro_at) / OUTRO_SECONDS)
                if tc >= 1.0:
                    return

            self.render_frame(scene, tc, live)
            if self.paused:
                self.draw_badge()

            slack = frame_time - (time.time() - now)
            if slack > 0:
                # Waiting on the tty keeps frames paced and keys responsive.
                if self.input:
                    self.input.wait(slack)
                else:
                    time.sleep(slack)


# ---------------------------------------------------------------------- main --


class _BenchTerm:
    """Terminal stand-in that swallows output but keeps serialisation costs."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.bytes = 0

    def write(self, text):
        self.bytes += len(text)

    def flush(self):
        pass


def bench():
    cols = int(os.environ.get("COLUMNS", "120"))
    rows = int(os.environ.get("LINES", "32"))
    splash = Splash(_BenchTerm(cols, rows))
    step = 1.0 / FPS
    phases = [
        ("warp+assembly", [(i * step, 0.0) for i in range(int(1.75 * FPS))]),
        ("ignition", [(1.75 + i * step, 0.0) for i in range(int(0.85 * FPS))]),
        ("hold", [(2.6 + i * step, 0.0) for i in range(int(1.2 * FPS))]),
        ("outro", [(4.0 + i * step, (i * step) / OUTRO_SECONDS)
                   for i in range(int(OUTRO_SECONDS * FPS))]),
    ]
    budget = step * 1000.0
    print("canvas {}x{} px, budget {:.1f}ms/frame".format(
        splash.canvas.w, splash.canvas.h, budget))
    worst = 0.0
    for name, frames in phases:
        times = []
        for elapsed, tc in frames:
            t0 = time.perf_counter()
            splash.render_frame(elapsed, tc)
            times.append((time.perf_counter() - t0) * 1000.0)
        worst = max(worst, max(times))
        print("{:>14}: avg {:5.1f}ms  max {:5.1f}ms  ({} frames)".format(
            name, sum(times) / len(times), max(times), len(times)))
    print("headroom: worst frame {:.0f}% of budget".format(worst / budget * 100))


def main():
    if "--bench" in sys.argv:
        bench()
        return 0
    if os.environ.get("YANNELLI_BOOT") == "0":
        return 0
    try:
        term = Terminal()
    except OSError:
        return 0
    # Narrowest layout is zero gap plus one column of extrusion; below that the
    # title cannot be drawn whole, and a cropped title beats no title for
    # nobody. Height needs the glyph plus a little breathing room.
    if term.cols < len(WORD) * GLYPH_W + 1 or term.rows < (GLYPH_H + 4) // 2:
        return 0

    splash = Splash(term)
    signal.signal(signal.SIGUSR1, splash.request_stop)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    signal.signal(signal.SIGINT, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    # Belt and braces for tty access from a shell-spawned job; ctrl-Z is
    # ignored because a stopped splash would hold the alternate screen.
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    signal.signal(signal.SIGTTIN, signal.SIG_IGN)
    signal.signal(signal.SIGTSTP, signal.SIG_IGN)
    try:
        splash.input = Input()
    except (OSError, termios.error) as e:
        dbg("input init failed: {!r}".format(e))
        splash.input = None  # no readable tty: splash still runs, pause off

    term.enter()
    if splash.input:
        term.enable_mouse()
    try:
        splash.run()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    except Exception:
        # stderr is /dev/null in real boots; leave evidence somewhere.
        import traceback
        try:
            crash = os.path.join(os.path.dirname(splash.pause_flag),
                                 "yannelli-boot-crash.log")
            with open(crash, "a") as f:
                f.write("--- {} ---\n".format(time.ctime()))
                traceback.print_exc(file=f)
        except OSError:
            pass
    finally:
        term.disable_mouse()
        if splash.input:
            splash.drain_input()
            splash.input.close()
        if splash.spill:
            try:
                with open(splash.spill_file, "wb") as f:
                    f.write(bytes(splash.spill))
            except OSError:
                pass
        try:
            os.unlink(splash.pause_flag)
        except OSError:
            pass
        term.restore()
    return 0


if __name__ == "__main__":
    sys.exit(main())
