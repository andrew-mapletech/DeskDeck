#!/usr/bin/env python3
"""DeskDeck: a dashboard + shortcut deck for an iPad, served from your Mac.

Run:  python3 server.py
Then open the printed URL on the iPad (same Wi-Fi) and Add to Home Screen.
Only Python's standard library is used.
"""
import glob
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("DESKDECK_PORT", "8770"))
TLS_PORT = int(os.environ.get("DESKDECK_TLS_PORT", str(PORT + 1)))   # the https link (lets the iPad keep its screen on)
CLAUDE_DIR = os.path.expanduser("~/.claude")
TOKEN_FILE = os.path.join(HERE, ".token")
SHORTCUTS_FILE = os.path.join(HERE, "shortcuts.json")


# --------------------------------------------------------------- access key
def load_token():
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE).read().strip()
    tok = secrets.token_urlsafe(12)
    with open(TOKEN_FILE, "w") as f:
        f.write(tok)
    os.chmod(TOKEN_FILE, 0o600)
    return tok


TOKEN = load_token()


def project_name(cwd):
    """Folder name for display; sessions started without a folder show as 'No folder'."""
    if not cwd:
        return "?"
    if "scratch-workspaces" in cwd:
        return "No folder"
    return os.path.basename(cwd.rstrip("/")) or cwd


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def osa(script):
    return run(["osascript", "-e", script]).strip()


# --------------------------------------------------------------- system stats
try:  # read CPU ticks via mach host_statistics(HOST_CPU_LOAD_INFO)
    import ctypes
    _libsys = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    _libsys.mach_host_self.restype = ctypes.c_uint
    _HOST = _libsys.mach_host_self()
except Exception:
    _libsys = None


def cpu_ticks():
    if not _libsys:
        return None
    info = (ctypes.c_uint * 4)()
    count = ctypes.c_uint(4)
    if _libsys.host_statistics(_HOST, 3, ctypes.byref(info), ctypes.byref(count)) != 0:
        return None
    return list(info)


class Stats:
    def __init__(self):
        self.data = {"cpu": 0, "ram": {}, "disk": {}, "net": {"down": 0, "up": 0}, "load": [0, 0, 0]}
        self.cpu_hist = deque(maxlen=60)
        self.net_hist = deque(maxlen=60)
        self._last_net = None
        self._last_ticks = None
        self.last_viewed = 0.0
        self._wake = threading.Event()
        self.memsize = int(run(["sysctl", "-n", "hw.memsize"]) or 0)
        self.model = run(["sysctl", "-n", "hw.model"]).strip()
        self.chip = run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        threading.Thread(target=self._loop, daemon=True).start()

    def _cpu(self):
        """CPU % since the previous sample, read straight from the kernel (no subprocess)."""
        ticks = cpu_ticks()
        if not ticks:
            return self.data["cpu"]
        last, self._last_ticks = self._last_ticks, ticks
        if not last:
            return self.data["cpu"]
        d = [a - b for a, b in zip(ticks, last)]  # user, system, idle, nice
        total = sum(d)
        return round(100 * (total - d[2]) / total, 1) if total > 0 else self.data["cpu"]

    def _ram(self):
        out = run(["vm_stat"])
        page = 16384
        vals = {}
        for line in out.splitlines():
            if "page size of" in line:
                try:
                    page = int(line.split("page size of")[1].split()[0])
                except Exception:
                    pass
            elif ":" in line:
                k, v = line.split(":", 1)
                try:
                    vals[k.strip()] = int(v.strip().rstrip("."))
                except ValueError:
                    pass
        used = (vals.get("Pages active", 0) + vals.get("Pages wired down", 0)
                + vals.get("Pages occupied by compressor", 0)) * page
        total = self.memsize or 1
        return {"used": used, "total": total, "pct": round(used * 100 / total, 1)}

    def _disk(self):
        path = "/System/Volumes/Data" if os.path.exists("/System/Volumes/Data") else "/"
        u = shutil.disk_usage(path)
        return {"used": u.used, "total": u.total, "pct": round(u.used * 100 / u.total, 1)}

    def _net_bytes(self):
        rx = tx = 0
        for line in run(["netstat", "-ibn"]).splitlines():
            p = line.split()
            if len(p) < 10 or not p[0].startswith("en") or not p[2].startswith("<Link"):
                continue
            try:
                rx += int(p[-5])
                tx += int(p[-2])
            except ValueError:
                pass
        return rx, tx, time.time()

    def touch(self):
        """Called whenever the iPad asks for data; wakes the sampler."""
        self.last_viewed = time.time()
        self._wake.set()

    def _loop(self):
        while True:
            # Only sample while someone has the dashboard open (asked in the last 20 s).
            if time.time() - self.last_viewed > 20:
                self._last_net = self._last_ticks = None  # don't average across the idle gap
                self._wake.clear()
                self._wake.wait()
                self._cpu()  # take a first reading so the next one has something to compare to
                time.sleep(1)
            try:
                cpu = self._cpu()
                rx, tx, t = self._net_bytes()
                net = self.data["net"]
                if self._last_net:
                    lrx, ltx, lt = self._last_net
                    dt = max(t - lt, 0.1)
                    net = {"down": max(rx - lrx, 0) / dt, "up": max(tx - ltx, 0) / dt}
                self._last_net = (rx, tx, t)
                self.cpu_hist.append(cpu)
                self.net_hist.append(net["down"])
                self.data = {
                    "cpu": cpu,
                    "ram": self._ram(),
                    "disk": self._disk(),
                    "net": net,
                    "load": [round(x, 2) for x in os.getloadavg()],
                    "cpu_hist": list(self.cpu_hist),
                    "net_hist": list(self.net_hist),
                    "chip": self.chip,
                    "model": self.model,
                }
            except Exception as e:  # keep sampling no matter what
                print("stats error:", e, flush=True)
            time.sleep(2)


# --------------------------------------------------------------- now playing
def app_running(name):
    return run(["pgrep", "-x", name]).strip() != ""


# Browsers we can read via AppleScript. Chromium-based ones use
# `execute <tab> javascript`, Safari uses `do JavaScript ... in <tab>`.
# Both need "Allow JavaScript from Apple Events" turned on (Chromium:
# View > Developer; Safari: Develop menu) to read play state / control playback.
# Without it we still find the tab and show its title.
CHROMIUM_BROWSERS = ("Brave Browser", "Google Chrome", "Microsoft Edge", "Arc", "Vivaldi", "Opera")
BROWSERS = ("Safari",) + CHROMIUM_BROWSERS

# Only tabs on these sites are inspected (keeps it cheap when lots of tabs are open).
MEDIA_HOSTS = ("youtube.com", "youtu.be", "soundcloud.com", "open.spotify.com", "music.apple.com",
               "twitch.tv", "vimeo.com", "bandcamp.com", "deezer.com", "tidal.com", "pandora.com")

_US, _RS = "\x1f", "\x1e"  # field / record separators in osascript output

_DETECT_JS = r"""(function(){try{
var v=Array.prototype.slice.call(document.querySelectorAll('video,audio'));
var p=v.find(function(m){return !m.paused&&!m.ended&&m.readyState>2;});
var m=p||v.find(function(m){return m.currentTime>0;});
if(!m)return 'none';
var md=navigator.mediaSession&&navigator.mediaSession.metadata;
var S=String.fromCharCode(31);
return (p?'playing':'paused')+S+((md&&md.title)||document.title)+S+((md&&md.artist)||'');
}catch(e){return 'error';}})()"""

_FIND_MEDIA = r"""
var v=Array.prototype.slice.call(document.querySelectorAll('video,audio'));
var m=v.find(function(x){return !x.paused&&!x.ended;})||v.find(function(x){return x.currentTime>0;})||v[0];
function btn(s){var b=document.querySelector(s);if(b){b.click();return true;}return false;}
"""

_CONTROL_JS = {
    "playpause": "(function(){" + _FIND_MEDIA + """
        if(!m)return 'none'; if(m.paused){m.play();}else{m.pause();} return 'ok';})()""",
    "next": "(function(){" + _FIND_MEDIA + """
        if(btn('.ytp-next-button, ytmusic-player-bar .next-button, [data-testid="control-button-skip-forward"], [aria-label="Next"], [aria-label="Next track"]'))return 'ok';
        if(m&&m.duration){m.currentTime=m.duration;return 'ok';} return 'none';})()""",
    "prev": "(function(){" + _FIND_MEDIA + """
        if(m&&m.currentTime>3){m.currentTime=0;return 'ok';}
        if(btn('.ytp-prev-button, ytmusic-player-bar .previous-button, [data-testid="control-button-skip-back"], [aria-label="Previous"], [aria-label="Previous track"]'))return 'ok';
        if(m){m.currentTime=0;return 'ok';} return 'none';})()""",
}


def _as_str(s):
    """Quote a Python string as an AppleScript string literal."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _js_cmd(app, tab, js):
    if app == "Safari":
        return f"do JavaScript {_as_str(js)} in {tab}"
    return f"execute {tab} javascript {_as_str(js)}"


def _clean_title(title):
    title = re.sub(r"^\(\d+\)\s*", "", title or "")  # "(10) " unread-notification prefix
    return re.sub(r"\s*[-–]\s*(YouTube Music|YouTube|SoundCloud|Spotify|Twitch)$", "", title).strip()


def _looks_like_playback(url):
    """For tabs we can't run JS in: only count pages that actually play something."""
    if "youtube.com" in url and "music.youtube.com" not in url:
        return any(p in url for p in ("/watch", "/shorts/", "/live/", "/embed/"))
    return True


def _browser_tabs(app):
    """Inspect every media-site tab in `app`. Returns a list of candidate dicts."""
    title_prop = "name" if app == "Safari" else "title"
    host_test = " or ".join(f"u contains {_as_str(h)}" for h in MEDIA_HOSTS)
    script = f'''
    set US to character id 31
    set RS to character id 30
    set out to ""
    tell application "{app}"
        repeat with w in windows
            set wid to id of w
            set ti to 0
            repeat with t in tabs of w
                set ti to ti + 1
                set u to ""
                try
                    set u to (URL of t) as text
                end try
                if {host_test} then
                    try
                        set r to ({_js_cmd(app, "t", _DETECT_JS)}) as text
                    on error
                        set r to "nojs"
                    end try
                    set out to out & wid & US & ti & US & u & US & ({title_prop} of t) & US & r & RS
                end if
            end repeat
        end repeat
    end tell
    return out
    '''
    out = run(["osascript", "-e", script], timeout=6).rstrip("\n")
    found = []
    for rec in out.split(_RS):
        f = rec.split(_US)
        if len(f) < 5:
            continue
        wid, ti, url, tab_title = f[0], f[1], f[2], f[3]
        res = f[4:]
        base = {"app": app, "tab": [wid, ti]}
        if res[0] in ("playing", "paused"):
            title, artist = (res + ["", ""])[1:3]
            found.append(dict(base, state=res[0], title=_clean_title(title) or "Unknown",
                              artist=artist or "Unknown"))
        elif res[0] in ("nojs", "error") and _looks_like_playback(url):
            # No JS access: we know the tab, not whether it's playing.
            title = _clean_title(tab_title)
            artist = "YouTube" if "youtu" in url else app
            if " - " in title:
                artist, title = title.split(" - ", 1)
            found.append(dict(base, state="unknown", title=title or "Unknown", artist=artist, nojs=True))
    return found


def now_playing():
    """Best source wins: anything playing > browser tab we can't read (likely playing) > paused."""
    paused = []
    for app in ("Spotify", "Music"):
        if not app_running(app):
            continue
        out = osa(
            f'tell application "{app}"\n'
            f'  try\n'
            f'    set player_state to (player state as text)\n'
            f'    set track_name to (name of current track)\n'
            f'    set track_artist to (artist of current track)\n'
            f'    return player_state & "|" & track_name & "|" & track_artist\n'
            f'  on error\n'
            f'    return "stopped"\n'
            f'  end try\n'
            f'end tell'
        )
        if out and out != "stopped" and "|" in out:
            state, title, artist = (out.split("|") + ["", ""])[:3]
            item = {"app": app, "state": state, "title": title, "artist": artist}
            if state == "playing":
                return item
            paused.append(item)

    browser_items = []
    for app in BROWSERS:
        if app_running(app):
            browser_items += _browser_tabs(app)
    for item in browser_items:
        if item["state"] == "playing":
            return item

    unknown = [i for i in browser_items if i["state"] == "unknown"]
    rest = unknown + paused + [i for i in browser_items if i["state"] == "paused"]
    return rest[0] if rest else None


def _browser_media_control(np, action):
    js = _CONTROL_JS.get(action)
    if not js or not np.get("tab"):
        return False
    app = np["app"]
    wid, ti = np["tab"]
    tab = f"tab {ti} of (first window whose id is {wid})"
    script = f'''
    tell application "{app}"
        try
            return ({_js_cmd(app, tab, js)}) as text
        on error
            return "false"
        end try
    end tell
    '''
    return run(["osascript", "-e", script], timeout=5).strip() == "ok"


def media(action):
    np = now_playing()
    if action in ("playpause", "next", "prev"):
        if np and np["app"] in BROWSERS:
            _browser_media_control(np, action)
        else:
            app = np["app"] if np else ("Spotify" if app_running("Spotify") else "Music")
            cmds = {"playpause": "playpause", "next": "next track", "prev": "previous track"}
            osa(f'tell application "{app}" to {cmds[action]}')

    if action in ("volup", "voldown", "mute"):
        if action == "mute":
            osa("set volume output muted (not (output muted of (get volume settings)))")
        else:
            delta = 6 if action == "volup" else -6
            osa(f"set volume output volume ((output volume of (get volume settings)) + {delta})")


def volume():
    out = osa("output volume of (get volume settings) & \"|\" & output muted of (get volume settings)")
    try:  # osascript prints e.g. "69, |, false"
        v, m = [p.strip(" ,") for p in out.split("|")]
        return {"level": int(v), "muted": m == "true"}
    except Exception:
        return None


# --------------------------------------------------------------- shortcuts
MOD_MAP = {"cmd": "command down", "command": "command down", "shift": "shift down",
           "opt": "option down", "option": "option down", "alt": "option down",
           "ctrl": "control down", "control": "control down"}
KEY_CODES = {"return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "esc": 53,
             "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126,
             "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
             "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111}


def load_shortcuts():
    try:
        with open(SHORTCUTS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        return {"error": str(e), "buttons": []}


def bed_config(sc=None):
    """The "bed" block of shortcuts.json (the Bed page's album, weather and buttons)."""
    b = (load_shortcuts() if sc is None else sc).get("bed")
    return b if isinstance(b, dict) else {}


def find_button(sc, bid):
    """A button by id: from "buttons", or one written in full under bed.buttons."""
    if not bid:
        return None
    for b in sc.get("buttons", []):
        if isinstance(b, dict) and b.get("id") == bid:
            return b
    for b in bed_config(sc).get("buttons", []):
        if isinstance(b, dict) and b.get("id") == bid:
            return b
    return None


def bed_buttons(sc):
    """The Bed page's four buttons. An id string reuses a button from "buttons"; a missing one is an empty slot."""
    out = []
    for i, b in enumerate(bed_config(sc).get("buttons", [])[:4]):
        if isinstance(b, str):
            b = find_button({"buttons": sc.get("buttons", [])}, b) or {"id": b, "type": "empty"}
        out.append(b if isinstance(b, dict) else {"id": f"bed-{i + 1}", "type": "empty"})
    while len(out) < 4:
        out.append({"id": f"bed-{len(out) + 1}", "type": "empty"})
    return out


def send_keys(combo):
    """combo like 'cmd+shift+4' or 'ctrl+left'."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    key = parts[-1]
    mods = [MOD_MAP[p] for p in parts[:-1] if p in MOD_MAP]
    using = f" using {{{', '.join(mods)}}}" if mods else ""
    if key in KEY_CODES:
        action = f"key code {KEY_CODES[key]}{using}"
    else:
        action = f'keystroke "{key}"{using}'
    osa_checked(f'tell application "System Events" to {action}')


class ShortcutError(Exception):
    pass


def osa_checked(script):
    """Run AppleScript and turn macOS errors into a message the iPad can show."""
    try:
        p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise ShortcutError("macOS is asking for permission. Check the Mac's screen and allow it, "
                            "then try again")
    if p.returncode != 0:
        err = p.stderr.strip()
        if "not allowed to send keystrokes" in err or "(1002)" in err or "assistive access" in err:
            raise ShortcutError("Mac needs Accessibility permission for the app running DeskDeck "
                                "(System Settings > Privacy & Security > Accessibility)")
        raise ShortcutError(err.split("execution error:")[-1].strip() or "AppleScript failed")


def open_checked(args):
    p = subprocess.run(["open", *args], capture_output=True, text=True, timeout=15)
    if p.returncode != 0:
        raise ShortcutError(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "could not open it")


_FRONT_JXA = """
function run(argv) {
    ObjC.import('AppKit');
    var ws = $.NSWorkspace.sharedWorkspace;
    var path = ws.fullPathForApplication(argv[0]);
    if (!path || !path.js) return 'notfound';
    var bid = $.NSBundle.bundleWithPath(path).bundleIdentifier.js;
    var front = ws.frontmostApplication;
    if (!front || front.bundleIdentifier.js !== bid) return 'background';
    if (argv[1] === 'hide') front.hide;
    return 'front';
}
"""


def app_is_front(name, hide=False):
    """True if `name` is the frontmost app; with hide=True it's also hidden (like Cmd+H)."""
    out = run(["osascript", "-l", "JavaScript", "-e", _FRONT_JXA, name, "hide" if hide else ""])
    return out.strip() == "front"


def lock_screen():
    """Lock like Ctrl+Cmd+Q: login screen, display stays on, nothing sleeps or quits."""
    try:
        import ctypes
        ctypes.CDLL("/System/Library/PrivateFrameworks/login.framework/login").SACLockScreenImmediate()
    except Exception:  # Apple removed the call: turn the display off instead (locks if a password is required)
        subprocess.Popen(["pmset", "displaysleepnow"])


# --------------------------------------------------------------- button logos
ICON_DIR = os.path.join(HERE, ".icons")   # cached PNGs; delete the folder to refresh them
ICON_SIZE = 256
_icon_misses = {}  # source -> time it last failed, so a missing site icon isn't refetched every render

_ICON_JXA = """
ObjC.import('AppKit');
function run(argv) {
    var ws = $.NSWorkspace.sharedWorkspace, src = argv[0], size = parseInt(argv[2]);
    if (src[0] !== '/') {
        var p = ws.fullPathForApplication(src);
        if (!p || !p.js) return 'notfound';
        src = p.js;
    }
    if (!$.NSFileManager.defaultManager.fileExistsAtPath(src)) return 'notfound';
    var img = ws.iconForFile(src);
    var rep = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
        null, size, size, 8, 4, true, false, $.NSDeviceRGBColorSpace, 0, 0);
    $.NSGraphicsContext.saveGraphicsState;
    $.NSGraphicsContext.setCurrentContext($.NSGraphicsContext.graphicsContextWithBitmapImageRep(rep));
    img.drawInRectFromRectOperationFraction($.NSMakeRect(0, 0, size, size), $.NSZeroRect, $.NSCompositingOperationSourceOver, 1.0);
    $.NSGraphicsContext.restoreGraphicsState;
    var png = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $());
    return png.writeToFileAtomically(argv[1], true) ? 'ok' : 'fail';
}
"""


def icon_source(btn):
    """Where a button's logo comes from: ('mac', app name or path), ('web', image URL) or None (use the emoji).

    An explicit "logo" wins: an app name, a path to an app/folder/image, or an image URL.
    Otherwise app buttons use the app's icon, url buttons the site's icon (or the "app" they open in),
    and shell buttons that `open` an app or folder use that app's or folder's icon.
    """
    logo = btn.get("logo")
    if logo == "none":
        return None
    if isinstance(logo, str) and logo:
        if logo.startswith(("http://", "https://")):
            return ("web", logo)
        return ("mac", os.path.expanduser(logo) if logo.startswith(("~", "/")) else logo)
    kind = btn.get("type")
    if kind == "app" and btn.get("app"):
        return ("mac", btn["app"])
    if kind == "url":
        if btn.get("app"):
            return ("mac", btn["app"])
        u = urlparse(btn.get("url", ""))
        if u.scheme in ("http", "https") and u.netloc:
            return ("web", f"{u.scheme}://{u.netloc}/apple-touch-icon.png")
    if kind == "shell":
        cmd = btn.get("command", "").strip()
        m = re.fullmatch(r'open\s+-a\s+(?:"([^"]+)"|\'([^\']+)\'|(\S+))', cmd)
        if m:
            return ("mac", next(g for g in m.groups() if g))
        m = re.fullmatch(r'open\s+(?:"([^"]+)"|\'([^\']+)\'|(\S+))', cmd)
        if m:
            path = os.path.expanduser(next(g for g in m.groups() if g))
            if path.startswith("/") and os.path.exists(path):
                return ("mac", path)
    return None


def icon_key(src):
    import hashlib
    return hashlib.sha1(json.dumps(src).encode()).hexdigest()[:12]


def _ssl_ctx():
    import ssl
    ctx = ssl.create_default_context()
    if os.path.exists("/etc/ssl/cert.pem"):   # python.org's Python ships without CA certs until
        ctx.load_verify_locations("/etc/ssl/cert.pem")   # "Install Certificates.command" is run; use macOS's
    return ctx


def _https_json(url, timeout=8):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "DeskDeck"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
        return json.loads(r.read(2_000_000))


def _fetch_image(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "DeskDeck"})
    with urllib.request.urlopen(req, timeout=6, context=_ssl_ctx()) as r:
        if not r.headers.get("Content-Type", "").startswith("image/"):
            return None
        return r.read(2_000_000)


def icon_png(btn):
    """The button's logo as image bytes (cached in .icons/), or None."""
    src = icon_source(btn)
    if not src:
        return None
    os.makedirs(ICON_DIR, exist_ok=True)
    path = os.path.join(ICON_DIR, icon_key(src) + ".png")
    if os.path.exists(path):
        return open(path, "rb").read()
    if time.time() - _icon_misses.get(src, 0) < 600:
        return None
    kind, val = src
    data = None
    try:
        if kind == "mac" and val.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
            data = open(val, "rb").read()
        elif kind == "mac":
            tmp = path + ".tmp.png"
            if run(["osascript", "-l", "JavaScript", "-e", _ICON_JXA, val, tmp, str(ICON_SIZE)], 15).strip() == "ok":
                data = open(tmp, "rb").read()
                os.remove(tmp)
        else:
            data = _fetch_image(val)
            if not data and val.endswith("/apple-touch-icon.png"):  # fall back to the site's favicon
                data = _fetch_image(val[:-len("apple-touch-icon.png")] + "favicon.ico")
    except Exception:
        data = None
    if not data:
        _icon_misses[src] = time.time()
        return None
    with open(path, "wb") as f:
        f.write(data)
    return data


def run_shortcut(btn):
    kind = btn.get("type")
    if kind == "lock":
        lock_screen()
    elif kind == "keys":
        send_keys(btn["keys"])
    elif kind == "app":  # press once to bring it forward, again to hide it
        if not app_is_front(btn["app"], hide=True):
            open_checked(["-a", btn["app"]])
    elif kind == "url":  # optional "app" opens the link in that app instead of the default browser
        open_checked((["-a", btn["app"]] if btn.get("app") else []) + [btn["url"]])
    elif kind == "shortcut":  # an Apple Shortcuts shortcut, by name
        name = btn["shortcut"]
        if name not in run(["shortcuts", "list"]).splitlines():
            raise ShortcutError(f'No shortcut named "{name}" in the Shortcuts app on the Mac')
        subprocess.Popen(["shortcuts", "run", name])
    elif kind == "shell":  # only commands written in shortcuts.json on the Mac
        subprocess.Popen(btn["command"], shell=True, cwd=os.path.expanduser("~"))
    elif kind == "text":
        osa_checked('tell application "System Events" to keystroke ' + json.dumps(btn["text"]))
    elif kind == "ipad":
        raise ShortcutError("this button runs on the iPad, not the Mac")
    elif kind == "refresh-photos":   # copy the Bed page's album again now, to pick up edited photos
        if not bed_config().get("album"):
            raise ShortcutError('set "album" under "bed" in shortcuts.json first')
        PHOTOS.refresh()
    else:
        raise ShortcutError(f"unknown shortcut type {kind!r}")


# --------------------------------------------------------------- Bed page: weather
WEATHER_LOC_FILE = os.path.join(HERE, ".weather-loc.json")   # the Mac's location from its IP, cached a day


class Weather:
    """Open-Meteo forecast (free, no key) for bed.city, bed.lat/lon, or the Mac's location from its IP."""

    def __init__(self):
        self.data = {"error": "loading weather…"}
        self._key = None    # the location/unit settings the current data is for
        self._loc = None    # (lat, lon, city) for _key
        self._next = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def _location(self, cfg):
        if cfg.get("lat") is not None and cfg.get("lon") is not None:
            return float(cfg["lat"]), float(cfg["lon"]), str(cfg.get("city") or "")
        if cfg.get("city"):
            from urllib.parse import quote
            r = (_https_json("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + quote(str(cfg["city"])))
                 .get("results") or [])
            if not r:
                raise ValueError(f'no place called "{cfg["city"]}"')
            return r[0]["latitude"], r[0]["longitude"], r[0].get("name") or cfg["city"]
        try:
            c = json.load(open(WEATHER_LOC_FILE))
            if time.time() - c["t"] < 86400:
                return c["lat"], c["lon"], c["city"]
        except Exception:
            pass
        d = _https_json("https://ipwho.is/")
        if not d.get("success"):
            raise ValueError("couldn't find this Mac's location")
        c = {"t": time.time(), "lat": d["latitude"], "lon": d["longitude"], "city": d.get("city") or ""}
        with open(WEATHER_LOC_FILE, "w") as f:
            json.dump(c, f)
        return c["lat"], c["lon"], c["city"]

    def _fetch(self, cfg):
        from urllib.parse import urlencode
        if not self._loc:
            self._loc = self._location(cfg)
        lat, lon, city = self._loc
        units = "fahrenheit" if str(cfg.get("units", "")).lower().startswith("f") else "celsius"
        d = _https_json("https://api.open-meteo.com/v1/forecast?" + urlencode({
            "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 2,
            "temperature_unit": units,
            "current": "temperature_2m,apparent_temperature,weather_code,is_day",
            "daily": "temperature_2m_max,temperature_2m_min",
            "hourly": "temperature_2m,weather_code,is_day"}))
        cur, day, hr = d["current"], d["daily"], d["hourly"]
        hour_now = cur["time"][:13]   # local time, e.g. "2026-12-06T21"
        nxt = [i for i, t in enumerate(hr["time"]) if t[:13] > hour_now][:6]
        return {
            "city": city, "unit": "°F" if units == "fahrenheit" else "°C",
            "temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
            "code": cur["weather_code"], "is_day": bool(cur["is_day"]),
            "hi": round(day["temperature_2m_max"][0]), "lo": round(day["temperature_2m_min"][0]),
            "next_hours": [{"t": hr["time"][i][11:16], "temp": round(hr["temperature_2m"][i]),
                            "code": hr["weather_code"][i], "is_day": bool(hr["is_day"][i])} for i in nxt],
            "updated": time.time(), "error": None,
        }

    def _loop(self):
        while True:
            cfg = bed_config()
            key = json.dumps({k: cfg.get(k) for k in ("city", "lat", "lon", "units")}, sort_keys=True)
            if key != self._key:
                self._key, self._loc, self._next = key, None, 0
            if time.time() >= self._next:
                try:
                    self.data = self._fetch(cfg)
                    self._next = time.time() + 900
                except Exception as e:
                    print("weather error:", e, flush=True)
                    if self.data.get("temp") is None or time.time() - self.data.get("updated", 0) > 3 * 3600:
                        self.data = {"error": f"weather unavailable ({e})"}
                    self._next = time.time() + 120
            time.sleep(10)


# --------------------------------------------------------------- Bed page: photo slideshow
PHOTO_DIR = os.path.join(HERE, ".photos")   # resized JPEGs exported from the Photos album
PHOTO_MANIFEST = os.path.join(PHOTO_DIR, "index.json")
VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".3gp")

_PHOTOS_LIST = """
on findIn(c, n)
    tell application "Photos"
        repeat with a in (albums of c)
            if name of a is n then return contents of a
        end repeat
        repeat with f in (folders of c)
            set r to my findIn(contents of f, n)
            if r is not missing value then return r
        end repeat
    end tell
    return missing value
end findIn

on run argv
    set n to item 1 of argv
    set found to missing value
    tell application "Photos"
        repeat with a in albums
            if name of a is n then
                set found to contents of a
                exit repeat
            end if
        end repeat
        if found is missing value then
            repeat with f in folders
                set found to my findIn(contents of f, n)
                if found is not missing value then exit repeat
            end repeat
        end if
        if found is missing value then return "ERR:notfound"
        set ids to id of media items of found
        set fns to filename of media items of found
    end tell
    set out to {}
    repeat with i from 1 to count of ids
        set end of out to (item i of ids) & tab & (item i of fns)
    end repeat
    set AppleScript's text item delimiters to linefeed
    return out as text
end run
"""

# argv: a temp folder, then media item ids; item k is exported into <folder>/<k>
_PHOTOS_EXPORT = """
on run argv
    set dest to item 1 of argv
    repeat with k from 2 to count of argv
        set f to (POSIX file (dest & "/" & (k - 1))) as alias
        set theId to item k of argv
        tell application "Photos"
            try
                with timeout of 300 seconds
                    export {media item id theId} to f without using originals
                end timeout
            end try
        end tell
    end repeat
    return "ok"
end run
"""


class Photos:
    """Keeps .photos/ in step with the Photos album named in bed.album; the iPad shows it as a slideshow.

    New and removed photos are picked up every 3 hours. Photos doesn't tell other apps when a photo was edited,
    so every night at 11 PM (or when the Refresh photos button is pressed) the whole album is copied again.
    Each copy is named after a hash of its contents, so an edited photo gets a new name and the iPad can't keep
    showing a cached old version.
    """
    FULL_HOUR = 23

    def __init__(self):
        self.keys, self.ver, self.error, self.syncing, self.progress = [], "", None, False, None
        self._album, self._next = None, 0
        self._full_at = self._next_full_time()
        self._want_full = False
        self._wake = threading.Event()
        m = self._manifest()
        self._publish(m, m["order"])
        threading.Thread(target=self._loop, daemon=True).start()

    def refresh(self):
        """Copy the whole album again now (picks up edits)."""
        self._want_full = True
        self._wake.set()

    @classmethod
    def _next_full_time(cls):
        from datetime import timedelta
        now = datetime.now()
        t = now.replace(hour=cls.FULL_HOUR, minute=0, second=0, microsecond=0)
        return (t if t > now else t + timedelta(days=1)).timestamp()

    @staticmethod
    def _manifest():
        try:
            m = json.load(open(PHOTO_MANIFEST, encoding="utf-8"))
            if isinstance(m.get("items"), dict) and isinstance(m.get("order"), list):
                return m
        except Exception:
            pass
        return {"album": None, "items": {}, "order": []}

    @staticmethod
    def _save(m):
        tmp = PHOTO_MANIFEST + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f)
        os.replace(tmp, PHOTO_MANIFEST)

    @staticmethod
    def _drop(m, key):
        """Delete a photo file unless another item in the album still uses it."""
        if key and key not in m["items"].values():
            try:
                os.remove(os.path.join(PHOTO_DIR, key + ".jpg"))
            except OSError:
                pass

    def _publish(self, m, order):
        import hashlib
        self.keys = [m["items"][i] for i in order if i in m["items"]]
        self.ver = hashlib.sha1(",".join(self.keys).encode()).hexdigest()[:12]

    @staticmethod
    def _osa(script, args, timeout):
        try:
            p = subprocess.run(["osascript", "-e", script, *args], capture_output=True,
                               encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return "", "timed out (is macOS asking for permission on the Mac?)"
        if p.returncode != 0:
            err = p.stderr.strip()
            if "-1743" in err or "Not authorized" in err:
                return "", ("Allow DeskDeck to control Photos: System Settings → Privacy & Security → "
                            "Automation → Python → Photos")
            return "", err.split("execution error:")[-1].strip() or "Photos didn't answer"
        return p.stdout.strip(), None

    def status(self, album):
        return {"album": album, "ver": self.ver, "count": len(self.keys), "progress": self.progress,
                "syncing": self.syncing or (bool(album) and album != self._album), "error": self.error}

    def _loop(self):
        self._wake.wait(15)
        while True:
            self._wake.clear()
            album = bed_config().get("album")
            full = self._want_full or time.time() >= self._full_at
            if album and (full or album != self._album or time.time() >= self._next):
                if full:
                    self._want_full, self._full_at = False, self._next_full_time()
                try:
                    self._sync(album, full)
                except Exception as e:
                    print("photos error:", e, flush=True)
                    self.error = f"photo sync failed ({e})"
                self._album, self._next = album, time.time() + 3 * 3600
            self._wake.wait(30)

    def _sync(self, album, full=False):
        import hashlib
        import tempfile
        self.syncing = True
        was_running = app_running("Photos")
        try:
            out, err = self._osa(_PHOTOS_LIST, [album], 180)
            if err:
                self.error = err
                return
            if out == "ERR:notfound":
                self.error = f'No album called "{album}" in Photos on the Mac'
                return
            ids = [pid for pid, _, fn in (line.partition("\t") for line in out.splitlines())
                   if pid and not fn.lower().endswith(VIDEO_EXT)]
            os.makedirs(PHOTO_DIR, exist_ok=True)
            for f in os.listdir(PHOTO_DIR):   # left over from an interrupted copy
                if f.startswith(".tmp-"):
                    os.remove(os.path.join(PHOTO_DIR, f))
            m = self._manifest()
            if m["album"] != album:   # a different album: start over
                old = list(m["items"].values())
                m = {"album": album, "items": {}, "order": []}
                for k in old:
                    self._drop(m, k)
            keep = set(ids)
            for pid in [p for p in m["items"] if p not in keep]:   # removed from the album
                self._drop(m, m["items"].pop(pid))
            m["order"] = ids
            self._save(m)
            self._publish(m, ids)
            self.error = None
            todo = ids if full else [pid for pid in ids if pid not in m["items"]]
            self.progress = [0, len(todo)] if todo else None
            for s in range(0, len(todo), 10):
                batch = todo[s:s + 10]
                tmp = tempfile.mkdtemp(prefix="deskdeck-photos-")
                try:
                    for k in range(1, len(batch) + 1):
                        os.mkdir(os.path.join(tmp, str(k)))
                    _, err = self._osa(_PHOTOS_EXPORT, [tmp, *batch], 300 * len(batch) + 60)
                    if err:
                        self.error = err
                        return
                    for k, pid in enumerate(batch, 1):
                        files = sorted(os.listdir(os.path.join(tmp, str(k))))
                        src = next((f for f in files if not f.lower().endswith(VIDEO_EXT)), None)
                        if not src:
                            continue   # couldn't be exported: an existing copy stays
                        fd, out_jpg = tempfile.mkstemp(prefix=".tmp-", suffix=".jpg", dir=PHOTO_DIR)
                        os.close(fd)
                        p = subprocess.run(["sips", "-Z", "2048", "-s", "format", "jpeg", "-s", "formatOptions", "82",
                                            os.path.join(tmp, str(k), src), "--out", out_jpg],
                                           capture_output=True, timeout=60)
                        if p.returncode != 0 or not os.path.getsize(out_jpg):
                            os.remove(out_jpg)
                            continue
                        key = hashlib.sha1(open(out_jpg, "rb").read()).hexdigest()[:12]
                        os.replace(out_jpg, os.path.join(PHOTO_DIR, key + ".jpg"))
                        old, m["items"][pid] = m["items"].get(pid), key
                        if old != key:
                            self._drop(m, old)   # the photo was edited: remove the old copy
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
                self.progress = [min(s + 10, len(todo)), len(todo)]
                self._save(m)
                self._publish(m, ids)
        finally:
            if not was_running and app_running("Photos"):
                osa('tell application "Photos" to quit')
            self.syncing, self.progress = False, None


# --------------------------------------------------------------- Claude Code
class Claude:
    """Reads Claude Code's local files and live hook events."""

    def __init__(self):
        self.events = deque(maxlen=60)
        self.live = {}  # session_id -> {state, tool, detail, cwd, ts, message}
        self._file_cache = {}  # path -> (mtime, size, parsed)
        self.lock = threading.Lock()

    # ---- hook events (POSTed by hook.sh)
    def on_hook(self, ev):
        name = ev.get("hook_event_name", "?")
        sid = ev.get("session_id", "?")
        now = time.time()
        with self.lock:
            s = self.live.setdefault(sid, {"cwd": ev.get("cwd"), "state": "idle"})
            s["ts"] = now
            s["cwd"] = ev.get("cwd") or s.get("cwd")
            s["transcript"] = ev.get("transcript_path") or s.get("transcript")
            detail = ""
            if name == "UserPromptSubmit":
                s["state"], s["message"] = "working", ""
            elif name == "PreToolUse":
                ti = ev.get("tool_input") or {}
                detail = ti.get("file_path") or ti.get("command") or ti.get("pattern") or ti.get("url") or ""
                detail = os.path.basename(detail) if ti.get("file_path") else str(detail)[:80]
                s["state"], s["tool"], s["detail"], s["message"] = "working", ev.get("tool_name"), detail, ""
            elif name == "Notification":
                s["state"], s["message"] = "waiting", ev.get("message", "Needs your attention")
                detail = s["message"]
            elif name == "Stop":
                s["state"], s["tool"], s["message"] = "done", None, ""
            elif name == "SessionEnd":
                s["state"] = "ended"
            elif name == "SessionStart":
                s["state"] = "idle"
            self.events.appendleft({"ts": now, "event": name, "session": sid[:8],
                                    "project": project_name(s.get("cwd")),
                                    "tool": ev.get("tool_name"), "detail": detail})

    # ---- transcripts
    def _parse(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        cached = self._file_cache.get(path)
        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return cached[2]
        msgs, cwd, last_ts, model = {}, None, None, None
        custom_title = ai_title = last_prompt = None
        wanted = ('"assistant"', '"user"', '"ai-title"', '"custom-title"', '"last-prompt"')
        with open(path, errors="ignore") as f:
            for line in f:
                if not any(w in line for w in wanted):
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                t = d.get("type")
                if t == "custom-title":  # the name you gave the session (or the app set)
                    custom_title = d.get("customTitle") or custom_title
                    continue
                if t == "ai-title":
                    ai_title = d.get("aiTitle") or ai_title
                    continue
                if t == "last-prompt":
                    last_prompt = d.get("lastPrompt") or last_prompt
                    continue
                if d.get("cwd"):
                    cwd = d["cwd"]
                if d.get("timestamp"):
                    last_ts = d["timestamp"]
                if t == "assistant":
                    m = d.get("message") or {}
                    u = m.get("usage")
                    if not u:
                        continue
                    model = m.get("model") or model
                    mid = m.get("id") or d.get("uuid")
                    msgs[mid] = (d.get("timestamp"), m.get("model"), u)  # last write wins (streaming)
        prompt = " ".join((last_prompt or "").split())
        title = custom_title or ai_title or (prompt[:60] + ("…" if len(prompt) > 60 else "") if prompt else None)
        parsed = {"msgs": msgs, "title": title, "cwd": cwd, "last_ts": last_ts,
                  "model": model, "last_prompt": prompt, "mtime": st.st_mtime}
        self._file_cache[path] = (st.st_mtime, st.st_size, parsed)
        return parsed

    @staticmethod
    def _ts(s):
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0

    def running_pids(self):
        alive = {}
        for f in glob.glob(os.path.join(CLAUDE_DIR, "sessions", "*.json")):
            try:
                d = json.load(open(f))
                os.kill(int(d["pid"]), 0)
                alive[d["sessionId"]] = d
            except Exception:
                continue
        return alive

    # ---- plan limits (5-hour and weekly)
    _plan_cache = (0, None)

    def _plan_usage(self):
        """Claude Code's own cached copy of your plan limits, from ~/.claude.json.
        It is refreshed by Claude Code (e.g. when you run /usage), so it can be old."""
        path = os.path.expanduser("~/.claude.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None
        if self._plan_cache[0] != mtime:
            try:
                with open(path) as f:
                    cu = json.load(f).get("cachedUsageUtilization") or {}
            except Exception:
                cu = {}
            self._plan_cache = (mtime, cu)
        return self._plan_cache[1] or None

    def limits(self, msg_times, now):
        cu = self._plan_usage() or {}
        util = cu.get("utilization") or {}
        fetched = (cu.get("fetchedAtMs") or 0) / 1000

        def cached(key):
            u = util.get(key) or {}
            return self._ts(u.get("resets_at") or ""), u.get("utilization")

        # 5-hour window: use Claude's exact reset if it's still ahead, otherwise rebuild the
        # windows from your message times (a window starts at the first message after the last one ended).
        five_reset, five_pct = cached("five_hour")
        five = {"resets_at": None, "pct": None, "exact": False}
        if five_reset > now:
            five.update(resets_at=five_reset, pct=five_pct, exact=True)
        else:
            end = five_reset or 0
            for t in sorted(x for x in msg_times if x):
                if t >= end:
                    end = t + 5 * 3600
            if end > now:
                five["resets_at"] = end

        # Weekly: resets at the same time every week, so roll Claude's last known reset forward.
        week_reset, week_pct = cached("seven_day")
        week = {"resets_at": None, "pct": None, "exact": False}
        if week_reset:
            fresh = week_reset > now
            while week_reset <= now:
                week_reset += 7 * 86400
            week.update(resets_at=week_reset, pct=week_pct if fresh else None, exact=True)
        return {"five_hour": five, "weekly": week, "fetched_at": fetched or None}

    def snapshot(self):
        now = time.time()
        files = [p for p in glob.glob(os.path.join(CLAUDE_DIR, "projects", "*", "*.jsonl"))
                 if now - os.path.getmtime(p) < 86400 * 7]
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        win5 = now - 5 * 3600
        week = now - 7 * 86400
        tot = {"5h": self._z(), "today": self._z(), "week": self._z()}
        by_model = {}
        sessions = []
        running = self.running_pids()
        # A session can have copies in two project folders (e.g. after moving folders):
        # count each reply once, and show each session once (its newest file).
        all_msgs, newest = {}, {}
        for p in files:
            parsed = self._parse(p)
            if not parsed:
                continue
            all_msgs.update(parsed["msgs"])
            sid = os.path.splitext(os.path.basename(p))[0]
            if sid not in newest or parsed["mtime"] > newest[sid]["mtime"]:
                newest[sid] = parsed
        for ts, model, u in all_msgs.values():
            t = self._ts(ts or "")
            if t < week:
                continue
            self._add(tot["week"], u)
            if t >= midnight:
                self._add(tot["today"], u)
                self._add(by_model.setdefault(self._short(model), self._z()), u)
            if t >= win5:
                self._add(tot["5h"], u)
        for sid, parsed in newest.items():
            last = self._ts(parsed["last_ts"] or "")
            if sid in running or now - last < 3 * 3600:
                live = self.live.get(sid, {})
                state = live.get("state")
                if not state:
                    state = "running" if sid in running else "idle"
                if sid not in running and state not in ("waiting",):
                    state = "closed" if now - last > 600 else state
                sessions.append({
                    "id": sid[:8],
                    "title": parsed["title"] or "New session",
                    "prompt": parsed["last_prompt"][:140],
                    "project": project_name(parsed["cwd"] or live.get("cwd")),
                    "model": self._short(parsed["model"]),
                    "last": max(last, live.get("ts", 0)),
                    "state": state,
                    "tool": live.get("tool"),
                    "detail": live.get("detail"),
                    "message": live.get("message"),
                    "running": sid in running,
                    "kind": running.get(sid, {}).get("entrypoint"),
                })
        sessions.sort(key=lambda s: (s["state"] != "waiting", not s["running"], -s["last"]))
        limits = self.limits([self._ts(ts or "") for ts, _, _ in all_msgs.values()], now)
        # tokens used inside each limit's current window
        for key, span in (("five_hour", 5 * 3600), ("weekly", 7 * 86400)):
            lim = limits[key]
            start = (lim["resets_at"] - span) if lim["resets_at"] else now
            acc = self._z()
            for ts, _, u in all_msgs.values():
                if self._ts(ts or "") >= start:
                    self._add(acc, u)
            lim["tokens"] = acc
        return {
            "usage": tot, "by_model": by_model, "limits": limits,
            "sessions": sessions[:12], "events": list(self.events)[:25],
            "waiting": [s for s in sessions if s["state"] == "waiting"],
            "hooks_seen": len(self.events) > 0,
        }

    @staticmethod
    def _z():
        return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "messages": 0}

    @staticmethod
    def _add(acc, u):
        acc["input"] += u.get("input_tokens", 0) or 0
        acc["output"] += u.get("output_tokens", 0) or 0
        acc["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
        acc["cache_write"] += u.get("cache_creation_input_tokens", 0) or 0
        acc["messages"] += 1

    @staticmethod
    def _short(model):
        if not model:
            return "?"
        for k in ("opus", "sonnet", "haiku", "fable"):
            if k in model:
                return k.capitalize()
        return model


STATS = Stats()
CLAUDE = Claude()
WEATHER = Weather()
PHOTOS = Photos()
_np_cache = {"t": 0, "v": None, "vol": None}


def button_view(b):
    """What the iPad needs to draw a button."""
    src = icon_source(b)
    v = {**{k: b.get(k) for k in ("id", "label", "icon", "color", "type")},
         "logo": icon_key(src) if src else None,
         "logoWeb": bool(src) and src[0] == "web"}
    if b.get("type") == "ipad":   # opened by the iPad itself, e.g. shortcuts://run-shortcut?name=Lock%20iPad
        v["url"] = b.get("url")
    return v


def state():
    if time.time() - _np_cache["t"] > 3:
        _np_cache.update(t=time.time(), v=now_playing(), vol=volume())
    sc = load_shortcuts()
    return {
        "time": time.time(),
        "host": socket.gethostname().replace(".local", ""),
        "stats": STATS.data,
        "media": _np_cache["v"],
        "volume": _np_cache["vol"],
        "claude": CLAUDE.snapshot(),
        "shortcuts": [button_view(b) for b in sc.get("buttons", [])],
        "shortcuts_error": sc.get("error"),
        "bed": {
            "buttons": [button_view(b) for b in bed_buttons(sc)],
            "weather": WEATHER.data,
            "photos": PHOTOS.status(bed_config(sc).get("album")),
        },
    }


# --------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "DeskDeck"

    def log_message(self, fmt, *args):
        pass

    def setup(self):
        import ssl
        if isinstance(self.request, ssl.SSLSocket):   # TLS handshake here, in this connection's own thread
            self.request.settimeout(15)
            self.request.do_handshake()
            self.request.settimeout(None)
        super().setup()

    def _send(self, code, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        headers = {"Cache-Control": "no-store", **(headers or {})}
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _authed(self, q):
        if q.get("k", [""])[0] == TOKEN:
            return True
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return "dd" in c and secrets.compare_digest(c["dd"].value, TOKEN)

    def _local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            if not self._authed(q):
                return self._send(401, "<h2 style='font-family:sans-serif'>Open the link printed by "
                                       "server.py on your Mac (it includes the access key).</h2>",
                                  "text/html")
            # the manifest link carries the key, so a Home Screen icon opens with it (the app has its own cookies)
            html = open(os.path.join(HERE, "index.html"), "rb").read().replace(
                b'href="/manifest.json"', f'href="/manifest.json?k={TOKEN}"'.encode())
            return self._send(200, html, "text/html; charset=utf-8", {
                "Set-Cookie": f"dd={TOKEN}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"})
        if u.path == "/DeskDeck.crt":   # the public certificate the iPad installs; never the private key
            if not os.path.exists(CA_DER):
                return self._send(404, '{"error":"https is off"}')
            return self._send(200, open(CA_DER, "rb").read(), "application/x-x509-ca-cert",
                              {"Access-Control-Allow-Origin": "*"})
        if u.path == "/setup":
            if not self._authed(q):
                return self._send(401, "<h2 style='font-family:sans-serif'>Open the setup link printed by "
                                       "server.py on your Mac (it includes the access key).</h2>", "text/html")
            return self._send(200, setup_page(LAN_IP), "text/html; charset=utf-8", {
                "Set-Cookie": f"dd={TOKEN}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"})
        if u.path == "/manifest.json":
            return self._send(200, json.dumps({
                "name": "DeskDeck", "short_name": "DeskDeck", "display": "standalone",
                "background_color": "#000000", "theme_color": "#000000",
                "start_url": f"/?k={TOKEN}" if self._authed(q) else "/", "scope": "/"}))
        if u.path == "/api/state":
            if not self._authed(q):
                return self._send(401, '{"error":"unauthorized"}')
            STATS.touch()
            return self._send(200, json.dumps(state()))
        if u.path == "/api/icon":   # ?id=<button id>&v=<key>; v changes when the logo's source does
            if not self._authed(q):
                return self._send(401, '{"error":"unauthorized"}')
            btn = find_button(load_shortcuts(), q.get("id", [""])[0])
            data = icon_png(btn) if btn else None
            if not data:
                return self._send(404, '{"error":"no logo"}')
            ctype = "image/png" if data[:4] == b"\x89PNG" else "image/x-icon" if data[:4] == b"\0\0\1\0" else "image/jpeg"
            return self._send(200, data, ctype, {"Cache-Control": "private, max-age=604800"})
        if u.path == "/api/photos":   # the Bed page slideshow's photos, in album order
            if not self._authed(q):
                return self._send(401, '{"error":"unauthorized"}')
            return self._send(200, json.dumps({"ver": PHOTOS.ver, "keys": PHOTOS.keys}))
        if u.path == "/api/photo":   # ?n=<key>
            if not self._authed(q):
                return self._send(401, '{"error":"unauthorized"}')
            key = q.get("n", [""])[0]
            path = os.path.join(PHOTO_DIR, key + ".jpg")
            if not re.fullmatch(r"[0-9a-f]{12}", key) or not os.path.exists(path):
                return self._send(404, '{"error":"no such photo"}')
            return self._send(200, open(path, "rb").read(), "image/jpeg",
                              {"Cache-Control": "private, max-age=604800"})
        self._send(404, '{"error":"not found"}')

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(n, 1_000_000)) if n else b""
        if u.path == "/api/hook":
            if not self._local():  # hooks only come from this Mac
                return self._send(403, '{"error":"local only"}')
            try:
                CLAUDE.on_hook(json.loads(raw or b"{}"))
            except ValueError:
                pass
            return self._send(200, "{}")
        if not self._authed(q):
            return self._send(401, '{"error":"unauthorized"}')
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        try:
            if u.path == "/api/run":
                btn = find_button(load_shortcuts(), body.get("id"))
                if not btn or btn.get("type") == "empty":
                    return self._send(404, '{"error":"no such shortcut"}')
                run_shortcut(btn)
            elif u.path == "/api/media":
                media(body.get("action", ""))
                _np_cache["t"] = 0
            else:
                return self._send(404, '{"error":"not found"}')
        except Exception as e:
            return self._send(500, json.dumps({"error": str(e)}))
        self._send(200, '{"ok":true}')


# --------------------------------------------------------------- https
# Safari only lets a page keep the screen on (Wake Lock) when it's served over https. DeskDeck makes its own
# certificate authority once (the iPad trusts it after a one-time install from /setup) and a certificate for
# this Mac signed by it, renewed by itself when the Mac's address changes or it nears expiry.
TLS_DIR = os.path.join(HERE, ".tls")
OPENSSL = "/usr/bin/openssl"   # ships with macOS
CA_PEM, CA_KEY, CA_DER = (os.path.join(TLS_DIR, f) for f in ("ca.pem", "ca.key", "DeskDeck.crt"))
SRV_PEM, SRV_KEY, SRV_META = (os.path.join(TLS_DIR, f) for f in ("server.pem", "server.key", "server.json"))
_TLS_CNF = """[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[srv]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = {sans}
authorityKeyIdentifier = keyid, issuer
"""


def host_name():
    return socket.gethostname().replace(".local", "")


def mdns_name():
    """This Mac's Bonjour name, e.g. Andrews-Mac-mini.local (stays the same when its IP address changes)."""
    return (run(["scutil", "--get", "LocalHostName"]).strip() or host_name()) + ".local"


def ensure_tls(ip):
    """(cert, key) paths for the https server, made or renewed as needed; None if openssl isn't usable."""
    def ossl(*args):
        p = subprocess.run([OPENSSL, *args], capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            raise RuntimeError((p.stderr.strip().splitlines() or ["openssl failed"])[-1])

    want = {"names": sorted({mdns_name().lower(), "localhost"}), "ips": sorted({ip, "127.0.0.1"})}
    try:
        os.makedirs(TLS_DIR, mode=0o700, exist_ok=True)
        cnf = os.path.join(TLS_DIR, "openssl.cnf")
        with open(cnf, "w") as f:
            f.write(_TLS_CNF.format(sans=", ".join([f"DNS:{n}" for n in want["names"]] +
                                                   [f"IP:{i}" for i in want["ips"]])))
        if not (os.path.exists(CA_PEM) and os.path.exists(CA_KEY)):
            ossl("req", "-x509", "-new", "-nodes", "-newkey", "rsa:2048", "-sha256", "-days", "3650",
                 "-keyout", CA_KEY, "-out", CA_PEM, "-subj", f"/CN=DeskDeck {host_name()} local CA",
                 "-config", cnf, "-extensions", "ca")
            ossl("x509", "-in", CA_PEM, "-outform", "der", "-out", CA_DER)
            for f in (SRV_PEM, SRV_META):
                if os.path.exists(f):
                    os.remove(f)
        try:
            meta = json.load(open(SRV_META))
        except Exception:
            meta = {}
        if not os.path.exists(SRV_PEM) or meta.get("sans") != want or time.time() > meta.get("expires", 0) - 30 * 86400:
            csr = os.path.join(TLS_DIR, "server.csr")
            ossl("req", "-new", "-nodes", "-newkey", "rsa:2048", "-sha256", "-keyout", SRV_KEY, "-out", csr,
                 "-subj", f"/CN={mdns_name()}", "-config", cnf)
            # 800 days: iPadOS refuses server certificates valid for longer than 825
            ossl("x509", "-req", "-in", csr, "-CA", CA_PEM, "-CAkey", CA_KEY, "-sha256", "-days", "800",
                 "-set_serial", str(int.from_bytes(os.urandom(8), "big")), "-out", SRV_PEM,
                 "-extfile", cnf, "-extensions", "srv")
            os.remove(csr)
            with open(SRV_META, "w") as f:
                json.dump({"sans": want, "expires": time.time() + 800 * 86400}, f)
        for f in (CA_KEY, SRV_KEY):
            os.chmod(f, 0o600)
        return SRV_PEM, SRV_KEY
    except Exception as e:
        print(f"https is off ({e}); the iPad can't keep its screen on without it", flush=True)
        return None


_SETUP_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>DeskDeck setup</title>
<style>
  body { margin: 0; background: #0b0b10; color: #f4f2ef; font: 17px/1.5 -apple-system, system-ui, sans-serif; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 22px 60px; }
  h1 { font-size: 28px; margin: 0 0 6px; } p { color: rgba(255,255,255,.7); margin: 0 0 14px; }
  ol { padding: 0; margin: 24px 0 0; list-style: none; counter-reset: s; }
  li { counter-increment: s; position: relative; padding: 16px 18px 16px 58px; margin-bottom: 12px;
       background: rgba(255,255,255,.05); border: 1px solid rgba(255,255,255,.1); border-radius: 18px; }
  li::before { content: counter(s); position: absolute; left: 16px; top: 15px; width: 28px; height: 28px;
       border-radius: 50%; background: #ffa94d; color: #1b1206; font-weight: 700; text-align: center; line-height: 28px; }
  b { color: #fff; } small { color: rgba(255,255,255,.55); }
  a.btn { display: inline-block; margin-top: 10px; padding: 10px 18px; border-radius: 999px; background: #f4f2ef;
       color: #0b0b10; font-weight: 600; text-decoration: none; }
  a.alt { color: #6aa8ff; word-break: break-all; }
  #trust { font-weight: 600; } #trust.ok { color: #4cd98a; } #trust.no { color: #ffc04d; }
</style></head><body><main>
<h1>Keep the iPad's screen on</h1>
<p>Safari only lets DeskDeck keep the screen on over a secure link. Do this once, in <b>Safari</b> on the iPad.</p>
<ol>
  <li><b>Download DeskDeck's certificate.</b> Tap <b>Allow</b>, then <b>Close</b>.<br>
    <a class="btn" href="/DeskDeck.crt">Download certificate</a></li>
  <li><b>Install it.</b> Open <b>Settings → General → VPN &amp; Device Management</b>, tap
    <b>DeskDeck {host} local CA</b>, then <b>Install</b>.</li>
  <li><b>Trust it.</b> Open <b>Settings → General → About → Certificate Trust Settings</b> and turn on
    <b>DeskDeck {host} local CA</b>.<br><span id="trust" class="no">Checking…</span></li>
  <li><b>Open the secure link</b>, then tap <b>Share → Add to Home Screen</b>. Delete the old DeskDeck icon.<br>
    <a class="btn" href="{link}">Open secure DeskDeck</a><br>
    <small>If that doesn't open, try <a class="alt" href="{link_ip}">this link with the Mac's address</a>.</small></li>
  <li>In <b>Settings → Display &amp; Brightness → Auto-Lock</b>, choose a short time such as <b>1 Minute</b>.
    DeskDeck keeps the screen on while it's open; when the iPad is locked, the screen turns off.</li>
</ol>
<p style="margin-top:24px"><small>The certificate is made on your Mac and only vouches for DeskDeck on this Mac.
Its private key never leaves the Mac. To remove it later: Settings → General → VPN &amp; Device Management.</small></p>
</main><script>
const t = document.getElementById('trust');
async function check() {   // loads only if the iPad trusts the certificate
  try { await fetch('{origin}/DeskDeck.crt', {mode: 'no-cors', cache: 'no-store'});
        t.textContent = '✓ This iPad trusts the certificate.'; t.className = 'ok'; }
  catch { t.textContent = 'Not trusted yet. This updates by itself.'; t.className = 'no'; setTimeout(check, 3000); }
}
check();
</script></body></html>"""


def setup_page(ip):
    def fill(s, **kw):
        for k, v in kw.items():
            s = s.replace("{" + k + "}", v)
        return s
    import html
    origin = f"https://{mdns_name()}:{TLS_PORT}"
    return fill(_SETUP_HTML, host=html.escape(host_name()), origin=origin,
                link=f"{origin}/?k={TOKEN}", link_ip=f"https://{ip}:{TLS_PORT}/?k={TOKEN}")


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], OSError):   # dropped connections, and TLS from a device that
            return                                       # doesn't trust the certificate yet
        super().handle_error(request, client_address)


def lan_ip():
    default = ""
    for line in run(["route", "-n", "get", "default"]).splitlines():
        if "interface:" in line:
            default = line.split(":", 1)[1].strip()
    for iface in [default, "en0", "en1"]:
        if not iface:
            continue
        ip = run(["ipconfig", "getifaddr", iface]).strip()
        if ip:
            return ip
    return "127.0.0.1"


LAN_IP = "127.0.0.1"

if __name__ == "__main__":
    srv = QuietServer(("0.0.0.0", PORT), Handler)
    ip = LAN_IP = lan_ip()
    https_on = False
    tls = ensure_tls(ip)
    if tls:
        import ssl
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*tls)
            tsrv = QuietServer(("0.0.0.0", TLS_PORT), Handler)
            tsrv.socket = ctx.wrap_socket(tsrv.socket, server_side=True, do_handshake_on_connect=False)
            threading.Thread(target=tsrv.serve_forever, daemon=True).start()
            https_on = True
        except (OSError, ssl.SSLError) as e:
            print(f"https is off (port {TLS_PORT}: {e})", flush=True)
    print("DeskDeck is running.\n", flush=True)
    if https_on:
        print(f"  On the iPad open:  https://{mdns_name()}:{TLS_PORT}/?k={TOKEN}", flush=True)
        print(f"  First time, set up the iPad in Safari:  http://{ip}:{PORT}/setup?k={TOKEN}", flush=True)
    else:
        print(f"  On the iPad open:  http://{ip}:{PORT}/?k={TOKEN}", flush=True)
    print(f"  On this Mac:       http://127.0.0.1:{PORT}/?k={TOKEN}\n", flush=True)
    print("  Then in Safari: Share -> Add to Home Screen.  Ctrl+C to stop.", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
