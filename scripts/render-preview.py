#!/usr/bin/env python3
"""Render the README and marketplace images from the plugin's real UI.

scripts/preview/shell.qml draws two made-up screens side by side, an
external display and a laptop, each with a stock theme's wallpaper under its
own stand-in for the Omarchy bar holding its own instance of the real
widget, and grabs them. They are
fed a fictional desk: a fake Hyprland IPC serves three displays and their
workspaces on a socket in a private runtime directory, and stand-ins answer
the commands the widget runs (the workspace rules and the focused
workspace's layout). Nothing reads this computer's monitors, workspaces or
windows, and nothing reaches the running Hyprland. Each run uses a stock
Omarchy theme, generated with Omarchy's own templates into a throwaway HOME,
so the images never show the theme in use here; fonts still come from
~/.config.

Quickshell is scaled to draw at exactly 3x device pixels, and the window is
grabbed directly, so nothing is resampled. It needs a running Wayland
session, since the screens are drawn in a layer-shell surface: it is on
screen for a few seconds, and it never takes the keyboard.

    preview.png      both screens, their bars showing the same global
                     numbers. The marketplace card shows only a band from
                     the middle, about 2.7 times as wide as it is tall, so
                     both bars sit in that band, below a title.
    preview-bar.png  the numbers alone in several themes, enlarged, with the
                     focused workspace in each of its three layouts.

    scripts/render-preview.py [--only hero|bar]... [--keep DIR]
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

from PIL import Image, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent.parent
OMARCHY = Path(os.environ.get("OMARCHY_PATH", "/usr/share/omarchy"))
SHELL = OMARCHY / "shell"
THEMES = OMARCHY / "themes"

HERO_THEME = "last-horizon"
# The external display and the laptop beside it: wallpaper, and the visible
# size in device pixels (multiples of SCALE, so each grab is exact).
HERO_SCREENS = [("4-new-horizons.jpg", 1281, 1242), ("3-bokeh.webp", 999, 1182)]
SCALE = 3
TITLE = "Global Workspaces"
TAGLINE = "One set of workspace numbers across every monitor, as Omarchy had it."
# (theme, the focused workspace's layout, label)
BAR_ROWS = [
    ("last-horizon", "dwindle", "Last Horizon, focused workspace tiling"),
    ("nord", "scrolling", "Nord, focused workspace scrolling"),
    ("gruvbox", "floating", "Gruvbox, focused workspace floating"),
    ("flexoki-light", "dwindle", "Flexoki Light"),
]


# ---- A fictional desk: a 32" monitor, the laptop under it and a 27" beside
# it, in Hyprland's own JSON. The rules assign workspaces 1 to 9, so 3, 6
# and 9 are shown though empty.

def monitor(index, name, make, model, serial, mode, x, y, scale, active, focused=False):
    width, height, refresh = mode
    return {
        "id": index, "name": name, "description": f"{make} {model} {serial}", "make": make, "model": model,
        "serial": serial, "width": width, "height": height, "refreshRate": refresh, "x": x, "y": y,
        "activeWorkspace": {"id": active, "name": str(active)}, "specialWorkspace": {"id": 0, "name": ""},
        "reserved": [0, 0, 0, 0], "scale": scale, "transform": 0, "focused": focused, "dpmsStatus": True,
        "vrr": False, "disabled": False, "mirrorOf": "none",
    }


MONITORS = [
    monitor(0, "DP-3", "Aster", "Studio 32U", "AS32U-7731", (3840, 2160, 144.0), 0, 0, 1.5, 2, focused=True),
    monitor(1, "eDP-1", "Kite", "K4", "K4-20417", (2880, 1800, 120.0), 320, 1440, 1.5, 4),
    monitor(2, "HDMI-A-2", "Kestrel", "K27 QHD", "K27Q-0093", (2560, 1440, 100.0), 2560, 144, 1.25, 7),
]
# Workspace: (display, windows)
WINDOWS = {1: ("DP-3", 2), 2: ("DP-3", 1), 4: ("eDP-1", 1), 5: ("eDP-1", 1), 7: ("HDMI-A-2", 1), 8: ("HDMI-A-2", 2)}
PLAN = {"DP-3": [1, 2, 3], "eDP-1": [4, 5, 6], "HDMI-A-2": [7, 8, 9]}


def hyprland_state():
    index = {m["name"]: m["id"] for m in MONITORS}
    workspaces, clients = [], []
    for wid, (name, count) in sorted(WINDOWS.items()):
        addresses = [f"5a{wid:02d}{n:02d}" for n in range(count)]
        workspaces.append({
            "address": str(wid), "id": wid, "type": "normal", "name": str(wid), "monitor": name,
            "monitorID": index[name], "windows": count, "hasfullscreen": False, "lastwindow": "0x" + addresses[-1],
            "lastwindowtitle": "", "ispersistent": False, "tiledLayout": "dwindle",
        })
        for address in addresses:
            clients.append({
                "address": "0x" + address, "mapped": True, "hidden": False, "at": [0, 0], "size": [800, 600],
                "workspace": {"id": wid, "name": str(wid)}, "floating": False, "monitor": index[name],
                "class": "app", "title": "", "pid": 0, "xwayland": False, "pinned": False, "fullscreen": 0,
            })
    return {
        "status": {"configProvider": "lua", "backend": "drm"},
        "monitors": MONITORS, "workspaces": workspaces, "clients": clients,
        "activeworkspace": next(w for w in workspaces if w["id"] == 2),
        "workspacerules": workspace_rules(),
    }


def workspace_rules():
    """What `hyprctl -j workspacerules` prints for a global plan."""
    return [{"workspaceString": str(w), "monitor": name} for name, ids in PLAN.items() for w in ids]


class Server(threading.Thread):
    """A Unix socket server, one thread per connection."""

    def __init__(self, path, handle):
        super().__init__(daemon=True)
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen(16)
        self.server.settimeout(0.1)
        self.handle = handle
        self.stopping = threading.Event()

    def run(self):
        while not self.stopping.is_set():
            try:
                connection, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self.handle, args=(connection, self.stopping), daemon=True).start()

    def stop(self):
        self.stopping.set()
        self.server.close()


def fake_hyprland(directory):
    """Hyprland's request and event sockets, answering with the desk above."""
    state = hyprland_state()

    def requests(connection, stopping):
        with connection:
            request = connection.recv(65536).decode(errors="replace").strip()
            body = request[2:] if request.startswith("j/") else request
            reply = state.get(body)
            connection.sendall(json.dumps(reply).encode() if reply is not None else b"ok")

    def events(connection, stopping):
        with connection:
            stopping.wait()

    directory.mkdir(parents=True)
    servers = [Server(directory / ".socket.sock", requests), Server(directory / ".socket2.sock", events)]
    for server in servers:
        server.start()
    return servers


# The commands the widget runs: the workspace rules, and the focused
# workspace's layout (LAYOUT is replaced per run).
FAKE_TOOLS = {
    "hyprctl": 'if [ "$1 $2" = "-j workspacerules" ]; then cat "$(dirname "$0")/rules.json"; else exit 1; fi',
    "omarchy-hyprland-workspace-layout-current": "echo LAYOUT",
}


# ---- The harness.

def monitor_scale():
    monitors = json.loads(subprocess.check_output(["hyprctl", "monitors", "-j"]))
    focused = next((m for m in monitors if m.get("focused")), monitors[0])
    return focused["name"], float(focused["scale"])


def theme_colors(theme):
    colors = {}
    for line in (THEMES / theme / "colors.toml").read_text().splitlines():
        m = re.match(r'\s*([a-z_]+)\s*=\s*"(#[0-9A-Fa-f]{6})"', line)
        if m:
            colors[m.group(1)] = m.group(2)
    return colors


def fake_home(work, theme):
    """A HOME whose current theme is a stock one, rendered from templates."""
    home = Path(tempfile.mkdtemp(prefix=f"home-{theme}.", dir=work))
    state = home / ".local/state/omarchy/current"
    (state / "next-theme").mkdir(parents=True)
    (home / ".config").symlink_to(Path.home() / ".config")
    (home / ".local/share").symlink_to(Path.home() / ".local/share")
    for name in ("colors.toml", "shell.toml"):
        if (THEMES / theme / name).exists():
            shutil.copy(THEMES / theme / name, state / "next-theme" / name)
    subprocess.run([str(OMARCHY / "bin/omarchy-theme-set-templates")], check=True,
                   env=dict(os.environ, HOME=str(home), OMARCHY_PATH=str(OMARCHY)))
    if (THEMES / theme / "shell.toml").exists():
        shutil.copy(THEMES / theme / "shell.toml", state / "next-theme/shell.toml")
    (state / "next-theme").rename(state / "theme")
    return home


def run(work, theme, shots, layout="dwindle", screens=((None, 1281, 240),)):
    """Runs the harness once; returns its output directory."""
    home = fake_home(work, theme)
    cfg = Path(tempfile.mkdtemp(prefix=f"cfg-{theme}.", dir=work))
    # Socket paths are limited to 108 bytes, so the runtime directory is short.
    runtime = Path(tempfile.mkdtemp(prefix="run.", dir=work))
    runtime.chmod(0o700)
    tools = cfg / "bin"
    tools.mkdir()
    (cfg / "Commons").symlink_to(SHELL.resolve() / "Commons")
    (cfg / "Ui").symlink_to(SHELL.resolve() / "Ui")
    (cfg / "plugin").symlink_to(ROOT)
    (cfg / "shell.qml").write_text((ROOT / "scripts/preview/shell.qml").read_text())
    for name, body in FAKE_TOOLS.items():
        tool = tools / name
        tool.write_text("#!/bin/sh\n" + body.replace("LAYOUT", layout) + "\n")
        tool.chmod(0o755)
    (tools / "rules.json").write_text(json.dumps(workspace_rules()))
    out = cfg / "out"
    out.mkdir()

    screen, monitor_scale_ = monitor_scale()
    wayland = os.environ.get("WAYLAND_DISPLAY", "wayland-1")
    if not wayland.startswith("/"):
        wayland = os.path.join(os.environ["XDG_RUNTIME_DIR"], wayland)
    env = {key: value for key, value in os.environ.items() if key not in ("DISPLAY",)}
    env.update({
        "HOME": str(home), "XDG_RUNTIME_DIR": str(runtime), "WAYLAND_DISPLAY": wayland,
        "HYPRLAND_INSTANCE_SIGNATURE": "preview", "QT_QPA_PLATFORM": "wayland",
        "PATH": str(tools) + ":" + os.environ.get("PATH", "/usr/bin"),
        "GLOBAL_PREVIEW_OUT": str(out), "GLOBAL_PREVIEW_SHOTS": ",".join(shots),
        "GLOBAL_PREVIEW_SCREENS": ",".join(f"{w}x{h}:{wallpaper or ''}" for wallpaper, w, h in screens),
        "GLOBAL_PREVIEW_SCALE": str(SCALE), "GLOBAL_PREVIEW_SCREEN": screen,
        "GLOBAL_PREVIEW_EXPECTED": str(sum(len(ids) for ids in PLAN.values())),
        "QT_SCALE_FACTOR": f"{SCALE / monitor_scale_:.6f}",
    })
    servers = fake_hyprland(runtime / "hypr/preview")
    try:
        log = subprocess.run(["timeout", "90s", "quickshell", "-p", str(cfg), "--no-color"],
                             env=env, capture_output=True, text=True)
    finally:
        for server in servers:
            server.stop()
    text = log.stdout + log.stderr
    # A script error in the plugin is a bug even when an image comes out.
    errors = [line for line in text.splitlines()
              if re.search(r"TypeError|ReferenceError|SyntaxError|is not a function|is not defined"
                           r"|not attached to a window|Unable to assign|GLOBAL-PREVIEW-", line)]
    if errors:
        sys.exit("QML errors while rendering:\n" + "\n".join(errors))
    names = [f"screen-{i}" for i in range(len(screens))] if "screens" in shots else []
    names += ["bar"] if "bar" in shots else []
    for name in names:
        if not (out / f"{name}.png").exists():
            sys.exit(f"missing {name}.png\n{text}")
    return out


# ---- Composition.

def font(size, weight="Regular"):
    for family in (f"IBM Plex Sans:style={weight}", f"sans:style={weight}"):
        path = subprocess.check_output(["fc-match", "-f", "%{file}", family], text=True)
        if path:
            return ImageFont.truetype(path, size)


def rgb(hex_):
    return tuple(int(hex_[i:i + 2], 16) for i in (1, 3, 5))


def rounded(image, radius, corners=(True, True, True, True)):
    """Rounds the chosen corners: top left, top right, bottom left, bottom right."""
    w, h = image.size
    big = 4  # drawn large and scaled down, for a smooth edge
    mask = Image.new("L", (w * big, h * big), 255)
    draw = ImageDraw.Draw(mask)
    r = radius * big
    spots = ((0, 0), (w * big - r, 0), (0, h * big - r), (w * big - r, h * big - r))
    for on, (x, y), (cx, cy) in zip(corners, spots, ((r, r), (0, r), (r, 0), (0, 0))):
        if on:
            draw.rectangle((x, y, x + r, y + r), fill=0)
            draw.ellipse((x + cx - r, y + cy - r, x + cx + r, y + cy + r), fill=255)
    image = image.convert("RGBA")
    image.putalpha(mask.resize((w, h), Image.LANCZOS))
    return image


def shadow(canvas, box, radius, blur, opacity):
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius, fill=(0, 0, 0, int(255 * opacity)))
    canvas.alpha_composite(layer.filter(ImageFilter.GaussianBlur(blur)))


def backdrop(wallpaper, colors, W, H):
    """The wallpaper, cover-cropped, blurred and sunk toward the background."""
    canvas = Image.open(wallpaper).convert("RGB")
    scale = max(W / canvas.width, H / canvas.height)
    canvas = canvas.resize((round(canvas.width * scale), round(canvas.height * scale)), Image.LANCZOS)
    left, top = (canvas.width - W) // 2, (canvas.height - H) // 2
    canvas = canvas.crop((left, top, left + W, top + H)).filter(ImageFilter.GaussianBlur(40))
    return Image.blend(canvas, Image.new("RGB", (W, H), rgb(colors["background"])), 0.72).convert("RGBA")


def hero(work):
    """Both screens under a title, each bar showing the same numbers."""
    backgrounds = THEMES / HERO_THEME / "backgrounds"
    screens = [(backgrounds / name, w, h) for name, w, h in HERO_SCREENS]
    out = run(work, HERO_THEME, ["screens"], screens=screens)

    W, H, left, top, gap = 2560, 1600, 180, 360, 60
    colors = theme_colors(HERO_THEME)
    canvas = backdrop(screens[0][0], colors, W, H)

    # Side by side, the laptop a little lower, both running off the bottom.
    x = left
    for index, (_, w, h) in enumerate(screens):
        view = Image.open(out / f"screen-{index}.png").convert("RGBA")
        assert view.size == (w, h), (view.size, w, h)
        y = H - h
        view = view.crop((0, 0, w, H - y))
        view = rounded(view, 30, (True, True, False, False))
        shadow(canvas, (x, y, x + w, H + 60), 30, 36, 0.55)
        canvas.alpha_composite(view, (x, y))
        x += w + gap

    draw = ImageDraw.Draw(canvas)
    draw.text((left, 118), TITLE, font=font(92, "SemiBold"), fill=rgb(colors["foreground"]))
    draw.text((left + 4, 236), TAGLINE, font=font(40), fill=rgb(colors["foreground"]) + (170,))
    return canvas.convert("RGB")


def bar_strip(work):
    """The numbers alone in several themes, each on its bar, enlarged."""
    rows = []
    for theme, layout, label in BAR_ROWS:
        out = run(work, theme, ["bar"], layout)
        rows.append((label, Image.open(out / "bar.png").convert("RGBA"), theme_colors(theme)))
    zoom, pad, gap, label_h = 2, 64, 36, 60
    width = max(r[1].width for r in rows) * zoom + 2 * pad + 2 * 48
    height = pad + sum(label_h + r[1].height * zoom + 2 * 18 for r in rows) + gap * (len(rows) - 1) + pad
    base = theme_colors(HERO_THEME)
    canvas = Image.new("RGBA", (width, height), tuple(max(0, c - 8) for c in rgb(base["background"])) + (255,))
    draw = ImageDraw.Draw(canvas)
    label_font = font(30)
    y = pad
    for label, image, colors in rows:
        draw.text((pad, y), label, font=label_font, fill=rgb(base["foreground"]) + (190,))
        y += label_h
        big = image.resize((image.width * zoom, image.height * zoom), Image.NEAREST)
        bar = Image.new("RGBA", (width - 2 * pad, big.height + 36), rgb(colors["background"]) + (255,))
        bar.alpha_composite(big, (48, 18))
        canvas.alpha_composite(rounded(bar, 14), (pad, y))
        y += bar.height + gap
    return canvas.convert("RGB")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", help="keep the work directory here")
    parser.add_argument("--only", choices=["hero", "bar"], action="append")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="gwp."))
    try:
        jobs = {"hero": ("preview.png", hero), "bar": ("preview-bar.png", bar_strip)}
        for key in args.only or jobs:
            name, make = jobs[key]
            image = make(work)
            image.save(ROOT / name, optimize=True)
            print(f"{name}: {image.width}x{image.height}")
    finally:
        if args.keep:
            shutil.copytree(work, args.keep, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns("*.sock"))
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
