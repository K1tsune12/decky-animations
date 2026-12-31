"""Decky Animations backend (formerly "Deck Animations" and "Decky Screensavers"): boot, suspend and
screensaver videos for the Steam Deck, from steamdeckrepo.com, GIPHY, generated
classics and your own files.

Steam lists every folder under <steam>/config/uioverrides/screensavers/ that has
an index.html as "<folder> (User Created)". Each installed video gets its own
folder with the bundled player page; the shuffle folder hardlinks every video
so it costs no extra disk space.
"""

import asyncio
import contextlib
import errno
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import ssl
import struct
import time
from urllib.parse import unquote

import aiohttp
import decky
from yarl import URL

try:
    import certifi

    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    _SSL_CTX = ssl.create_default_context()

REPO_URL = "https://steamdeckrepo.com/api/posts/all"
DOWNLOAD_URL = "https://steamdeckrepo.com/post/download/{id}"
REPO_TTL_SEC = 6 * 3600  # the API rate-limits; the full list rarely changes

_PLUGIN_DIR = os.environ.get("DECKY_PLUGIN_DIR") or os.path.dirname(os.path.abspath(__file__))
_PLAYER_DIR = os.path.join(_PLUGIN_DIR, "assets", "player")
_PLAYER_FILES = ("index.html", "player.js", "main.css")
_CLASSICS_DIR = os.path.join(_PLUGIN_DIR, "assets", "classics")
CLASSICS = (
    "polygons", "starfield", "pipes", "rain", "bubbles", "curves",
    # OLED clocks: black screens with a small, drifting clock
    "clock-digital", "clock-analog", "clock-rings", "clock-aurora",
    # OLED art: black backgrounds, light always on the move
    "oled-fireflies", "oled-aurora", "oled-fireworks", "oled-lava", "oled-silk",
)
CLOCKS = tuple(c for c in CLASSICS if c.startswith("clock-"))
# OLED art can lay a digital clock over itself (option "clock"), with the clock options
OLED_ART = tuple(c for c in CLASSICS if c.startswith("oled-"))
# clock options: value -> allowed values (None = free-form, validated below)
_CLOCK_ENUMS = {
    "font": ("sans", "thin", "serif", "mono"),
    "size": ("s", "m", "l", "xl"),
    "hours": ("24", "12"),
    "motion": ("drift", "bounce", "float", "fixed"),
    "speed": ("slow", "normal", "fast"),
    "position": ("center", "top-left", "top", "top-right", "left", "right", "bottom-left", "bottom", "bottom-right", "custom"),
}
_CLOCK_BOOLS = ("seconds", "date")
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
DEVICE_CHOICES = ("auto", "handheld", "tv")
# The black background is inline as well as in common.css: Steam's view is
# white until the page paints, and a page whose stylesheet is late or missing
# would show white behind the transparent OLED art. The screensaver's own
# scripts start only once the view has a real size (StartWhenSized in
# common.js): over a game Steam's view can open at 1x1.
_CLASSIC_HTML = """<!DOCTYPE html>
<html lang="en" style="background:#000">
<head>
    <meta charset="UTF-8" />
    <meta name="color-scheme" content="dark" />
    <title>Decky Screensaver</title>
    <style>html, body { background: #000; }</style>
    <link rel="stylesheet" href="common.css" />
    <script src="common.js"></script>
    <script src="config.js"></script>
{extra}</head>
<body style="background:#000">
    <script>StartWhenSized( [ 'main.js'{overlay} ] );</script>
</body>
</html>
"""

GIPHY_API = "https://api.giphy.com/v1/gifs/{endpoint}"
GIPHY_MP4 = "https://media.giphy.com/media/{id}/giphy.mp4"
_GIPHY_ID_RE = re.compile(r"^[A-Za-z0-9]{5,40}$")

SCREENSAVERS_DIR = os.path.join(decky.DECKY_USER_HOME, ".steam", "root", "config", "uioverrides", "screensavers")
VIDEOS_DIR = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "videos")
REPO_CACHE = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "repo.json")
STATE_PATH = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "state.json")
PLUGIN_NAME = "Decky Animations"
CUSTOM_DIR = os.path.join(decky.DECKY_USER_HOME, "Videos", PLUGIN_NAME)
# earlier names, newest first. Decky names a plugin's data and settings dirs
# after its folder, so a rename moves them over (see _migrate_old_name).
_OLD_PLUGIN_NAMES = ("Deck Animations", "Decky Screensavers")
_OLD_CUSTOM_DIRS = tuple(os.path.join(decky.DECKY_USER_HOME, "Videos", n) for n in ("Deck Animations", "Screensavers"))

# Boot/suspend videos: Steam plays these overrides instead of its own movies.
MOVIES_DIR = os.path.join(decky.DECKY_USER_HOME, ".steam", "root", "config", "uioverrides", "movies")
MOVIE_FILES = {
    "boot": "deck_startup.webm",
    "suspend": "steam_os_suspend.webm",
    "throbber": "steam_os_suspend_from_throbber.webm",
}
SLOT_TYPE = {"boot": "boot", "suspend": "suspend", "throbber": "suspend"}

# Animation Changer (the plugin this one can import from). Decky names a
# plugin's data/settings dirs after its folder in ~/homebrew/plugins.
AC_NAME = "Animation Changer"
DECKY_HOME = os.environ.get("DECKY_HOME") or os.path.dirname(os.path.dirname(decky.DECKY_PLUGIN_RUNTIME_DIR))
BACKUP_DIR = os.path.join(decky.DECKY_USER_HOME, "Backups")
# what Steam's CEF on the Deck plays: WebM (VP8/VP9/AV1) and MP4 (H.264/HEVC/AV1/VP9)
CUSTOM_EXTS = (".webm", ".mp4", ".m4v")

SHUFFLE_FOLDER = "decky-animations-rotation"
PREVIEW_FOLDER = "decky-preview"  # holds whatever the Preview button shows
FITS = ("contain", "cover", "none", "fill")
# boot/suspend videos go through Steam's own player, which crops a 16:10 video on a
# 16:9 TV; these re-encode the chosen video to 1920x1080 (cached per video and fit)
MOVIE_FITS = ("original", "contain", "cover", "stretch")
MOVIES_CACHE = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "movies")
# earlier names of the rotation folder ("Decky Shuffle" broke Steam's host mapping)
_OLD_SHUFFLE_FOLDERS = ("deck-animations-rotation", "Decky Shuffle", "decky-shuffle")
MARKER = ".decky-screensavers"  # kept from the old name so existing folders stay ours

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_MAX_URL_BYTES = 1 << 30
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_FOLDER_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,50}[a-z0-9])?$")
_WEBM_MAGIC = b"\x1a\x45\xdf\xa3"  # EBML header
# Steam's browser on SteamOS and Bazzite decodes VP8, VP9 and AV1 but has no H.264
# decoder (DECODER_ERROR_NOT_SUPPORTED), so MP4 downloads are converted to WebM
# when ffmpeg is around (both systems ship it).
_FFMPEG = shutil.which("ffmpeg") or next((p for p in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.path.isfile(p)), "")

BACKLIGHT_DIR = "/sys/class/backlight"
_BL_UNBLANK, _BL_POWERDOWN = "0", "4"  # FB_BLANK_* values for bl_power
_DISPLAY_OFF_FLAG = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "display-off")

_state = {
    "installed": {},
    # videos/GIFs play playsPerVideo times; classics (endless) run classicSeconds
    # order: "random" or "sequence" (the user's order, keys in "sequence": video ids / "classic:<id>")
    "shuffle": {
        "enabled": False,
        "boomerang": False,
        "playsPerVideo": 2,
        "classicSeconds": 60,
        "order": "random",
        "sequence": [],
    },
    # plays: stop single-video screensavers after this many plays (0 = loop forever)
    # pageMinutes: endless screensavers (classics, clocks) end after this long (0 = never)
    "playback": {"limit": False, "plays": 3, "after": "black", "pageMinutes": 0},
    "classics": [],
    # "auto" (detected), "handheld" or "tv": hides battery settings and picks TV defaults
    "device": "auto",
    # per classic: {"shuffleInclude": bool}; classics join Shuffle only when asked
    "classicOptions": {},
    "giphyKey": "",
    # library ids used as boot/suspend/throbber videos ("" = Steam's default)
    # randomizeEveryMin: also re-pick every N minutes (0 = off); lastShuffle: epoch seconds
    "movies": {"boot": "", "suspend": "", "throbber": "", "shuffleOnBoot": False, "randomizeEveryMin": 0, "lastShuffle": 0, "fit": "original"},
    "importedAnimationChanger": False,
    # earlier plugin name the data came from (a cut-short move is finished on start)
    "migratedFrom": "",
    "lastBootId": "",
    # the UI language (e.g. "pt-BR"): the clocks' date line follows it
    "locale": "",
    # screensaver size of videos without their own: "auto" (by device) or one of FITS
    "screensaverFit": "auto",
}
_repo = {"fetched_at": 0, "posts": []}


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            # NaN and Infinity are not JSON: the frontend could not read them back
            return json.load(f, parse_constant=lambda _: 0)
    except (OSError, ValueError):
        return default


def _checked_library(installed):
    """The library as read from state.json. That file sits in the user's home, so
    its names are not to be trusted as paths."""
    library = {}
    for video_id, entry in installed.items() if isinstance(installed, dict) else ():
        if not isinstance(entry, dict) or not _ID_RE.fullmatch(video_id) or entry.get("id") != video_id:
            decky.logger.warning(f"ignoring a damaged library entry: {video_id!r}")
            continue
        if "file" in entry and entry["file"] not in (f"{video_id}.webm", f"{video_id}.mp4"):
            del entry["file"]
        folder = entry.get("folder")
        if not isinstance(folder, str) or not folder or folder.startswith(".") or "/" in folder:
            # not a valid name either, so the startup check picks a new one
            entry["folder"] = "?"
        library[video_id] = entry
    return library


def _save_state():
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    _write_text(STATE_PATH, json.dumps(_state, indent=2))


def _slim(post):
    """Keep only what the frontend needs from a steamdeckrepo post."""
    return {
        "id": post["id"],
        "title": post.get("title") or post["id"],
        "description": post.get("content") or "",
        "author": (post.get("user") or {}).get("steam_name") or "",
        "thumbnail": post.get("thumbnail") or "",
        "video": post.get("video") or "",
        "duration": post.get("video_duration") or 0,
        "likes": post.get("likes") or 0,
        "downloads": post.get("downloads") or 0,
        "type": "suspend" if post.get("type") == "suspend_video" else "boot",
        "created_at": post.get("created_at") or "",
        "url": post.get("url") or "",
    }


def _folder_name(title, video_id):
    """A folder name that isn't taken. Steam serves each screensaver from
    https://uioverride-<folder>.steamscreensavers.host, so the name must be a
    valid DNS label: lowercase letters, digits and hyphens, short enough to
    stay under 63 characters with the prefix."""
    name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if len(name) > 40:
        cut = name[:41]
        name = cut[: cut.rfind("-")] if "-" in cut else name[:40]
    name = name.strip("-") or re.sub(r"[^a-z0-9]+", "-", video_id.lower()).strip("-") or "video"
    used = {entry["folder"] for entry in _state["installed"].values() if entry["id"] != video_id}
    # folders the plugin itself owns and rewrites or removes at will
    used.update({SHUFFLE_FOLDER, PREVIEW_FOLDER, *(_classic_folder(c) for c in CLASSICS)})
    candidate = name
    if candidate in used or (
        os.path.exists(os.path.join(SCREENSAVERS_DIR, candidate))
        and not os.path.exists(os.path.join(SCREENSAVERS_DIR, candidate, MARKER))
    ):
        # name + id, still a valid label (_FOLDER_RE: at most 52 characters)
        suffix = re.sub(r"[^a-z0-9]+", "-", video_id.lower()).strip("-") or "video"
        head = name[: max(0, 51 - len(suffix))].strip("-")
        candidate = f"{head}-{suffix}" if head else suffix
    return candidate


# Everything the plugin writes lives in the user's home, which any program of the
# user can change. So every write goes to a fresh temp file that then replaces the
# target (a symlink planted at the target is replaced, never followed), and nothing
# is written unless its real path is inside the home.
_HOME_REAL = os.path.realpath(decky.DECKY_USER_HOME)
# temp files being written right now: cache cleanup must leave them alone
_in_flight = set()


def _is_root():
    return getattr(os, "geteuid", lambda: -1)() == 0


def _inside_home(path):
    """Is path's real location inside the user's home, Decky's own folder or a
    mounted drive (an SD card or USB disk a ~/Videos folder may point to)?"""
    real = os.path.realpath(path)
    for root in (_HOME_REAL, os.path.realpath(DECKY_HOME), "/run/media", "/media", "/mnt"):
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def _check_home(path):
    if not _inside_home(path):
        raise RuntimeError(f"refusing to write outside the home folder: {path}")


# Steam makes ~/.steam/root (a link to its install) on its first run. Creating
# a folder under it before that would make it a real folder, and Steam's later
# `ln -sfn` would then nest its link inside it, leaving Steam's own files out of
# reach (seen with Animation Changer, upstream issue #92).
_STEAM_ROOT = os.path.join(decky.DECKY_USER_HOME, ".steam", "root")


def _make_dir(path, ours=False):
    """mkdir -p for a folder the plugin writes into, refused if it really sits
    outside the home. ours: a folder only the plugin makes (a screensaver
    folder), where a symlink can only be planted, so it is removed first."""
    if path.startswith(_STEAM_ROOT + os.sep) and not os.path.lexists(_STEAM_ROOT):
        raise RuntimeError("Steam has not set up ~/.steam/root yet; trying again later")
    if ours and os.path.islink(path):
        os.remove(path)
    os.makedirs(path, exist_ok=True)
    _check_home(path)


def _temp_beside(path):
    """A new, empty file next to path (O_EXCL: never an existing file or link)."""
    folder = os.path.dirname(path)
    _check_home(folder)
    for _ in range(100):
        tmp = os.path.join(folder, f".{os.path.basename(path)}.{os.urandom(6).hex()}.tmp")
        try:
            return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644), tmp
        except FileExistsError:
            continue
    raise RuntimeError(f"could not create a temp file next to {path}")


def _write_text(path, text):
    fd, tmp = _temp_beside(path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


def _copy_file(src, dst):
    """Copy src's contents to dst through a temp file (dst is replaced, not followed)."""
    fd, tmp = _temp_beside(dst)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, 1 << 20)
        os.replace(tmp, dst)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


def _link_or_copy(src, dst):
    """Hardlink src at dst (a copy across filesystems), replacing whatever is there."""
    _check_home(os.path.dirname(dst))
    tmp = os.path.join(os.path.dirname(dst), f".{os.path.basename(dst)}.{os.urandom(6).hex()}.tmp")
    try:
        # link() never follows dst, and fails if something appeared at tmp meanwhile
        os.link(src, tmp)
    except OSError:
        _copy_file(src, dst)
        return
    try:
        os.replace(tmp, dst)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


# Decky starts the backend as root, and only two things need that: the panel's
# backlight and the kernel log. Both are opened once at the start and used through
# these handles from then on; then root is given up for good (_drop_root), before
# any video, download, setting or call from the UI is handled.
_kmsg_fd = None
_backlights = {}  # name -> {"bl_power": fd, "brightness": fd}


def _open_root_only():
    global _kmsg_fd
    try:
        _kmsg_fd = os.open("/dev/kmsg", os.O_RDONLY | os.O_NONBLOCK)
    except OSError as err:
        decky.logger.warning(f"the kernel log is not available: {err}")
    for name in sorted(os.listdir(BACKLIGHT_DIR)) if os.path.isdir(BACKLIGHT_DIR) else []:
        fds = {}
        try:
            for key in ("bl_power", "brightness"):
                fds[key] = os.open(os.path.join(BACKLIGHT_DIR, name, key), os.O_RDWR)
            _backlights[name] = fds
        except OSError as err:
            for fd in fds.values():
                os.close(fd)
            decky.logger.warning(f"cannot control the backlight {name}: {err}")


def _give_to_user(path, uid, gid):
    """Hand over what earlier versions wrote as root. This runs as root on folders
    the user can change, so it goes through folder handles: no symlink is
    followed, and only files that belong to root change hands."""
    try:
        top = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return  # not there, or not a real folder
    try:
        # where the handle really is, not where the path pointed a moment ago
        real = os.readlink(f"/proc/self/fd/{top}")
        plugins = os.path.realpath(os.path.join(DECKY_HOME, "plugins"))
        if not _inside_home(real) or real == plugins or real.startswith(plugins + os.sep):
            decky.logger.warning(f"leaving the owner of {path} alone: it is really {real}")
            return
        if os.fstat(top).st_uid == 0:
            os.fchown(top, uid, gid)
        for _, dirs, files, folder in os.fwalk(".", follow_symlinks=False, dir_fd=top):
            for name in dirs + files:
                try:
                    if os.stat(name, dir_fd=folder, follow_symlinks=False).st_uid == 0:
                        os.chown(name, uid, gid, dir_fd=folder, follow_symlinks=False)
                except OSError:
                    pass
    finally:
        os.close(top)


def _folders_once_root():
    """Folders where a version up to 0.17.4 may have left files owned by root."""
    names = (os.path.basename(decky.DECKY_PLUGIN_RUNTIME_DIR), *_OLD_PLUGIN_NAMES)
    for base in (decky.DECKY_PLUGIN_RUNTIME_DIR, decky.DECKY_PLUGIN_SETTINGS_DIR, decky.DECKY_PLUGIN_LOG_DIR):
        for name in names:
            yield os.path.join(os.path.dirname(base), name)
    yield os.path.dirname(MOVIES_DIR)  # uioverrides, with the screensavers in it
    yield CUSTOM_DIR
    yield from _OLD_CUSTOM_DIRS
    if os.path.isdir(BACKUP_DIR):
        for name in os.listdir(BACKUP_DIR):
            if name.startswith(_AC_BACKUP_PREFIX):
                yield os.path.join(BACKUP_DIR, name)


def _drop_root():
    """Do the few things that need root, then become the user for good: no way
    back, no capabilities, no extra groups. Nothing to give up when the backend
    is not root, or when the home is root's own."""
    _open_root_only()
    home = os.stat(decky.DECKY_USER_HOME)
    uid, gid = home.st_uid, home.st_gid
    drop = _is_root() and uid != 0
    if drop:
        os.setgroups([])
        for path in _folders_once_root():
            _give_to_user(path, uid, gid)
        # the move from an earlier name needs no root; removing the old copy does
        # (Decky keeps the plugins folder root's), so root comes back just for that
        os.setegid(gid)
        os.seteuid(uid)
    try:
        _migrate_old_name()
        if drop:
            os.seteuid(0)
        if os.path.exists(STATE_PATH):
            _removed_old[:] = _remove_old_installs()
    except Exception:  # pylint: disable=broad-except
        decky.logger.exception("migration from the old plugin name failed")
    if not drop:
        return
    os.seteuid(0)
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    # root's home and session folders are out of reach now, for ffmpeg too
    for key in [k for k in os.environ if k.startswith("XDG_") or k == "LOGNAME"]:
        del os.environ[key]
    os.environ["HOME"] = decky.DECKY_USER_HOME
    os.environ["USER"] = decky.DECKY_USER
    decky.logger.info(f"running as uid {uid}; root only opened: "
                      f"{', '.join([*(['kernel log'] if _kmsg_fd is not None else []), *_backlights]) or 'nothing'}")


_ASSET_TAG_RE = re.compile(r'<(script|link)\b([^>]*?)\b(src|href)="([\w.-]+\.(?:js|css))"([^>]*?)\s*/?>(</script>)?')


def _cache_bust(html):
    """Steam's screensaver view caches page files, index.html included (it
    can serve an index.html older than the one on disk), so a stamp written
    here would pin old files. Each file is instead requested with a stamp
    taken when the page runs, which is never in the cache."""
    def tag(m):
        close = "<\\/script>" if m.group(6) else ""
        return (f"<script>document.write('<{m.group(1)}{m.group(2)}{m.group(3)}=\"{m.group(4)}?v=' + Date.now() + "
                f"'\"{m.group(5)}>{close}')</script>")
    return _ASSET_TAG_RE.sub(tag, html)


def _write_player(folder, config):
    """(Re)write the player page into a screensaver folder."""
    path = os.path.join(SCREENSAVERS_DIR, folder)
    _make_dir(path, ours=True)
    for name in _PLAYER_FILES:
        if name != "index.html":
            _copy_file(os.path.join(_PLAYER_DIR, name), os.path.join(path, name))
    with open(os.path.join(_PLAYER_DIR, "index.html"), encoding="utf-8") as f:
        _write_text(os.path.join(path, "index.html"), _cache_bust(f.read()))
    _write_text(os.path.join(path, "config.js"), f"window.SCREENSAVER_CONFIG = {json.dumps(config)};\n")
    _write_marker(path)
    return path


def _write_marker(path):
    _write_text(os.path.join(path, MARKER), "Managed by the Decky Animations plugin.\n")


def _webm_duration(path):
    """Seconds from the WebM Segment Info (TimecodeScale 0x2AD7B1, Duration 0x4489)."""
    try:
        with open(path, "rb") as f:
            head = f.read(256 * 1024)
    except OSError:
        return 0.0
    scale = 1_000_000  # default: millisecond ticks
    i = head.find(b"\x2a\xd7\xb1")
    if i >= 0 and head[i + 3] & 0x80:
        size = head[i + 3] & 0x7F
        scale = int.from_bytes(head[i + 4 : i + 4 + size], "big") or scale
    i = head.find(b"\x44\x89")
    while i >= 0 and i + 11 <= len(head):
        if head[i + 2] == 0x84:
            return struct.unpack(">f", head[i + 3 : i + 7])[0] * scale / 1e9
        if head[i + 2] == 0x88:
            return struct.unpack(">d", head[i + 3 : i + 11])[0] * scale / 1e9
        i = head.find(b"\x44\x89", i + 1)
    return 0.0


def _mp4_duration(path):
    """Seconds from the MP4 movie header (moov/mvhd), wherever moov sits."""
    try:
        with open(path, "rb") as f:
            end = os.fstat(f.fileno()).st_size
            pos = 0
            # a real file has a handful of top-level boxes; millions of tiny ones
            # would keep the whole backend busy here
            for _ in range(10_000):
                if pos + 8 > end:
                    break
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                header = 8
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                    header = 16
                elif size == 0:
                    size = end - pos
                if kind == b"moov":
                    moov = f.read(min(size - header, 4 << 20))
                    i = moov.find(b"mvhd")
                    if i < 0:
                        return 0.0
                    body = moov[i + 4 :]
                    if body[0] == 1:  # version 1: 64-bit times
                        scale, duration = struct.unpack(">IQ", body[20:32])
                    else:
                        scale, duration = struct.unpack(">II", body[12:20])
                    return duration / scale if scale else 0.0
                if size < header:
                    return 0.0
                pos += size
    except (OSError, struct.error, IndexError):
        pass
    return 0.0


def _video_kind(path):
    """'webm' or 'mp4' from the file's magic bytes, else None."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return None
    if head[:4] == _WEBM_MAGIC:
        return "webm"
    if head[4:8] == b"ftyp":
        return "mp4"
    return None


def _video_duration(path):
    """Seconds, or 0 when the file doesn't say. The header is whatever its author
    wrote, and NaN or infinity there would end up in the state sent to the
    frontend as invalid JSON, leaving the plugin's pages unable to load."""
    try:
        seconds = _mp4_duration(path) if path.endswith(".mp4") else _webm_duration(path)
    except (ArithmeticError, IndexError, struct.error):
        return 0.0
    return seconds if math.isfinite(seconds) and seconds > 0 else 0.0


def _video_file(video_id):
    """File name of a video in VIDEOS_DIR (repo videos predate the field)."""
    return _state["installed"][video_id].get("file") or video_id + ".webm"


def _video_path(video_id):
    return os.path.join(VIDEOS_DIR, _video_file(video_id))


def _plays():
    playback = _state["playback"]
    return playback["plays"] if playback["limit"] else 0


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


_detected = None


def _detect_device():
    """What this machine looks like: a handheld (battery or built-in panel) or a
    box on a TV. Read once; the hardware doesn't change while Steam runs."""
    global _detected
    if _detected is not None:
        return _detected
    supplies = "/sys/class/power_supply"
    battery = False
    for name in os.listdir(supplies) if os.path.isdir(supplies) else []:
        # controller batteries (ps-controller-battery-*, hid-*) don't count
        if _read_text(os.path.join(supplies, name, "type")) == "Battery" and _read_text(
            os.path.join(supplies, name, "scope")
        ) != "Device":
            battery = True
    drm = "/sys/class/drm"
    internal = any(
        ("-eDP-" in name or "-DSI-" in name) and _read_text(os.path.join(drm, name, "status")) == "connected"
        for name in (os.listdir(drm) if os.path.isdir(drm) else [])
    )
    backlight = bool(os.path.isdir(BACKLIGHT_DIR) and os.listdir(BACKLIGHT_DIR))
    product = _read_text("/sys/class/dmi/id/product_name")
    vendor = _read_text("/sys/class/dmi/id/sys_vendor") or _read_text("/sys/class/dmi/id/board_vendor")
    _detected = {
        "kind": "handheld" if battery or internal else "tv",
        "battery": battery,
        "internalPanel": internal,
        "backlight": backlight,
        "vendor": vendor,
        "product": product,
        # Steam Deck OLED's board is "Galileo" (LCD is "Jupiter")
        "oled": product == "Galileo",
    }
    return _detected


def _detected_fallback():
    global _detected
    _detected = {
        "kind": "handheld", "battery": False, "internalPanel": False, "backlight": False,
        "vendor": "", "product": "", "oled": False,
    }


def _device_kind():
    choice = _state["device"]
    return choice if choice in ("handheld", "tv") else _detect_device()["kind"]


def _default_fit():
    """The screensaver size of videos without their own: the user's choice, or
    by device (repo videos are 16:10; on a 16:9 TV filling looks better than bars)."""
    if _state["screensaverFit"] in FITS:
        return _state["screensaverFit"]
    return "cover" if _device_kind() == "tv" else "contain"


def _sync_entry(video_id):
    """Create or remove a library video's screensaver folder to match its flag."""
    entry = _state["installed"][video_id]
    if entry.get("screensaver", True) and not entry.get("disabled"):
        _write_single(video_id)
    else:
        _remove_folder(entry["folder"])


def _write_single(video_id):
    entry = _state["installed"][video_id]
    name = "video" + os.path.splitext(_video_file(video_id))[1]
    config = {
        "mode": "single",
        "videos": [name],
        "fits": [entry.get("fit") or _default_fit()],
        "boomerang": entry["boomerang"],
        "plays": _plays(),
    }
    path = _write_player(entry["folder"], config)
    _link_or_copy(_video_path(video_id), os.path.join(path, name))
    # a video that changed container (GIF mp4 -> webm) leaves its old file behind
    for stale in os.listdir(path):
        if stale.startswith("video.") and stale != name:
            os.remove(os.path.join(path, stale))


def _set_backlight(on):
    """Turn the panel dark or bring it back, through the handles opened as root.

    bl_power alone does nothing on the OLED Deck (its brightness is driven
    over the panel's own interface), so the brightness itself goes to 0 and
    is restored afterwards; the saved value lives in the flag file so it
    survives a plugin restart."""
    names = list(_backlights)
    if not names:
        # an external display (TV, monitor) has no backlight: nothing to undo
        if on:
            if os.path.exists(_DISPLAY_OFF_FLAG):
                os.remove(_DISPLAY_OFF_FLAG)
            return
        raise RuntimeError("no backlight device found")

    def write(name, key, value):
        os.pwrite(_backlights[name][key], str(value).encode("ascii"), 0)

    def read(name, key):
        return os.pread(_backlights[name][key], 64, 0).decode("ascii").strip()

    if on:
        saved = _load_json(_DISPLAY_OFF_FLAG, {})
        saved = saved if isinstance(saved, dict) else {}
        for name in names:
            write(name, "bl_power", _BL_UNBLANK)
            # only restore if nobody (Steam, the user) changed it meanwhile
            if name in saved and read(name, "brightness") == "0":
                write(name, "brightness", saved[name])
        if os.path.exists(_DISPLAY_OFF_FLAG):
            os.remove(_DISPLAY_OFF_FLAG)
    else:
        saved = {}
        for name in names:
            current = read(name, "brightness")
            if current != "0":
                saved[name] = current
            write(name, "bl_power", _BL_POWERDOWN)
            write(name, "brightness", 0)
        if not os.path.exists(_DISPLAY_OFF_FLAG):
            _write_text(_DISPLAY_OFF_FLAG, json.dumps(saved))
    decky.logger.info(f"display {'on' if on else 'off'} ({', '.join(names)})")


def _remove_folder(folder):
    path = os.path.join(SCREENSAVERS_DIR, folder)
    # never touch folders we didn't create
    if os.path.isdir(path) and os.path.exists(os.path.join(path, MARKER)):
        shutil.rmtree(path, ignore_errors=True)


def _in_shuffle(video_id):
    entry = _state["installed"][video_id]
    return (
        entry.get("screensaver", True)
        and entry.get("shuffleInclude", True)
        and not entry.get("disabled")
        and os.path.exists(_video_path(video_id))
    )


def _classic_disabled(classic_id):
    return bool(_state["classicOptions"].get(classic_id, {}).get("disabled"))


def _classic_in_shuffle(classic_id):
    return (
        classic_id in _state["classics"]
        and _state["classicOptions"].get(classic_id, {}).get("shuffleInclude", False)
        and not _classic_disabled(classic_id)
    )


def _sync_shuffle():
    """Rebuild the shuffle folder from the screensavers marked for it (or remove it)."""
    _remove_folder(SHUFFLE_FOLDER)
    shuffle = _state["shuffle"]
    ids = [vid for vid in _state["installed"] if _in_shuffle(vid)]
    classics = [c for c in CLASSICS if _classic_in_shuffle(c)]
    if not shuffle["enabled"] or not (ids or classics):
        return
    items = [
        {
            "key": vid,
            "kind": "video",
            "src": f"videos/{_video_file(vid)}",
            "fit": _state["installed"][vid].get("fit") or _default_fit(),
            "boomerang": bool(_state["installed"][vid].get("boomerang")),
        }
        for vid in ids
    ] + [
        {"key": f"classic:{c}", "kind": "page", "src": f"classics/{c}/index.html?v={int(time.time() * 1000)}"}
        for c in classics
    ]
    if shuffle["order"] == "sequence":
        # the user's order; anything not placed yet goes at the end
        rank = {key: i for i, key in enumerate(shuffle["sequence"])}
        items.sort(key=lambda item: rank.get(item["key"], len(rank)))
    path = _write_player(
        SHUFFLE_FOLDER,
        {
            "mode": "shuffle",
            "items": items,
            "boomerang": shuffle["boomerang"],
            "playsPerVideo": shuffle["playsPerVideo"],
            "classicSeconds": shuffle["classicSeconds"],
            # "stop when done": one full pass through the list, then black
            "stopAfterPass": bool(_state["playback"]["limit"]),
            "order": shuffle["order"],
        },
    )
    _make_dir(os.path.join(path, "videos"), ours=True)
    for vid in ids:
        name = _video_file(vid)
        _link_or_copy(os.path.join(VIDEOS_DIR, name), os.path.join(path, "videos", name))
    # classics run in a same-origin iframe, so they get their own copy here
    for c in classics:
        _write_classic_files(os.path.join(path, "classics", c), c, standalone=False)


def _classic_folder(classic_id):
    return f"classic-{classic_id}"


def _classic_options(classic_id):
    """What a generated screensaver's page reads as CLASSIC_CONFIG."""
    options = {k: v for k, v in _state["classicOptions"].get(classic_id, {}).items() if k not in ("shuffleInclude", "disabled")}
    # the date follows the plugin's language (older versions pinned it per clock)
    if _state["locale"]:
        options["locale"] = _state["locale"]
    return options


def _classic_page(classic_id):
    """The whole page of a generated screensaver as one HTML string (scripts
    inline), for the live thumbnails in the plugin's own pages."""
    options = _classic_options(classic_id)
    overlay = classic_id in OLED_ART and bool(options.get("clock"))
    clock = classic_id in CLOCKS or overlay

    def read(name):
        with open(os.path.join(_CLASSICS_DIR, name), encoding="utf-8") as f:
            return f.read().replace("</script", "<\\/script")

    head = [f"<style>{read('common.css')}</style>", f"<script>{read('common.js')}</script>",
            # "<" escaped: no option can close the script tag it is written in
            "<script>window.CLASSIC_CONFIG = " + json.dumps(options).replace("<", "\\u003c") + ";</script>"]
    if clock:
        head.append(f"<script>{read('clock.js')}</script>")
    body = [f"<script>{read(os.path.join(classic_id, 'main.js'))}</script>"]
    if overlay:
        body.append(f"<script>{read('clock-overlay.js')}</script>")
    return (f"<!DOCTYPE html><html style='background:#000'><head><meta charset='UTF-8'>"
            f"<meta name='color-scheme' content='dark'>{''.join(head)}</head>"
            f"<body style='background:#000'>{''.join(body)}</body></html>")


def _write_classic_files(path, classic_id, standalone=True):
    """The page of a generated screensaver from assets/classics, into path.
    standalone: its own Steam screensaver (not an item of the rotation, which
    times its items itself), so it honours the "end after N minutes" setting."""
    _make_dir(path, ours=True)
    options = _classic_options(classic_id)
    overlay = classic_id in OLED_ART and bool(options.get("clock"))
    clock = classic_id in CLOCKS or overlay
    shared = ["common.css", "common.js"]
    if clock:
        shared.append("clock.js")
    if overlay:
        shared.append("clock-overlay.js")
    for name in shared:
        _copy_file(os.path.join(_CLASSICS_DIR, name), os.path.join(path, name))
    _copy_file(os.path.join(_CLASSICS_DIR, classic_id, "main.js"), os.path.join(path, "main.js"))
    extra = '    <script src="clock.js"></script>\n' if clock else ""
    overlay_tag = ", 'clock-overlay.js'" if overlay else ""
    _write_text(os.path.join(path, "index.html"), _cache_bust(_CLASSIC_HTML.replace("{extra}", extra).replace("{overlay}", overlay_tag)))
    minutes = _state["playback"].get("pageMinutes", 0)
    if standalone and minutes:
        options["endAfterSec"] = minutes * 60
    _write_text(os.path.join(path, "config.js"), f"window.CLASSIC_CONFIG = {json.dumps(options)};\n")


def _write_classic(classic_id):
    """Install a generated screensaver as its own Steam screensaver folder
    (or take it out of Steam's list while it is disabled in the library)."""
    if _classic_disabled(classic_id):
        _remove_folder(_classic_folder(classic_id))
        return
    path = os.path.join(SCREENSAVERS_DIR, _classic_folder(classic_id))
    _write_classic_files(path, classic_id)
    _write_marker(path)


# Big files: no overall limit (aiohttp's default ends any request after 5 minutes),
# but give up on a connection that stalls. API calls get a plain overall limit.
_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60)
_API_TIMEOUT = aiohttp.ClientTimeout(total=60)
_MAX_REDIRECTS = 10


@contextlib.asynccontextmanager
async def _get_https(web, url):
    """GET url following redirects by hand, so that every hop is known to be
    https before it is requested (aiohttp would follow one to plain http)."""
    url = URL(url)
    for _ in range(_MAX_REDIRECTS + 1):
        if url.scheme != "https":
            raise RuntimeError("only https links can be downloaded (this one is, or redirects to, something else)")
        async with web.get(url, ssl=_SSL_CTX, allow_redirects=False) as res:
            location = res.headers.get("Location")
            if res.status not in (301, 302, 303, 307, 308) or not location:
                yield res
                return
            url = res.url.join(URL(location))
    raise RuntimeError("too many redirects")


async def _stream_to_file(url, dest):
    """GET url (https only) into a fresh temp file next to dest, at most
    _MAX_URL_BYTES. Returns the temp path (the caller moves or removes it)."""
    fd, tmp = _temp_beside(dest)
    _in_flight.add(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            async with aiohttp.ClientSession(timeout=_DOWNLOAD_TIMEOUT) as web:
                async with _get_https(web, url) as res:
                    if res.status != 200:
                        raise RuntimeError(f"HTTP {res.status}")
                    size = 0
                    async for chunk in res.content.iter_chunked(1 << 16):
                        size += len(chunk)
                        if size > _MAX_URL_BYTES:
                            raise RuntimeError("file is larger than 1 GB")
                        f.write(chunk)
        return tmp
    except (asyncio.TimeoutError, TimeoutError):
        os.remove(tmp)
        raise RuntimeError("the download stalled (no data for a minute)") from None
    except BaseException:
        os.remove(tmp)
        raise
    finally:
        _in_flight.discard(tmp)


async def _download(url, dest, kind):
    """Download url to dest, checking it really is a `kind` ('webm'/'mp4') video."""
    tmp = await _stream_to_file(url, dest)
    try:
        if _video_kind(tmp) != kind:
            raise RuntimeError(f"not a {kind} file")
        os.replace(tmp, dest)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


# twice 4K: a tiny file can claim a picture so large that decoding it eats all
# the memory (16000x16000 went past 4 GB on a Deck)
_MAX_PIXELS = 4096 * 4096
# a few kB within that size can still take over 2 GB to convert. With this limit
# ffmpeg gives up by itself: running the system out of memory would stop the game,
# or all of Decky. A 10-bit 4K video needs about 1.7 GB
_MAX_MEMORY = 2 << 30
_PRLIMIT = shutil.which("prlimit", path="/usr/bin:/bin")


async def _ffmpeg_to_webm(src, args, dest):
    """Run ffmpeg on the file src with `args` (filters and codecs), writing a WebM
    to dest. Videos come from the internet, so a bug in one of ffmpeg's decoders
    must not hand over the system: like the rest of the backend it runs as the
    user, not as root, and it may only open files, and only as WebM or MP4: a
    playlist in disguise could make it read other files."""
    # Decky is a PyInstaller bundle: it points LD_LIBRARY_PATH at its own (older)
    # libstdc++, which the system ffmpeg must not inherit.
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")}
    if os.environ.get("LD_LIBRARY_PATH_ORIG"):
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH_ORIG"]
    fd, tmp = _temp_beside(dest + ".webm")
    _in_flight.add(tmp)
    proc = None
    try:
        os.close(fd)
        proc = await asyncio.create_subprocess_exec(
            *([_PRLIMIT, f"--data={_MAX_MEMORY}"] if _PRLIMIT else []),
            _FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-format_whitelist", "matroska,mov",
            "-max_pixels", str(_MAX_PIXELS), "-i", src, *args, "-f", "webm", tmp,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), 900)
        except asyncio.TimeoutError:
            raise RuntimeError("ffmpeg timed out") from None
        if proc.returncode != 0 or _video_kind(tmp) != "webm":
            raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace').strip()[:200]}")
        os.replace(tmp, dest)
    finally:
        # a timeout or a cancelled task (plugin unload) must not leave ffmpeg running
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        _in_flight.discard(tmp)
        if os.path.lexists(tmp):
            os.remove(tmp)


async def _to_webm(src, dest):
    """Convert a video to VP9 WebM (a GIF-sized clip takes a second or two)."""
    await _ffmpeg_to_webm(
        src,
        ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-row-mt", "1", "-cpu-used", "4", "-pix_fmt", "yuv420p", "-an"],
        dest,
    )


_MOVIE_FILTERS = {
    "contain": "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
    "cover": "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1",
    "stretch": "scale=1920:1080,setsar=1",
}


async def _fitted_movie(video_id, fit):
    """The library video re-encoded to 16:9 for Steam's own player, cached per fit.
    Falls back to the original file when ffmpeg is missing."""
    src = _video_path(video_id)
    if fit not in _MOVIE_FILTERS or not _FFMPEG:
        return src
    _make_dir(MOVIES_CACHE, ours=True)
    dest = os.path.join(MOVIES_CACHE, f"{video_id}.{fit}.webm")
    if os.path.exists(dest) and os.path.getmtime(dest) >= os.path.getmtime(src):
        return dest
    decky.logger.info(f"re-encoding {video_id} as {fit} 1920x1080 for the boot/suspend player")
    await _ffmpeg_to_webm(
        src,
        ["-vf", _MOVIE_FILTERS[fit], "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30", "-row-mt", "1", "-cpu-used", "5",
         "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"],
        dest,
    )
    return dest


# On a TV the first picture of a boot switches the display to its mode, and the
# display takes seconds to show it, and how many varied from boot to boot on the
# PS5: the start of the boot video played to a dark screen with only its sound.
# The first boot video of each system boot gets this much black and silence in
# front. Where the kernel reports the HDMI link (the PS5's VERDE bridge), the
# frontend also holds the video in that black for a while (src/bootHold.ts);
# elsewhere the lead-in is the only help.
BOOT_LEAD_SEC = 2.0
# back to the plain video once Steam's startup is surely over (a Steam restart
# keeps the display mode, so it needs no lead-in)
BOOT_LEAD_HOLD_SEC = 120


def _movie_fit(entry):
    """A video's boot/suspend size: its own choice, else the global one."""
    if entry.get("movieFit") in MOVIE_FITS:
        return entry["movieFit"]
    return _state["movies"].get("fit", "original")


def _lead_path(video_id, fit):
    return os.path.join(MOVIES_CACHE, f"{video_id}.{fit}.lead.webm")


def _fresh_lead(video_id, fit, base):
    """The cached lead-in version of `base`, or None if it is missing or stale."""
    dest = _lead_path(video_id, fit)
    if os.path.exists(dest) and os.path.getmtime(dest) >= os.path.getmtime(base):
        return dest
    return None


async def _lead_movie(video_id, fit, base):
    """`base` (the boot video as Steam would play it) with BOOT_LEAD_SEC of black
    and silence in front, cached next to the other re-encodes."""
    _make_dir(MOVIES_CACHE, ours=True)
    dest = _fresh_lead(video_id, fit, base)
    if dest:
        return dest
    dest = _lead_path(video_id, fit)
    decky.logger.info(f"adding a {BOOT_LEAD_SEC} s lead-in to {video_id} for the first boot on a TV")
    ms = int(BOOT_LEAD_SEC * 1000)
    await _ffmpeg_to_webm(
        base,
        ["-vf", f"tpad=start_duration={BOOT_LEAD_SEC}:color=black", "-af", f"adelay={ms}:all=1",
         "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30", "-row-mt", "1", "-cpu-used", "5",
         "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"],
        dest,
    )
    return dest


_lead_task = None
# the boot slot plays a lead-in version right now (set by _apply_movies)
_boot_lead_active = False


def _kernel_messages():
    """The kernel log as it stands, through the handle opened as root."""
    if _kmsg_fd is None:
        raise RuntimeError("the kernel log is not available")
    out = []
    os.lseek(_kmsg_fd, 0, os.SEEK_SET)  # back to the oldest record
    while True:
        try:
            record = os.read(_kmsg_fd, 8192)
        except BlockingIOError:
            break
        except OSError as err:
            if err.errno == errno.EPIPE:  # a record was overwritten while reading
                continue
            raise
        if not record:
            break
        message = record.decode("utf-8", "replace").partition(";")[2]
        out.append(message.split("\n", 1)[0])
    return out


def _hdmi_link_state():
    """"up" or "down" for the PS5's VERDE HDMI bridge, None where the kernel
    does not report the link."""
    state = None
    for message in _kernel_messages():
        if "HDMI IC Type [VERDE]" in message and state is None:
            state = "down"
        elif "over VERDE FRL" in message:
            state = "down"  # a mode set: the link trains again
        elif "VERDE FRL link up" in message:
            state = "up"
    return state


def _prepare_boot_lead(video_id, fit, base):
    """Build the lead-in version of the current boot video in the background,
    ready for the next boot (one at a time; a newer pick waits its turn)."""
    global _lead_task
    if not _FFMPEG or _device_kind() != "tv" or _fresh_lead(video_id, fit, base):
        return
    previous = _lead_task

    async def run():
        if previous is not None:
            try:
                await previous
            except BaseException:  # pylint: disable=broad-except
                pass
        try:
            await _lead_movie(video_id, fit, base)
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception(f"could not add the boot lead-in to {video_id}")

    _lead_task = asyncio.get_running_loop().create_task(run())


def _patch_entry(video_id, patch):
    """Apply per-video options to one entry and resync its screensaver folder."""
    entry = _state["installed"][video_id]
    for key in ("screensaver", "boomerang", "shuffleExclude", "shuffleInclude", "disabled"):
        if key in patch:
            entry[key] = bool(patch[key])
    if patch.get("fit") in FITS:
        entry["fit"] = patch["fit"]
    elif patch.get("fit") == "":
        # back to the global screensaver size
        entry.pop("fit", None)
    if "movieFit" in patch:
        # "" = follow the global boot/suspend size
        if patch["movieFit"] in MOVIE_FITS:
            entry["movieFit"] = patch["movieFit"]
        else:
            entry.pop("movieFit", None)
    if isinstance(patch.get("tags"), list):
        entry["tags"] = _clean_tags(patch["tags"])
    # display name only: the Steam folder keeps its name so the active
    # screensaver id doesn't change
    if isinstance(patch.get("title"), str) and patch["title"].strip():
        entry["title"] = patch["title"].strip()[:80]
    _sync_entry(video_id)


def _uninstall_entry(video_id):
    """Drop one library video: its folder, our copy of the file and its boot/suspend slots."""
    # only our copy/hardlink in VIDEOS_DIR goes; an imported original stays where it was
    path = _video_path(video_id)
    entry = _state["installed"].pop(video_id)
    _remove_folder(entry["folder"])
    if _ID_RE.match(video_id) and os.path.exists(path):
        os.remove(path)
        # and its 16:9 re-encodes for the boot/suspend player
        for fit in _MOVIE_FILTERS:
            cached = os.path.join(MOVIES_CACHE, f"{video_id}.{fit}.webm")
            if os.path.lexists(cached):
                os.remove(cached)
        for fit in MOVIE_FITS:
            if os.path.lexists(_lead_path(video_id, fit)):
                os.remove(_lead_path(video_id, fit))
    for slot in MOVIE_FILES:
        if _state["movies"][slot] == video_id:
            _state["movies"][slot] = ""


def _add_local_entry(video_id, name, title, kind, extra=None):
    """Register a video already placed in VIDEOS_DIR as `name` (library only)."""
    entry = {
        "id": video_id,
        "title": title,
        "author": "",
        "thumbnail": "",
        "video": "",
        "duration": 0,
        "type": kind,
        "url": "",
        "file": name,
        "boomerang": False,
        "screensaver": False,
        "shuffleExclude": False,
        "addedAt": time.time(),
        **(extra or {}),
    }
    _state["installed"][video_id] = entry
    entry["folder"] = _folder_name(title, video_id)
    entry["videoDuration"] = _video_duration(os.path.join(VIDEOS_DIR, name))
    _sync_entry(video_id)
    return entry


def _movie_candidates(slot):
    """Library videos randomization may pick for a slot: boot videos for boot,
    suspend videos for suspend/throbber (GIFs and your own are picked by hand)."""
    return [
        vid
        for vid, entry in _state["installed"].items()
        if entry["type"] == SLOT_TYPE[slot]
        and not entry.get("shuffleExclude")
        and not entry.get("disabled")
        and os.path.exists(_video_path(vid))
    ]


def _clean_tags(tags):
    """Lowercase, trimmed, unique, at most 16 tags of up to 24 chars."""
    out = []
    for tag in tags or []:
        tag = re.sub(r"\s+", " ", str(tag)).strip().lower()[:24]
        if tag and tag not in out:
            out.append(tag)
    return out[:16]


_SLUG_STOPWORDS = {"gif", "by", "the", "a", "an", "of", "and", "to", "in", "on", "with"}


def _slug_tags(slug, gif_id):
    """Words of a GIPHY slug ("happy-fun-gif-by-netflix-<id>") minus the id and filler."""
    words = [w for w in str(slug or "").lower().split("-") if w and w != gif_id.lower()]
    return [w for w in words if w not in _SLUG_STOPWORDS and len(w) > 1]


def _boot_id():
    """Changes on every system boot (Linux); empty elsewhere."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return ""


RANDOMIZE_EVERY_CHOICES = (0, 15, 30, 60, 120)


def _shuffle_movies():
    for slot in MOVIE_FILES:
        pool = _movie_candidates(slot)
        if pool:
            _state["movies"][slot] = random.choice(pool)
    _state["movies"]["lastShuffle"] = time.time()


def _keep_real_file(path):
    """Move a real (non-symlink) file out of a movie slot as *.orig, never over
    an earlier one: the user's own video is never deleted."""
    orig = path + ".orig"
    n = 2
    while os.path.lexists(orig):
        orig = f"{path}.orig{n}"
        n += 1
    os.replace(path, orig)


def _our_link(path):
    """Is path a symlink this plugin made (pointing into its videos or cache)?"""
    if not os.path.islink(path):
        return False
    target = os.readlink(path)
    data_root = os.path.dirname(decky.DECKY_PLUGIN_RUNTIME_DIR)
    ours = [VIDEOS_DIR, MOVIES_CACHE]
    for old in _OLD_PLUGIN_NAMES:
        ours += [os.path.join(data_root, old, "videos"), os.path.join(data_root, old, "movies")]
    return any(target.startswith(d + os.sep) for d in ours)


# one re-apply at a time: a re-encode takes a while, and the slot must never be
# left empty or raced by the timer, a dropdown and Shuffle now at once
_movies_lock = asyncio.Lock()


async def _apply_movies(boot_lead=False):
    """Point Steam's movie overrides at the chosen library videos. Only ever
    replaces symlinks; a real file someone put there is kept as *.orig.
    boot_lead: the boot slot gets its lead-in version, if one is ready."""
    global _boot_lead_active  # pylint: disable=global-statement
    lead_job = None
    async with _movies_lock:
        _make_dir(MOVIES_DIR)
        default_fit = _state["movies"].get("fit", "original")
        for slot, name in MOVIE_FILES.items():
            path = os.path.join(MOVIES_DIR, name)
            video_id = _state["movies"].get(slot, "")
            entry = _state["installed"].get(video_id)
            if video_id and (not entry or entry.get("disabled") or not os.path.exists(_video_path(video_id))):
                _state["movies"][slot] = video_id = ""
            if not video_id:
                if os.path.islink(path):
                    os.remove(path)
                continue
            target = _video_path(video_id)
            # the video's own choice (Options in the library), else the global one
            fit = entry.get("movieFit") if entry.get("movieFit") in MOVIE_FITS else default_fit
            if fit != "original":
                try:
                    target = await _fitted_movie(video_id, fit)
                except Exception:  # pylint: disable=broad-except
                    decky.logger.exception(f"could not re-encode {video_id} for the {slot} slot; using the original")
            if slot == "boot":
                lead = _fresh_lead(video_id, fit, target)
                _boot_lead_active = bool(boot_lead and lead)
                if boot_lead and lead:
                    target = lead
                elif not boot_lead and not lead:
                    lead_job = (video_id, fit, target)
            if os.path.lexists(path) and not os.path.islink(path):
                _keep_real_file(path)
            # the new link replaces the old one in one step: the slot is never empty
            tmp = f"{path}.{os.urandom(6).hex()}.tmp"
            os.symlink(target, tmp)
            os.replace(tmp, path)
    if lead_job:
        _prepare_boot_lead(*lead_job)


def _restore_movie_slots():
    """On uninstall: drop the plugin's links and put back what was there before."""
    for name in MOVIE_FILES.values():
        path = os.path.join(MOVIES_DIR, name)
        if _our_link(path):
            os.remove(path)
        if not os.path.lexists(path) and os.path.isfile(path + ".orig"):
            os.replace(path + ".orig", path)


def _find_animation_changer():
    """(data_dir, config_path) of Animation Changer, or None. Looks up its
    folder via plugin.json; if it's uninstalled, recognises its config.json."""
    settings_root = os.path.join(DECKY_HOME, "settings")
    plugins_root = os.path.join(DECKY_HOME, "plugins")
    folders = []
    try:
        for folder in os.listdir(plugins_root):
            meta = _load_json(os.path.join(plugins_root, folder, "plugin.json"), {})
            if isinstance(meta, dict) and meta.get("name") == AC_NAME:
                folders.append(folder)
    except OSError:
        pass
    try:
        folders += sorted(os.listdir(settings_root))
    except OSError:
        pass
    for folder in folders:
        config_path = os.path.join(settings_root, folder, "config.json")
        config = _load_json(config_path, None)
        if isinstance(config, dict) and {"downloads", "randomize", "throbber"} <= config.keys():
            return os.path.join(DECKY_HOME, "data", folder), config_path
    return None


_AC_BACKUP_PREFIX = "Animation Changer "


def _ac_backup(ac_data, ac_config):
    """Back up Animation Changer: hardlinks for the videos (no extra space), a
    copy of its config, and where both came from (for restoring)."""
    backup = os.path.join(BACKUP_DIR, f"{_AC_BACKUP_PREFIX}{time.strftime('%Y-%m-%d %H%M%S')}")
    _make_dir(BACKUP_DIR)
    if os.path.isdir(ac_data):
        _link_tree(ac_data, os.path.join(backup, "data"))
    _make_dir(backup, ours=True)
    _make_dir(os.path.join(backup, "settings"), ours=True)
    _copy_file(ac_config, os.path.join(backup, "settings", "config.json"))
    # where it came from, for information only: a restore never trusts these
    # paths (the file sits in the user's home and anyone could edit it)
    _write_text(
        os.path.join(backup, "backup.json"),
        json.dumps({"data": ac_data, "config": ac_config, "created": time.time()}, indent=2),
    )
    return backup


def _ac_restore_target(meta):
    """Where a restore may write: the Animation Changer found on this Deck, or
    else the paths recorded in backup.json, but only if they are Decky's own
    data/settings folders for a plugin (never anything else)."""
    found = _find_animation_changer()
    if found:
        return found
    data, config = str(meta.get("data") or ""), str(meta.get("config") or "")
    if not data or not config or os.path.basename(config) != "config.json":
        return None
    data_root = os.path.realpath(os.path.join(DECKY_HOME, "data"))
    settings_root = os.path.realpath(os.path.join(DECKY_HOME, "settings"))
    real_data = os.path.realpath(data)
    real_config_dir = os.path.realpath(os.path.dirname(config))
    if os.path.dirname(real_data) != data_root or os.path.dirname(real_config_dir) != settings_root:
        return None
    return real_data, os.path.join(real_config_dir, "config.json")


def _ac_backup_path(name):
    """Path of a backup by folder name; refuses anything outside BACKUP_DIR."""
    name = str(name or "")
    if not name.startswith(_AC_BACKUP_PREFIX) or "/" in name or "\\" in name or ".." in name:
        raise RuntimeError("invalid backup")
    path = os.path.join(BACKUP_DIR, name)
    if os.path.islink(path) or not os.path.isdir(path) or not _inside_home(path):
        raise RuntimeError("backup not found")
    return path


def _list_ac_backups():
    backups = []
    if not os.path.isdir(BACKUP_DIR):
        return backups
    for name in os.listdir(BACKUP_DIR):
        path = os.path.join(BACKUP_DIR, name)
        if not name.startswith(_AC_BACKUP_PREFIX) or not os.path.isdir(path):
            continue
        meta = _load_json(os.path.join(path, "backup.json"), {})
        videos = os.path.join(path, "data", "downloads")
        count = len([n for n in os.listdir(videos) if n.endswith(".webm")]) if os.path.isdir(videos) else 0
        backups.append({"name": name, "created": meta.get("created") or os.path.getmtime(path), "videos": count})
    return sorted(backups, key=lambda b: b["created"], reverse=True)


def _link_tree(src, dst):
    """Mirror src into dst with hardlinks (copies across filesystems)."""
    for root, _, files in os.walk(src):
        target = os.path.join(dst, os.path.relpath(root, src))
        _make_dir(target)
        for name in files:
            source = os.path.join(root, name)
            if os.path.islink(source):
                continue
            _link_or_copy(source, os.path.join(target, name))


async def _import_file(src):
    """Add a video from the Deck's storage as a screensaver. Returns its entry."""
    src = os.path.realpath(src)
    if not os.path.isfile(src):
        raise RuntimeError("file not found")
    kind = _video_kind(src)
    if os.path.splitext(src)[1].lower() not in CUSTOM_EXTS or not kind:
        raise RuntimeError("unsupported file: use .webm or .mp4 (H.264, HEVC, VP9 or AV1)")
    for entry in _state["installed"].values():
        if entry.get("source") == src:
            return entry
    digest = hashlib.sha1(f"{src}:{os.path.getsize(src)}".encode()).hexdigest()[:10]
    video_id = f"local-{digest}"
    name = f"{video_id}.{kind}"
    # a copy from the SD card can take a while: keep the backend responsive
    await asyncio.to_thread(_link_or_copy, src, os.path.join(VIDEOS_DIR, name))
    title = os.path.splitext(os.path.basename(src))[0]
    return _add_local_entry(video_id, name, title, "custom", {"source": src, "screensaver": True})


def _cache_files():
    """Files the plugin can recreate: the catalog cache, leftovers of interrupted
    downloads and conversions, and 16:9 re-encodes no boot/suspend slot uses."""
    files = [REPO_CACHE] if os.path.exists(REPO_CACHE) else []
    for folder in (VIDEOS_DIR, MOVIES_CACHE, CUSTOM_DIR):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            leftover = name.endswith((".part", ".part.webm", ".download")) or (name.startswith(".") and name.endswith(".tmp"))
            if leftover and path not in _in_flight and os.path.isfile(path):
                files.append(path)
    if os.path.isdir(MOVIES_CACHE):
        in_use = {os.path.realpath(os.path.join(MOVIES_DIR, n)) for n in MOVIE_FILES.values()}
        # so is the lead-in the next boot will play
        boot = _state["installed"].get(_state["movies"].get("boot", ""))
        if boot:
            in_use.add(os.path.realpath(_lead_path(boot["id"], _movie_fit(boot))))
        for name in os.listdir(MOVIES_CACHE):
            path = os.path.join(MOVIES_CACHE, name)
            if name.endswith(".webm") and not name.startswith(".") and os.path.realpath(path) not in in_use:
                files.append(path)
    return files


def _merge_move(src, dst):
    """Move src to dst. Folders merge; a file already at dst is kept."""
    if os.path.islink(src):
        return
    if os.path.isdir(src) and os.path.isdir(dst):
        for name in os.listdir(src):
            _merge_move(os.path.join(src, name), os.path.join(dst, name))
        try:
            os.rmdir(src)
        except OSError:
            pass  # something stayed behind (a file both had)
    elif not os.path.lexists(dst):
        shutil.move(src, dst)


def _migrate_old_name():
    """Bring settings, library and custom folder over from an earlier plugin name.
    Videos move before settings, so a state.json here means the library is here
    too; a move cut short (power loss, a full disk) is finished on the next start."""
    settings_root = os.path.dirname(decky.DECKY_PLUGIN_SETTINGS_DIR)
    runtime_root = os.path.dirname(decky.DECKY_PLUGIN_RUNTIME_DIR)
    have_state = os.path.exists(STATE_PATH)
    migrated = _load_json(STATE_PATH, {}).get("migratedFrom", "") if have_state else ""
    for old in _OLD_PLUGIN_NAMES:
        old_settings = os.path.join(settings_root, old)
        old_runtime = os.path.join(runtime_root, old)
        fresh = not have_state and os.path.isfile(os.path.join(old_settings, "state.json"))
        if not fresh and migrated != old:
            continue
        if os.path.isdir(old_runtime):
            os.makedirs(decky.DECKY_PLUGIN_RUNTIME_DIR, exist_ok=True)
            _merge_move(old_runtime, decky.DECKY_PLUGIN_RUNTIME_DIR)
        if fresh:
            os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
            _merge_move(old_settings, decky.DECKY_PLUGIN_SETTINGS_DIR)
            state = _load_json(STATE_PATH, {})
            if isinstance(state, dict):
                state["migratedFrom"] = old
                _write_text(STATE_PATH, json.dumps(state, indent=2))
            decky.logger.info(f"migrated settings and library from '{old}'")
        break
    for old_dir in _OLD_CUSTOM_DIRS:
        if os.path.isdir(old_dir) and not os.path.islink(old_dir) and not os.path.lexists(CUSTOM_DIR):
            os.rename(old_dir, CUSTOM_DIR)
            decky.logger.info(f"renamed {old_dir} to {CUSTOM_DIR}")


def _remove_old_installs():
    """A new name makes Decky install this version next to the old one instead
    of over it, and two copies would fight over the same Steam folders. Once
    the data has moved here, remove the old copy's plugin folder (it stops for
    good when Decky restarts). Returns the names removed."""
    plugins_root = os.path.join(DECKY_HOME, "plugins")
    mine = os.path.realpath(_PLUGIN_DIR)
    removed = []
    for folder in os.listdir(plugins_root) if os.path.isdir(plugins_root) else []:
        path = os.path.join(plugins_root, folder)
        if os.path.islink(path) or not os.path.isdir(path) or os.path.realpath(path) == mine:
            continue
        meta = _load_json(os.path.join(path, "plugin.json"), {})
        if isinstance(meta, dict) and meta.get("name") in _OLD_PLUGIN_NAMES:
            shutil.rmtree(path)
            removed.append(meta["name"])
            decky.logger.info(f"removed the old install '{meta['name']}' ({path})")
    return removed


# old installs removed on this start (the UI asks for a Decky restart)
_removed_old = []


def _public_state():
    return {
        "installed": list(_state["installed"].values()),
        "shuffle": _state["shuffle"],
        "playback": _state["playback"],
        "classics": _state["classics"],
        "classicOptions": _state["classicOptions"],
        "hasGiphyKey": bool(_state["giphyKey"]),
        "movies": _state["movies"],
        "animationChangerFound": _find_animation_changer() is not None,
        "importedAnimationChanger": _state["importedAnimationChanger"],
        "shuffleFolder": SHUFFLE_FOLDER,
        "device": {"setting": _state["device"], "kind": _device_kind(), "detected": _detect_device()},
        "defaultFit": _default_fit(),
        "screensaverFit": _state["screensaverFit"],
        "screensaversDir": SCREENSAVERS_DIR,
        "customDir": CUSTOM_DIR,
        "removedOldInstalls": _removed_old,
        "locale": _state["locale"],
    }


class Plugin:
    """Decky plugin entry point."""

    async def _main(self):
        global _repo
        _drop_root()
        os.makedirs(VIDEOS_DIR, exist_ok=True)
        try:
            _make_dir(SCREENSAVERS_DIR)
            if not os.path.isdir(CUSTOM_DIR):
                _make_dir(CUSTOM_DIR)
        except Exception:  # pylint: disable=broad-except
            # a folder pointing somewhere odd must not keep the whole plugin from loading
            decky.logger.exception("could not prepare the screensaver or custom video folder")
        loaded = _load_json(STATE_PATH, {})
        loaded = loaded if isinstance(loaded, dict) else {}
        _state["installed"] = _checked_library(loaded.get("installed"))
        _state["migratedFrom"] = str(loaded.get("migratedFrom", ""))
        for entry in _state["installed"].values():
            src = entry.get("source", "")
            for old_dir in _OLD_CUSTOM_DIRS:
                if src.startswith(old_dir + os.sep):
                    entry["source"] = CUSTOM_DIR + src[len(old_dir):]
        loaded_shuffle = loaded.get("shuffle", {})
        _state["shuffle"].update(loaded_shuffle)
        # before plays/seconds were split there was one "clipSeconds" for everything
        if "clipSeconds" in _state["shuffle"]:
            if "classicSeconds" not in loaded_shuffle:
                _state["shuffle"]["classicSeconds"] = _state["shuffle"]["clipSeconds"]
            del _state["shuffle"]["clipSeconds"]
        _state["playback"].update(loaded.get("playback", {}))
        _state["classics"] = [c for c in loaded.get("classics", []) if c in CLASSICS]
        _state["classicOptions"] = {k: v for k, v in loaded.get("classicOptions", {}).items() if k in CLASSICS}
        _state["giphyKey"] = loaded.get("giphyKey", "")
        if _LOCALE_RE.match(str(loaded.get("locale", ""))):
            _state["locale"] = loaded["locale"]
        _state["movies"].update(loaded.get("movies", {}))
        _state["importedAnimationChanger"] = loaded.get("importedAnimationChanger", False)
        if loaded.get("device") in DEVICE_CHOICES:
            _state["device"] = loaded["device"]
        if loaded.get("screensaverFit") in FITS:
            _state["screensaverFit"] = loaded["screensaverFit"]
        try:
            decky.logger.info(f"device: {_detect_device()} (setting: {_state['device']})")
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("device detection failed")
            _detected_fallback()
        _state["lastBootId"] = loaded.get("lastBootId", "")
        _repo = _load_json(REPO_CACHE, _repo)

        # never leave the panel dark across a plugin/Steam restart
        if os.path.exists(_DISPLAY_OFF_FLAG):
            try:
                _set_backlight(True)
            except Exception:  # pylint: disable=broad-except
                decky.logger.exception("failed to restore backlight")

        # refresh player files in case the plugin was updated
        try:
            for folder in _OLD_SHUFFLE_FOLDERS:
                _remove_folder(folder)
            for video_id in list(_state["installed"]):
                entry = _state["installed"][video_id]
                if not os.path.exists(_video_path(video_id)):
                    _remove_folder(entry["folder"])
                    del _state["installed"][video_id]
                    continue
                if not _FOLDER_RE.match(entry["folder"]):
                    _remove_folder(entry["folder"])
                    entry["folder"] = _folder_name(entry["title"] or video_id, video_id)
                if not entry.get("videoDuration"):
                    entry["videoDuration"] = _video_duration(_video_path(video_id))
                # everything installed before the library existed was a screensaver
                entry.setdefault("screensaver", True)
                entry.setdefault("shuffleExclude", False)
                if entry["type"] == "gif" and "tags" not in entry:
                    # GIFs added before tags existed: use the words of the title
                    entry["tags"] = _clean_tags(_slug_tags(re.sub(r"[^a-z0-9]+", "-", entry["title"].lower()), video_id))
                _sync_entry(video_id)
            for classic_id in _state["classics"]:
                _write_classic(classic_id)
            _sync_shuffle()
            _save_state()
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("failed to refresh screensaver folders")

        # "shuffle on boot" runs once per system boot, not on every plugin
        # reload (Decky restarts plugins on updates and its own restarts)
        try:
            boot_id = _boot_id()
            first_start = boot_id != _state["lastBootId"]
            _state["lastBootId"] = boot_id
            if first_start and _device_kind() == "tv":
                # the boot video picked last session, whose lead-in is ready; the
                # new pick comes after Steam's startup, for the next boot
                await _apply_movies(boot_lead=True)
                self._boot_hold = True
                self._startup_task = asyncio.get_running_loop().create_task(self._after_first_startup())
            else:
                if _state["movies"]["shuffleOnBoot"] and first_start:
                    _shuffle_movies()
                await _apply_movies()
            _save_state()
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("failed to apply boot/suspend videos")
        self._convert_task = asyncio.get_running_loop().create_task(self._convert_gifs())
        decky.logger.info("Decky Animations backend loaded")

    async def _after_first_startup(self):
        """TV, first start of a boot: once Steam's startup is over, drop the
        lead-in (a Steam restart needs none) and do the boot shuffle."""
        try:
            await asyncio.sleep(BOOT_LEAD_HOLD_SEC)
            if _state["movies"]["shuffleOnBoot"]:
                _shuffle_movies()
            await _apply_movies()
            _save_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("failed to re-apply the boot video after startup")

    async def _convert_gifs(self):
        """GIFs saved as MP4 by versions before 0.14.1 play black (no H.264 in Steam):
        convert them to WebM in the background, one by one."""
        if not _FFMPEG:
            return
        done = 0
        for video_id, entry in list(_state["installed"].items()):
            if entry.get("type") != "gif" or not str(entry.get("file", "")).endswith(".mp4"):
                continue
            src = _video_path(video_id)
            if not os.path.isfile(src):
                continue
            dest = os.path.join(VIDEOS_DIR, f"{video_id}.webm")
            try:
                await _to_webm(src, dest)
                entry["file"] = f"{video_id}.webm"
                entry["videoDuration"] = _video_duration(dest)
                # state first, then the old file: a restart in between must not
                # leave an entry pointing at a file that is gone
                _save_state()
                os.remove(src)
                _sync_entry(video_id)
                done += 1
            except asyncio.CancelledError:
                raise
            except Exception:  # pylint: disable=broad-except
                decky.logger.exception(f"could not convert {video_id} to webm")
        if done:
            _sync_shuffle()
            _save_state()
            decky.logger.info(f"converted {done} GIF(s) from mp4 to webm")

    async def _unload(self):
        for task in (getattr(self, "_convert_task", None), getattr(self, "_startup_task", None), _lead_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # pylint: disable=broad-except
                    pass
        if os.path.exists(_DISPLAY_OFF_FLAG):
            try:
                _set_backlight(True)
            except Exception:  # pylint: disable=broad-except
                decky.logger.exception("failed to restore backlight")
        decky.logger.info("Decky Animations backend unloaded")

    async def _uninstall(self):
        for entry in _state["installed"].values():
            _remove_folder(entry["folder"])
        for classic_id in _state["classics"]:
            _remove_folder(_classic_folder(classic_id))
        _remove_folder(SHUFFLE_FOLDER)
        _remove_folder(PREVIEW_FOLDER)
        # Steam would keep playing the plugin's boot/suspend videos otherwise
        try:
            _restore_movie_slots()
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("could not restore the boot/suspend videos")
        decky.logger.info("Decky Animations uninstalled; screensaver folders and boot/suspend videos removed")

    async def get_repo(self, force: bool = False):
        """Return the steamdeckrepo catalog, cached for REPO_TTL_SEC."""
        global _repo
        if not force and _repo["posts"] and time.time() - _repo["fetched_at"] < REPO_TTL_SEC:
            return {"ok": True, "posts": _repo["posts"]}
        try:
            async with aiohttp.ClientSession(timeout=_API_TIMEOUT) as web:
                async with web.get(REPO_URL, ssl=_SSL_CTX) as res:
                    if res.status == 429:
                        raise RuntimeError("steamdeckrepo rate limit hit, try again in a minute")
                    if res.status != 200:
                        raise RuntimeError(f"steamdeckrepo returned HTTP {res.status}")
                    data = await res.json(content_type=None)
            posts = [_slim(p) for p in data["posts"] if p.get("type") in ("boot_video", "suspend_video") and p.get("video")]
            _repo = {"fetched_at": time.time(), "posts": posts}
            _write_text(REPO_CACHE, json.dumps(_repo))
            return {"ok": True, "posts": posts}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("get_repo failed")
            if _repo["posts"]:
                return {"ok": True, "posts": _repo["posts"], "stale": True, "error": str(err)}
            return {"ok": False, "error": str(err)}

    async def get_state(self):
        return _public_state()

    async def install(self, post: dict):
        """Download a repo video into the library."""
        try:
            video_id = post.get("id", "")
            if not _ID_RE.match(video_id):
                return {"ok": False, "error": "invalid id"}
            dest = os.path.join(VIDEOS_DIR, video_id + ".webm")
            if not os.path.exists(dest):
                # the download endpoint counts the download on the site; the CDN link is the fallback
                urls = [DOWNLOAD_URL.format(id=video_id)]
                if str(post.get("video", "")).startswith("https://"):
                    urls.append(post["video"])
                last_error = None
                for url in urls:
                    try:
                        await _download(url, dest, "webm")
                        break
                    except Exception as err:  # pylint: disable=broad-except
                        decky.logger.warning(f"download from {url} failed: {err}")
                        last_error = err
                else:
                    raise RuntimeError(f"download failed: {last_error}")

            entry = _state["installed"].get(video_id)
            if not entry:
                entry = {k: post.get(k, "") for k in ("id", "title", "author", "thumbnail", "video", "duration", "type", "url")}
                entry["folder"] = _folder_name(entry["title"] or video_id, video_id)
                entry.update(boomerang=False, screensaver=False, shuffleExclude=False, addedAt=time.time())
                _state["installed"][video_id] = entry
            entry["videoDuration"] = _video_duration(dest)
            _sync_entry(video_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("install failed")
            return {"ok": False, "error": str(err)}

    async def uninstall(self, video_id: str):
        return await self.uninstall_many([video_id])

    async def uninstall_many(self, video_ids: list):
        """Remove several library videos at once (batch selection)."""
        try:
            ids = [v for v in video_ids if v in _state["installed"]]
            if not ids:
                return {"ok": False, "error": "not installed"}
            for video_id in ids:
                _uninstall_entry(video_id)
            await _apply_movies()
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("uninstall failed")
            return {"ok": False, "error": str(err)}

    async def import_video(self, path: str):
        """Import one video file picked on the Deck."""
        try:
            await _import_file(path)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("import_video failed")
            return {"ok": False, "error": str(err)}

    async def import_url(self, url: str):
        """Download a direct video link (.webm/.mp4) into the custom folder and
        add it to the library, like a file picked on the Deck."""
        try:
            url = str(url or "").strip()
            if not url.lower().startswith("https://"):
                return {"ok": False, "error": "use a direct https link to a .webm or .mp4 file"}
            base = re.sub(r"[^\w .()-]+", "", os.path.basename(unquote(url.split("?")[0].split("#")[0])))
            stem = os.path.splitext(base)[0].strip(" .") or "video"
            _make_dir(CUSTOM_DIR)
            tmp = await _stream_to_file(url, os.path.join(CUSTOM_DIR, stem))
            try:
                kind = _video_kind(tmp)
                if not kind:
                    raise RuntimeError("not a .webm or .mp4 video")
                dest = os.path.join(CUSTOM_DIR, f"{stem}.{kind}")
                n = 2
                while os.path.lexists(dest):
                    dest = os.path.join(CUSTOM_DIR, f"{stem} ({n}).{kind}")
                    n += 1
                os.replace(tmp, dest)
            finally:
                if os.path.lexists(tmp):
                    os.remove(tmp)
            entry = await _import_file(dest)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state(), "title": entry["title"]}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("import_url failed")
            return {"ok": False, "error": str(err)}

    async def scan_custom_folder(self):
        """Import every supported video in CUSTOM_DIR that isn't installed yet."""
        try:
            known = {e.get("source") for e in _state["installed"].values()}
            added, skipped = 0, []
            for name in sorted(os.listdir(CUSTOM_DIR)):
                src = os.path.realpath(os.path.join(CUSTOM_DIR, name))
                if not os.path.isfile(src) or src in known:
                    continue
                try:
                    await _import_file(src)
                    added += 1
                except (RuntimeError, OSError):
                    skipped.append(name)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state(), "added": added, "skipped": skipped}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("scan_custom_folder failed")
            return {"ok": False, "error": str(err)}

    async def set_options(self, video_id: str, patch: dict):
        """Per-video options: screensaver (bool, listed in Steam), boomerang (bool),
        fit, disabled (bool, out of everything), shuffleExclude (bool, kept out of
        boot shuffle), tags (list of str), title (str)."""
        return await self.set_options_many([video_id], patch)

    async def set_options_many(self, video_ids: list, patch: dict):
        """The same patch on several library videos at once (batch selection)."""
        try:
            ids = [v for v in video_ids if v in _state["installed"]]
            if not ids:
                return {"ok": False, "error": "not installed"}
            for video_id in ids:
                _patch_entry(video_id, patch)
            if "disabled" in patch or "movieFit" in patch:
                # a disabled video leaves the boot/suspend slots it held; a new
                # size re-encodes the slots it is in
                await _apply_movies()
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_options failed")
            return {"ok": False, "error": str(err)}

    async def get_storage(self):
        """Disk use: library by type (hardlinks counted once) and clearable cache."""
        try:
            by_type, seen = {}, set()
            for video_id, entry in _state["installed"].items():
                path = _video_path(video_id)
                if not os.path.exists(path):
                    continue
                st = os.stat(path)
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
                bucket = by_type.setdefault(entry["type"], {"bytes": 0, "count": 0})
                bucket["bytes"] += st.st_size
                bucket["count"] += 1
            return {"ok": True, "library": by_type, "cache": sum(os.path.getsize(p) for p in _cache_files())}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("get_storage failed")
            return {"ok": False, "error": str(err)}

    async def clear_cache(self):
        """Delete what can be rebuilt: the catalog cache, partial downloads and
        the preview folder. The library itself is never touched."""
        global _repo
        try:
            freed = 0
            for path in _cache_files():
                freed += os.path.getsize(path)
                os.remove(path)
            _remove_folder(PREVIEW_FOLDER)
            _repo = {"fetched_at": 0, "posts": []}
            return {"ok": True, "freed": freed}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("clear_cache failed")
            return {"ok": False, "error": str(err)}

    async def prepare_preview(self, video_id: str):
        """Point the preview folder at any library video (screensaver or not),
        with its current options, so it can be shown full screen."""
        try:
            entry = _state["installed"].get(video_id)
            if not entry:
                return {"ok": False, "error": "not installed"}
            src = _video_path(video_id)
            fit = entry.get("fit") or _default_fit()
            boomerang = entry["boomerang"]
            if entry.get("type") in ("boot", "suspend"):
                # show it the way Steam will play it at boot/suspend, framed by the
                # player itself: re-encoding here made a preview wait 15-25 s
                movie_fit = entry.get("movieFit") if entry.get("movieFit") in MOVIE_FITS else _state["movies"].get("fit", "original")
                boomerang = False
                fit = {"original": "cover", "contain": "contain", "cover": "cover", "stretch": "fill"}[movie_fit]
            name = "video" + os.path.splitext(src)[1]
            _remove_folder(PREVIEW_FOLDER)
            path = _write_player(
                PREVIEW_FOLDER,
                {"mode": "single", "videos": [name], "fits": [fit], "boomerang": boomerang, "plays": 0},
            )
            _link_or_copy(src, os.path.join(path, name))
            return {"ok": True, "folder": PREVIEW_FOLDER}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("prepare_preview failed")
            return {"ok": False, "error": str(err)}

    async def prepare_preview_media(self, url: str, kind: str = "video"):
        """Point the preview folder at something online, without adding it to the
        library: a video ("video", e.g. a steamdeckrepo post) or an animated image
        ("image", e.g. a GIPHY WebP), shown with the default screensaver size."""
        try:
            url = str(url or "")
            if not url.startswith("https://"):
                return {"ok": False, "error": "only https links can be previewed"}
            _remove_folder(PREVIEW_FOLDER)
            if kind == "image":
                path = os.path.join(SCREENSAVERS_DIR, PREVIEW_FOLDER)
                _make_dir(path, ours=True)
                fit = {"none": "scale-down", "fill": "fill"}.get(_default_fit(), _default_fit())
                _write_text(
                    os.path.join(path, "index.html"),
                    "<!DOCTYPE html><html><head><meta charset='UTF-8'><title>Decky Screensaver</title>"
                    "<style>html,body{margin:0;width:100%;height:100%;background:#000;overflow:hidden}"
                    f"img{{width:100%;height:100%;object-fit:{fit};display:block}}</style></head>"
                    f"<body><img src=\"{html.escape(url, quote=True)}\"></body></html>",
                )
                _write_marker(path)
            else:
                path = _write_player(
                    PREVIEW_FOLDER,
                    {"mode": "single", "videos": [url], "fits": [_default_fit()], "boomerang": False, "plays": 0},
                )
            return {"ok": True, "folder": PREVIEW_FOLDER}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("prepare_preview_media failed")
            return {"ok": False, "error": str(err)}

    async def get_classic_pages(self):
        """Every generated screensaver as one self-contained page, with its current
        options, so the plugin's cards can run the real animation as a thumbnail."""
        try:
            return {"ok": True, "pages": {c: _classic_page(c) for c in CLASSICS}}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("get_classic_pages failed")
            return {"ok": False, "error": str(err)}

    async def prepare_preview_classic(self, classic_id: str):
        """Point the preview folder at a generated screensaver, installed or not."""
        try:
            if classic_id not in CLASSICS:
                return {"ok": False, "error": "unknown classic"}
            _remove_folder(PREVIEW_FOLDER)
            path = os.path.join(SCREENSAVERS_DIR, PREVIEW_FOLDER)
            _write_classic_files(path, classic_id, standalone=False)
            _write_marker(path)
            return {"ok": True, "folder": PREVIEW_FOLDER}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("prepare_preview_classic failed")
            return {"ok": False, "error": str(err)}

    async def boot_video_hold(self):
        """Asked once by the frontend at load: should it hold the boot video
        until the HDMI link is up? Only on the first start of a system boot on a
        TV whose link the kernel reports."""
        hold = getattr(self, "_boot_hold", False)
        self._boot_hold = False
        if not hold:
            return {"hold": False}
        try:
            state = _hdmi_link_state()
        except Exception:  # pylint: disable=broad-except
            decky.logger.exception("could not read the kernel log")
            state = None
        decky.logger.info(f"boot video hold: HDMI link {state or 'not reported'}, lead-in {_boot_lead_active}")
        return {"hold": state == "down", "leadSec": BOOT_LEAD_SEC if _boot_lead_active else 0}

    async def hdmi_link_up(self):
        try:
            return _hdmi_link_state() != "down"
        except Exception:  # pylint: disable=broad-except
            return True

    async def log_frontend(self, message: str):
        decky.logger.info(f"frontend: {str(message)[:300]}")
        return True

    async def end_preview(self):
        """Remove the preview folder so it doesn't linger in Steam's list."""
        _remove_folder(PREVIEW_FOLDER)
        return {"ok": True}

    async def set_movie(self, slot: str, video_id: str):
        """Use a library video (or "" for Steam's default) as the boot/suspend/throbber video."""
        try:
            if slot not in MOVIE_FILES:
                return {"ok": False, "error": "unknown slot"}
            video_id = str(video_id or "")
            # any library video works: Steam's player sniffs the container, so an
            # MP4 behind the .webm override name plays fine (checked on a Deck)
            if video_id and video_id not in _state["installed"]:
                return {"ok": False, "error": "not installed"}
            _state["movies"][slot] = video_id
            await _apply_movies()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_movie failed")
            return {"ok": False, "error": str(err)}

    async def shuffle_movies(self):
        """Pick new random boot/suspend/throbber videos right now."""
        try:
            _shuffle_movies()
            await _apply_movies()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("shuffle_movies failed")
            return {"ok": False, "error": str(err)}

    async def set_movie_options(self, patch: dict):
        if "shuffleOnBoot" in patch:
            _state["movies"]["shuffleOnBoot"] = bool(patch["shuffleOnBoot"])
        if patch.get("randomizeEveryMin") in RANDOMIZE_EVERY_CHOICES:
            _state["movies"]["randomizeEveryMin"] = patch["randomizeEveryMin"]
            # count the interval from now, not from the last boot
            _state["movies"]["lastShuffle"] = time.time()
        error = ""
        if patch.get("fit") in MOVIE_FITS and patch["fit"] != _state["movies"].get("fit"):
            _state["movies"]["fit"] = patch["fit"]
            try:
                await _apply_movies()
            except Exception as err:  # pylint: disable=broad-except
                decky.logger.exception("re-applying movies failed")
                error = str(err)
        # saved either way: the choice is valid even if applying it failed
        _save_state()
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "state": _public_state()}

    async def set_locale(self, locale: str):
        """The UI language, so clocks installed without their own locale show the date in it."""
        try:
            locale = str(locale or "")
            if locale and not _LOCALE_RE.match(locale):
                return {"ok": False, "error": "invalid locale"}
            if locale != _state["locale"]:
                _state["locale"] = locale
                for classic_id in _state["classics"]:
                    _write_classic(classic_id)
                _sync_shuffle()
                _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_locale failed")
            return {"ok": False, "error": str(err)}

    async def get_ac_backups(self):
        try:
            return {"ok": True, "backups": _list_ac_backups()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("get_ac_backups failed")
            return {"ok": False, "error": str(err)}

    async def backup_animation_changer(self):
        """Only back up Animation Changer (nothing is imported)."""
        try:
            found = _find_animation_changer()
            if not found:
                return {"ok": False, "error": "Animation Changer settings not found"}
            backup = _ac_backup(*found)
            return {"ok": True, "backup": backup, "backups": _list_ac_backups()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("backup_animation_changer failed")
            return {"ok": False, "error": str(err)}

    async def restore_ac_backup(self, name: str):
        """Put a backup's videos and config back into Animation Changer. Its
        current config is kept as config.json.before-restore."""
        try:
            path = _ac_backup_path(name)
            meta = _load_json(os.path.join(path, "backup.json"), {})
            target = _ac_restore_target(meta if isinstance(meta, dict) else {})
            if not target:
                return {"ok": False, "error": "don't know where Animation Changer keeps its files"}
            ac_data, ac_config = target
            if os.path.isdir(os.path.join(path, "data")):
                _link_tree(os.path.join(path, "data"), ac_data)
            saved = os.path.join(path, "settings", "config.json")
            if os.path.isfile(saved) and not os.path.islink(saved):
                _make_dir(os.path.dirname(ac_config))
                if os.path.isfile(ac_config):
                    _copy_file(ac_config, ac_config + ".before-restore")
                _copy_file(saved, ac_config)
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("restore_ac_backup failed")
            return {"ok": False, "error": str(err)}

    async def delete_ac_backup(self, name: str):
        """Delete one backup (hardlinked videos still in use elsewhere stay there)."""
        try:
            shutil.rmtree(_ac_backup_path(name))
            return {"ok": True, "backups": _list_ac_backups()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("delete_ac_backup failed")
            return {"ok": False, "error": str(err)}

    async def import_animation_changer(self):
        """Bring Animation Changer's downloaded videos and choices into the
        library (hardlinks: its own copy stays untouched). No backup here;
        that's a separate action."""
        try:
            found = _find_animation_changer()
            if not found:
                return {"ok": False, "error": "Animation Changer settings not found"}
            ac_data, ac_config = found
            config = _load_json(ac_config, {})

            # 2. downloaded videos -> library (same ids as our steamdeckrepo installs)
            imported, already, missing = 0, 0, []
            for anim in config.get("downloads", []):
                video_id = str(anim.get("id", ""))
                src = os.path.join(ac_data, "downloads", f"{video_id}.webm")
                if not _ID_RE.match(video_id) or not os.path.isfile(src):
                    missing.append(anim.get("name") or video_id)
                    continue
                if video_id in _state["installed"]:
                    already += 1
                    continue
                name = f"{video_id}.webm"
                _link_or_copy(src, os.path.join(VIDEOS_DIR, name))
                _add_local_entry(
                    video_id,
                    name,
                    str(anim.get("name") or video_id),
                    "suspend" if anim.get("target") == "suspend" else "boot",
                    {
                        "author": str(anim.get("author") or ""),
                        "thumbnail": str(anim.get("preview_image") or ""),
                        "video": str(anim.get("preview_video") or ""),
                        "url": str(anim.get("source") or ""),
                    },
                )
                imported += 1

            # 3. choices: current videos, shuffle on boot, shuffle exclusions
            for video_id in config.get("shuffle_exclusions", []):
                if video_id in _state["installed"]:
                    _state["installed"][video_id]["shuffleExclude"] = True
            for slot in MOVIE_FILES:
                video_id = config.get(slot, "")
                if video_id in _state["installed"]:
                    _state["movies"][slot] = video_id
            _state["movies"]["shuffleOnBoot"] = config.get("randomize") == "all"
            _state["importedAnimationChanger"] = True
            await _apply_movies()
            _save_state()

            skipped_other = len(config.get("custom_animations", [])) + len(config.get("custom_sets", []))
            return {
                "ok": True,
                "state": _public_state(),
                "imported": imported,
                "already": already,
                "missing": missing,
                "skippedOther": skipped_other,
            }
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("import_animation_changer failed")
            return {"ok": False, "error": str(err)}

    async def set_classic_options(self, classic_id: str, patch: dict):
        try:
            if classic_id not in CLASSICS:
                return {"ok": False, "error": "unknown classic"}
            # changes go to a copy, kept only once the whole patch is valid
            options = dict(_state["classicOptions"].get(classic_id, {}))
            if "shuffleInclude" in patch:
                options["shuffleInclude"] = bool(patch["shuffleInclude"])
            look = False
            if "disabled" in patch:
                options["disabled"] = bool(patch["disabled"])
                look = True  # rewrites (or removes) its Steam folder
            for key in ("color", "color2", "clockColor"):
                if key in patch:
                    color = str(patch[key] or "")
                    if color and not _COLOR_RE.match(color):
                        return {"ok": False, "error": "invalid color"}
                    options[key] = color
                    look = True
            if classic_id in OLED_ART and "clock" in patch:
                options["clock"] = bool(patch["clock"])
                look = True
            if classic_id in CLOCKS or classic_id in OLED_ART:
                for key in ("x", "y"):
                    if key in patch:
                        options[key] = max(0, min(100, int(patch[key])))
                        look = True
                for key, allowed in _CLOCK_ENUMS.items():
                    if key in patch:
                        if patch[key] not in allowed:
                            return {"ok": False, "error": f"invalid {key}"}
                        options[key] = patch[key]
                        look = True
                for key in _CLOCK_BOOLS:
                    if key in patch:
                        options[key] = bool(patch[key])
                        look = True
                if "dim" in patch:
                    options["dim"] = max(20, min(100, int(patch["dim"])))
                    look = True
                if "locale" in patch:
                    locale = str(patch["locale"] or "")
                    if locale and not _LOCALE_RE.match(locale):
                        return {"ok": False, "error": "invalid locale"}
                    options["locale"] = locale
                    look = True
            _state["classicOptions"][classic_id] = options
            if look and classic_id in _state["classics"]:
                _write_classic(classic_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_classic_options failed")
            return {"ok": False, "error": str(err)}

    async def set_many(self, ids: list, patch: dict):
        """Batch "in rotation" changes: shuffleInclude (screensavers, incl.
        "classic:<id>") and shuffleExclude (boot/suspend randomization)."""
        try:
            for item in ids:
                item = str(item)
                if item.startswith("classic:"):
                    classic_id = item[len("classic:"):]
                    if classic_id in CLASSICS and "shuffleInclude" in patch:
                        _state["classicOptions"].setdefault(classic_id, {})["shuffleInclude"] = bool(patch["shuffleInclude"])
                    continue
                entry = _state["installed"].get(item)
                if not entry:
                    continue
                for key in ("shuffleInclude", "shuffleExclude"):
                    if key in patch:
                        entry[key] = bool(patch[key])
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_many failed")
            return {"ok": False, "error": str(err)}

    async def install_classic(self, classic_id: str):
        try:
            if classic_id not in CLASSICS:
                return {"ok": False, "error": "unknown classic"}
            _write_classic(classic_id)
            if classic_id not in _state["classics"]:
                _state["classics"].append(classic_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state(), "folder": _classic_folder(classic_id)}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("install_classic failed")
            return {"ok": False, "error": str(err)}

    async def uninstall_classic(self, classic_id: str):
        return await self.uninstall_classics([classic_id])

    async def uninstall_classics(self, classic_ids: list):
        """Remove several generated screensavers at once (batch selection)."""
        try:
            for classic_id in classic_ids:
                if classic_id in _state["classics"]:
                    _state["classics"].remove(classic_id)
                    _remove_folder(_classic_folder(classic_id))
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("uninstall_classic failed")
            return {"ok": False, "error": str(err)}

    async def restore_classic_options(self, classic_id: str, options: dict):
        """Put a generated screensaver's options back exactly as given (the Cancel
        of its Options dialog), then rewrite its page."""
        try:
            if classic_id not in CLASSICS or not isinstance(options, dict):
                return {"ok": False, "error": "invalid"}
            allowed = {"shuffleInclude", "disabled", "color", "color2", "clockColor", "clock", "x", "y", "dim", "locale",
                       "seconds", "date", *_CLOCK_ENUMS}
            clean = {k: v for k, v in options.items() if k in allowed}
            for key in ("color", "color2", "clockColor"):
                if clean.get(key) and not _COLOR_RE.match(str(clean[key])):
                    clean.pop(key)
            for key, values in _CLOCK_ENUMS.items():
                if key in clean and clean[key] not in values:
                    clean.pop(key)
            _state["classicOptions"][classic_id] = clean
            if classic_id in _state["classics"]:
                _write_classic(classic_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("restore_classic_options failed")
            return {"ok": False, "error": str(err)}

    async def set_classic_options_many(self, classic_ids: list, patch: dict):
        """The same option patch on several generated screensavers (batch selection)."""
        result = {"ok": False, "error": "nothing to change"}
        for classic_id in classic_ids:
            result = await self.set_classic_options(classic_id, patch)
            if not result.get("ok"):
                return result
        return result

    async def set_giphy_key(self, key: str):
        _state["giphyKey"] = (key or "").strip()
        _save_state()
        return {"ok": True, "state": _public_state()}

    async def search_gifs(self, query: str = "", offset: int = 0):
        """GIPHY search (or trending when query is empty). Needs the user's API key."""
        if not _state["giphyKey"]:
            return {"ok": False, "error": "no GIPHY API key"}
        try:
            params = {"api_key": _state["giphyKey"], "limit": "30", "offset": str(int(offset)), "rating": "pg-13"}
            endpoint = "trending"
            if query.strip():
                endpoint = "search"
                params["q"] = query.strip()[:50]
            async with aiohttp.ClientSession(timeout=_API_TIMEOUT) as web:
                async with web.get(GIPHY_API.format(endpoint=endpoint), params=params, ssl=_SSL_CTX) as res:
                    if res.status in (401, 403):
                        raise RuntimeError("GIPHY rejected the API key")
                    if res.status == 429:
                        raise RuntimeError("GIPHY rate limit hit, try again later")
                    if res.status != 200:
                        raise RuntimeError(f"GIPHY returned HTTP {res.status}")
                    data = await res.json(content_type=None)
            gifs = []
            for gif in data.get("data", []):
                images = gif.get("images", {})
                still = images.get("fixed_width", {})
                original = images.get("original", {})
                gifs.append(
                    {
                        "id": gif["id"],
                        "title": gif.get("title") or gif["id"],
                        "thumbnail": still.get("webp") or still.get("url", ""),
                        # animated WebP at full size, for the full-screen preview
                        # (GIPHY's MP4 is H.264, which Steam cannot decode)
                        "full": original.get("webp") or still.get("webp") or still.get("url", ""),
                        "width": int(still.get("width") or 200),
                        "height": int(still.get("height") or 150),
                        "url": gif.get("url", ""),
                        "tags": _clean_tags(_slug_tags(gif.get("slug"), gif["id"]) + [gif.get("username") or ""]),
                    }
                )
            total = data.get("pagination", {}).get("total_count", len(gifs))
            return {"ok": True, "gifs": gifs, "total": total}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("search_gifs failed")
            return {"ok": False, "error": str(err)}

    async def install_gif(self, gif: dict):
        """Download a GIPHY GIF as MP4 (smaller and smoother than the .gif), convert
        it to WebM (Steam cannot decode H.264) and add it."""
        try:
            gif_id = str(gif.get("id", ""))
            if not _GIPHY_ID_RE.match(gif_id):
                return {"ok": False, "error": "invalid GIPHY id"}
            video_id = f"gif-{gif_id}"[:32]
            if video_id not in _state["installed"]:
                name = f"{video_id}.mp4"
                await _download(GIPHY_MP4.format(id=gif_id), os.path.join(VIDEOS_DIR, name), "mp4")
                if _FFMPEG:
                    webm = f"{video_id}.webm"
                    try:
                        await _to_webm(os.path.join(VIDEOS_DIR, name), os.path.join(VIDEOS_DIR, webm))
                    finally:
                        # converted or not, the H.264 file is of no use (Steam can't play it)
                        os.remove(os.path.join(VIDEOS_DIR, name))
                    name = webm
                title = str(gif.get("title") or "GIF").strip()[:80] or "GIF"
                thumb = str(gif.get("thumbnail") or "")
                extra = {
                    "author": "GIPHY",
                    "thumbnail": thumb if thumb.startswith("https://") else "",
                    "url": str(gif.get("url") or ""),
                    "screensaver": True,
                    "tags": _clean_tags(list(gif.get("tags") or [])),
                }
                _add_local_entry(video_id, name, title, "gif", extra)
                _sync_shuffle()
                _save_state()
            return {"ok": True, "state": _public_state(), "folder": _state["installed"][video_id]["folder"]}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("install_gif failed")
            return {"ok": False, "error": str(err)}

    async def set_playback(self, patch: dict):
        """Play-count limit for single-video screensavers, and what happens after."""
        try:
            playback = _state["playback"]
            if "limit" in patch:
                playback["limit"] = bool(patch["limit"])
            if "plays" in patch:
                playback["plays"] = max(1, min(100, int(patch["plays"])))
            if patch.get("after") in ("black", "off"):
                playback["after"] = patch["after"]
            if "pageMinutes" in patch:
                playback["pageMinutes"] = max(0, min(240, int(patch["pageMinutes"])))
                for classic_id in _state["classics"]:
                    _write_classic(classic_id)
            for video_id in _state["installed"]:
                _sync_entry(video_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_playback failed")
            return {"ok": False, "error": str(err)}

    async def set_display_power(self, on: bool):
        """Backlight fallback for turning the display off/on (the frontend
        prefers gamescope, which switches the panel itself off)."""
        try:
            _set_backlight(bool(on))
            return {"ok": True}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_display_power failed")
            return {"ok": False, "error": str(err)}

    async def set_screensaver_fit(self, fit: str):
        """Screensaver size for every video without its own: "auto" or one of FITS."""
        try:
            if fit != "auto" and fit not in FITS:
                return {"ok": False, "error": "invalid size"}
            _state["screensaverFit"] = fit
            for video_id in _state["installed"]:
                _sync_entry(video_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_screensaver_fit failed")
            return {"ok": False, "error": str(err)}

    async def reset_fits(self, kind: str):
        """Drop every video's own size so all follow the global one again.
        kind: "screensaver" (player size) or "movie" (boot/suspend size)."""
        try:
            key = {"screensaver": "fit", "movie": "movieFit"}.get(kind)
            if not key:
                return {"ok": False, "error": "invalid kind"}
            changed = [vid for vid, e in _state["installed"].items() if key in e]
            for video_id in changed:
                _state["installed"][video_id].pop(key, None)
                if kind == "screensaver":
                    _sync_entry(video_id)
            if kind == "screensaver":
                _sync_shuffle()
            else:
                await _apply_movies()
            _save_state()
            return {"ok": True, "state": _public_state(), "count": len(changed)}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("reset_fits failed")
            return {"ok": False, "error": str(err)}

    async def set_device(self, choice: str):
        """'auto', 'handheld' or 'tv': which settings and defaults to use."""
        try:
            if choice not in DEVICE_CHOICES:
                return {"ok": False, "error": "invalid device"}
            _state["device"] = choice
            # video defaults (fit) depend on it
            for video_id in _state["installed"]:
                _sync_entry(video_id)
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_device failed")
            return {"ok": False, "error": str(err)}

    async def set_shuffle(self, patch: dict):
        try:
            shuffle = _state["shuffle"]
            if "enabled" in patch:
                shuffle["enabled"] = bool(patch["enabled"])
            if "boomerang" in patch:
                shuffle["boomerang"] = bool(patch["boomerang"])
            if "playsPerVideo" in patch:
                shuffle["playsPerVideo"] = max(1, min(20, int(patch["playsPerVideo"])))
            if "classicSeconds" in patch:
                shuffle["classicSeconds"] = max(5, min(600, int(patch["classicSeconds"])))
            if patch.get("order") in ("random", "sequence"):
                shuffle["order"] = patch["order"]
            if isinstance(patch.get("sequence"), list):
                shuffle["sequence"] = [str(k) for k in patch["sequence"]][:1000]
            _sync_shuffle()
            _save_state()
            return {"ok": True, "state": _public_state()}
        except Exception as err:  # pylint: disable=broad-except
            decky.logger.exception("set_shuffle failed")
            return {"ok": False, "error": str(err)}
