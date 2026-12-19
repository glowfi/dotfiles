#!/usr/bin/env python3
"""
Resume paused / failed browser downloads with aria2c, in parallel, keeping the
bytes the browser already downloaded.

Browsers
  Firefox family : firefox, librewolf, waterfox, floorp, zen
  Chromium family: chrome, chromium, brave, edge, vivaldi, opera
  (normal, Flatpak and Snap installs on Linux; macOS and Windows paths too)

How it works
  1. Reads each browser's list of unfinished downloads
       Firefox family : downloads.json in the profile
       Chromium family: the in-progress download store (the LevelDB folder
                        "shared_proto_db" in the profile). Paused and resumable
                        downloads are kept only there; the SQLite "History"
                        database gets a download once it is finished, cancelled
                        or failed for good, so it is read as a second source.
  2. Moves the partial file ("file.zip.part", "file.zip.crdownload" or
     "Unconfirmed 123456.crdownload") to the final name and starts aria2c with --continue, so only the missing bytes
     are downloaded. --always-resume=true means a server that refuses to
     resume gives an error instead of the file restarting from zero.
  3. Exports the browser's cookies so downloads that need a login still work.
     Chromium cookies are encrypted; they are read with yt-dlp if installed
     (pip install yt-dlp). Without it, downloads run without cookies.
  4. Retries forever: aria2c retries network errors itself, and anything that
     still fails is restarted after a pause. Ctrl+C stops; rerun to continue.

Usage
  python3 resume_browser_downloads.py                    # lists every profile, you pick which to resume
  python3 resume_browser_downloads.py --dry-run          # same, but only shows what it would do
  python3 resume_browser_downloads.py --all              # no menu, take every profile
  python3 resume_browser_downloads.py -b brave -b librewolf
  python3 resume_browser_downloads.py -j 7 -x 2          # 7 files at once, 2 connections each
  python3 resume_browser_downloads.py --profile "~/.config/BraveSoftware/Brave-Browser/Default"
  python3 resume_browser_downloads.py --only .iso        # only names containing ".iso"
  python3 resume_browser_downloads.py -- --max-overall-download-limit=2M   # extra aria2c options

Before running: pause the downloads in the browser (don't cancel: cancelling
deletes the partial file). A download the browser is still actively writing is
skipped. Leave them paused there; don't resume them in the browser while
aria2c works on them.
"""
import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

DEFAULT_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0"
CHROME_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
MAC = HOME / "Library/Application Support"
APPDATA = Path(os.environ.get("APPDATA", HOME / "AppData/Roaming"))
LOCAL = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData/Local"))
FLAT = HOME / ".var/app"
WORK_DIR = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "browser-aria2"

FF, CR = "firefox", "chromium"
BROWSERS = {
    # name: (family, folders that contain the profiles)
    "firefox": (FF, [HOME / ".mozilla/firefox", HOME / "snap/firefox/common/.mozilla/firefox",
                     FLAT / "org.mozilla.firefox/.mozilla/firefox",
                     MAC / "Firefox/Profiles", APPDATA / "Mozilla/Firefox/Profiles"]),
    "librewolf": (FF, [HOME / ".librewolf", FLAT / "io.gitlab.librewolf-community/.librewolf",
                       MAC / "librewolf/Profiles", APPDATA / "librewolf/Profiles"]),
    "waterfox": (FF, [HOME / ".waterfox", FLAT / "net.waterfox.waterfox/.waterfox",
                      MAC / "Waterfox/Profiles", APPDATA / "Waterfox/Profiles"]),
    "floorp": (FF, [HOME / ".floorp", FLAT / "one.ablaze.floorp/.floorp",
                    MAC / "Floorp/Profiles", APPDATA / "Floorp/Profiles"]),
    "zen": (FF, [HOME / ".zen", FLAT / "app.zen_browser.zen/.zen",
                 MAC / "zen/Profiles", APPDATA / "zen/Profiles"]),
    "chrome": (CR, [CONFIG / "google-chrome", CONFIG / "google-chrome-beta",
                    CONFIG / "google-chrome-unstable", FLAT / "com.google.Chrome/config/google-chrome",
                    MAC / "Google/Chrome", LOCAL / "Google/Chrome/User Data"]),
    "chromium": (CR, [CONFIG / "chromium", HOME / "snap/chromium/common/chromium",
                      FLAT / "org.chromium.Chromium/config/chromium",
                      MAC / "Chromium", LOCAL / "Chromium/User Data"]),
    "brave": (CR, [CONFIG / "BraveSoftware/Brave-Browser",
                   CONFIG / "BraveSoftware/Brave-Browser-Beta", CONFIG / "BraveSoftware/Brave-Browser-Nightly",
                   HOME / "snap/brave/current/.config/BraveSoftware/Brave-Browser",
                   FLAT / "com.brave.Browser/config/BraveSoftware/Brave-Browser",
                   MAC / "BraveSoftware/Brave-Browser", LOCAL / "BraveSoftware/Brave-Browser/User Data"]),
    "edge": (CR, [CONFIG / "microsoft-edge", FLAT / "com.microsoft.Edge/config/microsoft-edge",
                  MAC / "Microsoft Edge", LOCAL / "Microsoft/Edge/User Data"]),
    "vivaldi": (CR, [CONFIG / "vivaldi", FLAT / "com.vivaldi.Vivaldi/config/vivaldi",
                     MAC / "Vivaldi", LOCAL / "Vivaldi/User Data"]),
    "opera": (CR, [CONFIG / "opera", FLAT / "com.opera.Opera/config/opera",
                   MAC / "com.operasoftware.Opera", APPDATA / "Opera Software/Opera Stable"]),
}


# ----------------------------------------------------------------- helpers
def human(n):
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def copy_db(path, tmp):
    """Copy a SQLite db (plus WAL/journal) so it can be read while the browser is open."""
    dst = Path(tmp) / f"{os.getpid()}-{abs(hash(str(path)))}-{path.name}"
    try:
        for suffix in ("", "-wal", "-journal"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, Path(str(dst) + suffix))
    except PermissionError:
        raise RuntimeError(f"can't read {path} (browser has it locked; close the browser and retry)")
    return sqlite3.connect(str(dst))


def load_json_maybe_lz4(path):
    data = path.read_bytes()
    if data.startswith(b"mozLz40\0"):
        try:
            import lz4.block
        except ImportError:
            sys.exit(f"{path} is lz4-compressed; install support with: pip install lz4")
        data = lz4.block.decompress(data[8:])
    return json.loads(data)


def norm(p):
    return os.path.normcase(os.path.abspath(str(p)))


# ------------------------------------------------------------ find profiles
def profiles_of(name):
    family, roots = BROWSERS[name]
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        if family == FF:
            marks = list(root.glob("*/places.sqlite")) + list(root.glob("*/*/places.sqlite"))
        else:  # Chromium: <user data>/<Default|Profile N>/History, Opera keeps History at the top
            marks = [root / "History"] + list(root.glob("*/History"))
        for m in marks:
            if m.is_file() and norm(m.parent) not in {norm(p) for p in found}:
                found.append(m.parent)
    return found


def display_name(family, profile):
    """The name the browser shows for a profile ("Work", "Person 1", ...), if it can be found."""
    try:
        if family == CR:
            ls = profile.parent / "Local State"
            if ls.exists():
                cache = json.loads(ls.read_text(encoding="utf-8")).get("profile", {}).get("info_cache", {})
                return cache.get(profile.name, {}).get("name")
        else:
            import configparser
            for ini in (profile.parent / "profiles.ini", profile.parent.parent / "profiles.ini"):
                if not ini.exists():
                    continue
                cp = configparser.ConfigParser(interpolation=None)
                cp.read(ini, encoding="utf-8")
                for s in cp.sections():
                    rel = cp[s].get("Path")
                    if not rel:
                        continue
                    full = ini.parent / rel if cp[s].get("IsRelative", "1") == "1" else Path(rel)
                    if norm(full) == norm(profile):
                        return cp[s].get("Name")
    except Exception:
        pass
    return None


def parse_selection(text, count):
    picked = set()
    for part in text.replace(" ", ",").split(","):
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            picked.update(range(int(lo), int(hi) + 1))
        else:
            picked.add(int(part))
    if not picked or any(i < 1 or i > count for i in picked):
        raise ValueError
    return sorted(i - 1 for i in picked)


def choose_profiles(found):
    """Show every profile with its download count and let the user pick."""
    print("Profiles found:\n")
    w = max(len(f[0]) for f in found)
    for i, (label, p, name, got, notes, err) in enumerate(found, 1):
        if err:
            status = "can't read (close the browser and retry)"
        elif got:
            status = f"{len(got)} unfinished download(s)"
        else:
            status = "no unfinished downloads"
        shown = f'{label}  "{name}"' if name else label
        print(f"  {i:>2})  {shown:<{w + 20}}  {status}")
        print(f"        {p}")
    with_dl = [i for i, f in enumerate(found) if f[3]]
    if not with_dl:
        sys.exit("\nNone of these profiles has unfinished downloads. "
                 "(Private/incognito downloads aren't saved by browsers.)")
    default = ",".join(str(i + 1) for i in with_dl)
    while True:
        try:
            ans = input(f"\nWhich profiles? e.g. 1,3 or 2-4, a = all, q = quit "
                        f"[Enter = {default}]: ").strip().lower()
        except EOFError:
            sys.exit()
        if ans in ("q", "quit"):
            sys.exit()
        if ans == "":
            return [found[i] for i in with_dl]
        if ans in ("a", "all"):
            return found
        try:
            return [found[i] for i in parse_selection(ans, len(found))]
        except ValueError:
            print(f"Type numbers between 1 and {len(found)}, like 1,3 or 2-4.")


def family_of_profile(path):
    if (path / "places.sqlite").exists() or (path / "downloads.json").exists():
        return FF
    if (path / "History").exists():
        return CR
    return None


# ------------------------------------------------ is the browser open?
def _lock_alive(link):
    """A browser lock symlink ends in the owner's process id; is that process still there?"""
    try:
        target = os.readlink(link)
    except OSError:
        return False
    pid = target.replace("+", "-").rpartition("-")[2]
    if not pid.isdigit() or "/.var/app/" in str(link) or "/snap/" in str(link):
        return True  # can't check (sandboxed browsers number their processes differently)
    if "-" in target and not target.startswith(socket.gethostname() + "-") and ":" not in target:
        return True  # profile is in use from another machine
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False  # left over from a crash
    except OSError:
        pass
    return True


def browser_running(family, profile):
    if family == CR:
        for root in (profile.parent, profile):
            if os.path.islink(root / "SingletonLock") and _lock_alive(root / "SingletonLock"):
                return True
            if os.name == "nt" and (root / "lockfile").exists():
                return True
        return False
    if os.path.islink(profile / "lock"):
        return _lock_alive(profile / "lock")
    if os.name == "nt" and (profile / "parent.lock").exists():
        try:
            os.rename(profile / "parent.lock", profile / "parent.lock")  # fails while Firefox holds it
        except OSError:
            return True
    return False


# ------------------------------------------------------ tiny LevelDB reader
# Chromium keeps paused / resumable downloads in a LevelDB folder, not in SQLite.
# This reads it without extra packages and without touching the browser's files.
def _varint(buf, pos):
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _snappy(data):
    _, pos = _varint(data, 0)
    out, end = bytearray(), len(data)
    while pos < end:
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:  # literal bytes
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(data[pos:pos + nb], "little")
                pos += nb
            ln += 1
            out += data[pos:pos + ln]
            pos += ln
            continue
        if kind == 1:  # copy from earlier output
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | data[pos]
            pos += 1
        else:
            nb = 2 if kind == 2 else 4
            ln = (tag >> 2) + 1
            off = int.from_bytes(data[pos:pos + nb], "little")
            pos += nb
        if off == 0 or off > len(out):
            raise ValueError("bad snappy data")
        chunk = bytes(out[len(out) - off:])
        out += (chunk * (ln // off + 1))[:ln]
    return bytes(out)


def _ldb_block(data, offset, size):
    raw, ctype = data[offset:offset + size], data[offset + size]
    if ctype == 0:
        return raw
    if ctype == 1:
        return _snappy(raw)
    raise ValueError("unsupported LevelDB compression")


def _ldb_entries(block):
    limit = len(block) - 4 - 4 * int.from_bytes(block[-4:], "little")
    pos, key = 0, b""
    while pos < limit:
        shared, pos = _varint(block, pos)
        non_shared, pos = _varint(block, pos)
        vlen, pos = _varint(block, pos)
        key = key[:shared] + block[pos:pos + non_shared]
        pos += non_shared
        yield key, block[pos:pos + vlen]
        pos += vlen


def _ldb_table(data, prefix):
    """Records from a .ldb/.sst file; only blocks that can hold `prefix` are unpacked."""
    if len(data) < 48 or data[-8:] != b"\x57\xfb\x80\x8b\x24\x75\x47\xdb":
        return
    footer = data[-48:]
    _, p = _varint(footer, 0)
    _, p = _varint(footer, p)
    ioff, p = _varint(footer, p)
    isize, p = _varint(footer, p)
    upper, prev_hi = prefix + b"\xff", b""
    for ikey, handle in _ldb_entries(_ldb_block(data, ioff, isize)):
        hi = ikey[:-8]
        if prev_hi >= upper:
            break
        if hi >= prefix:
            off, q = _varint(handle, 0)
            size, q = _varint(handle, q)
            for k, v in _ldb_entries(_ldb_block(data, off, size)):
                trailer = int.from_bytes(k[-8:], "little")
                yield k[:-8], trailer >> 8, trailer & 0xFF, v
        prev_hi = hi


def _ldb_log(data):
    """Records from a .log file (the newest writes, not yet packed into a table)."""
    pos, parts, n = 0, [], len(data)
    while pos + 7 <= n:
        left = 32768 - pos % 32768
        if left < 7:
            pos += left
            continue
        length, rtype = int.from_bytes(data[pos + 4:pos + 6], "little"), data[pos + 6]
        if rtype == 0 and length == 0:
            pos += left
            continue
        chunk = data[pos + 7:pos + 7 + length]
        pos += 7 + length
        if rtype in (1, 2):
            parts = [chunk]
        else:
            parts.append(chunk)
        if rtype not in (1, 4):
            continue
        batch = b"".join(parts)
        if len(batch) < 12:
            continue
        seq, count, p = int.from_bytes(batch[:8], "little"), int.from_bytes(batch[8:12], "little"), 12
        try:
            for i in range(count):
                typ = batch[p]
                p += 1
                kl, p = _varint(batch, p)
                key = batch[p:p + kl]
                p += kl
                val = b""
                if typ == 1:
                    vl, p = _varint(batch, p)
                    val = batch[p:p + vl]
                    p += vl
                yield key, seq + i, typ, val
        except IndexError:
            pass


def leveldb_prefix(folder, prefix):
    """{key: value} for the live keys that start with `prefix` in a LevelDB folder."""
    latest = {}
    for f in sorted(Path(folder).iterdir()):
        if f.suffix not in (".ldb", ".sst", ".log"):
            continue
        try:
            data = f.read_bytes()
            recs = _ldb_log(data) if f.suffix == ".log" else _ldb_table(data, prefix)
            for key, seq, typ, val in recs:
                if key.startswith(prefix) and (key not in latest or seq >= latest[key][0]):
                    latest[key] = (seq, typ, val)
        except (OSError, ValueError, IndexError):
            continue
    return {k: v for k, (_, typ, v) in latest.items() if typ == 1}


def _proto(buf):
    """Decode one protobuf message into {field number: [values]}."""
    out, pos = {}, 0
    while pos < len(buf):
        tag, pos = _varint(buf, pos)
        field, wt = tag >> 3, tag & 7
        if wt == 0:
            val, pos = _varint(buf, pos)
        elif wt == 2:
            ln, pos = _varint(buf, pos)
            val = buf[pos:pos + ln]
            pos += ln
        elif wt == 1:
            val = buf[pos:pos + 8]
            pos += 8
        elif wt == 5:
            val = buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError("bad protobuf")
        out.setdefault(field, []).append(val)
    return out


def _pickled_path(b):
    if len(b) < 8:
        return ""
    n = int.from_bytes(b[4:8], "little")
    if os.name == "nt":
        return b[8:8 + 2 * n].decode("utf-16-le", "replace")
    return os.fsdecode(b[8:8 + n])


def _int64(v):
    return v - (1 << 64) if v >= 1 << 63 else v


def chromium_in_progress(profile):
    """Downloads in Chromium's in-progress store: paused, running, or interrupted but resumable."""
    folder = profile / "shared_proto_db"
    if not folder.is_dir():
        return []
    out = []
    for val in leveldb_prefix(folder, b"21_download,").values():
        try:  # DownloadDBEntry.download_info(1) -> DownloadInfo.in_progress_info(4)
            info = _proto(_proto(_proto(val)[1][0])[4][0])
            one = lambda field, default=0: info[field][0] if field in info else default
            slices = []
            for raw in info.get(18, []):
                s = _proto(raw)
                slices.append((_int64(s.get(1, [0])[0]), _int64(s.get(2, [0])[0])))
            out.append({
                "urls": [u.decode("utf-8", "replace") for u in info.get(1, [])],
                "referrer": one(2, b"").decode("utf-8", "replace"),
                "total": _int64(one(10)),
                "cur": _pickled_path(one(13, b"")),
                "tgt": _pickled_path(one(14, b"")),
                "slices": slices,
                "state": one(21),     # 0 in progress, 1 complete, 2 cancelled, 3 interrupted
                "paused": bool(one(24)),
            })
        except (KeyError, IndexError, ValueError, AttributeError):
            continue
    return out


def _gap_free(slices):
    """Bytes that are filled in from the start, when the browser downloaded in several pieces."""
    valid = 0
    for off, got in sorted(slices):
        if off > valid:
            break
        valid = max(valid, off + got)
    return valid


# --------------------------------------------------------- read downloads
def from_firefox(profile, label):
    f = profile / "downloads.json"
    if not f.exists():
        return []
    running = browser_running(FF, profile)
    items = []
    for d in load_json_maybe_lz4(f).get("list", []):
        if d.get("succeeded"):
            continue
        src, tgt = d.get("source"), d.get("target")
        url = src if isinstance(src, str) else (src or {}).get("url")
        path = tgt if isinstance(tgt, str) else (tgt or {}).get("path")
        part = None if isinstance(tgt, str) else (tgt or {}).get("partFilePath")
        if not url or not path:
            continue
        stopped = d.get("canceled") or d.get("error") or d.get("errorObj")
        items.append({"url": url, "path": Path(path), "part": Path(part) if part else Path(path + ".part"),
                      "total": d.get("totalBytes"), "referer": None, "valid": None,
                      "active": running and not stopped,
                      "label": label, "profile": profile, "family": FF})
    return items


def from_chromium(profile, label, tmp, original_url=False, notes=None):
    notes = [] if notes is None else notes
    items, seen = [], set()

    # 1) the in-progress store: this is where paused and resumable downloads live
    running = browser_running(CR, profile)
    for e in chromium_in_progress(profile):
        cur, tgt, state = e["cur"], e["tgt"], e["state"]
        if state == 1 or not e["urls"] or not cur:
            continue
        url = e["urls"][0] if original_url else e["urls"][-1]
        if tgt:
            final = Path(tgt)
        else:  # the browser hadn't settled on a name yet: take it from the link
            name = unquote(Path(urlparse(url).path).name)
            if not name:
                notes.append(f"SKIP  [{label}] {Path(cur).name}: the browser has no file name for it yet")
                continue
            final = Path(cur).parent / name
        cur_ok = Path(cur).is_file() and Path(cur).stat().st_size > 0
        if state == 2 and not (cur_ok and norm(cur) != norm(final)):
            continue  # cancelled and the partial file is gone
        if not cur_ok:
            if not final.exists():
                continue  # old entry, nothing left on disk
            if (e["total"] > 0 and final.stat().st_size >= e["total"]
                    and not Path(str(final) + ".aria2").exists()):
                continue  # already finished (by an earlier run of this script)
        seen.add(norm(final))
        items.append({"url": url, "path": final, "part": Path(cur),
                      "total": e["total"] if e["total"] > 0 else None,
                      "referer": e["referrer"] or None,
                      "valid": _gap_free(e["slices"]) if e["slices"] else None,
                      "active": running and state == 0 and not e["paused"],
                      "label": label, "profile": profile, "family": CR})

    # 2) the History database: downloads that failed for good, or were cancelled with the partial file left
    if not (profile / "History").exists():
        return items
    conn = copy_db(profile / "History", tmp)
    try:
        rows = conn.execute(
            "SELECT d.id, d.current_path, d.target_path, d.total_bytes, d.referrer, d.state, "
            " (SELECT url FROM downloads_url_chains c WHERE c.id = d.id ORDER BY chain_index DESC LIMIT 1), "
            " (SELECT url FROM downloads_url_chains c WHERE c.id = d.id ORDER BY chain_index ASC LIMIT 1) "
            "FROM downloads d WHERE d.state IN (0, 2, 4)"  # 0 = in progress, 2 = cancelled, 4 = interrupted
        ).fetchall()
        slices = {}
        try:  # only present when the file was downloaded in several pieces at once
            for did, off, got in conn.execute("SELECT download_id, offset, received_bytes FROM downloads_slices"):
                slices.setdefault(did, []).append((off, got))
        except sqlite3.Error:
            pass
    finally:
        conn.close()

    for did, cur, tgt, total, ref, state, last_url, first_url in rows:
        url = (first_url if original_url else last_url) or first_url
        if not url or not cur or not tgt or norm(tgt) in seen:
            continue
        cur_ok = Path(cur).is_file() and Path(cur).stat().st_size > 0
        if state == 2 and not (cur_ok and norm(cur) != norm(tgt)):
            continue
        if not cur_ok and not Path(tgt).exists():
            continue
        seen.add(norm(tgt))
        items.append({"url": url, "path": Path(tgt), "part": Path(cur),
                      "total": total if total and total > 0 else None, "referer": ref or None,
                      "valid": _gap_free(slices[did]) if did in slices else None, "active": False,
                      "label": label, "profile": profile, "family": CR})
    return items


def from_old_session(session_file):
    """Unfinished downloads from the last run whose files are still on disk."""
    if not session_file.exists():
        return []
    items, cur = [], None
    for line in session_file.read_text(encoding="utf-8").splitlines():
        if line and not line[0].isspace():
            cur = {"url": line.split("\t")[0], "opts": {}}
            items.append(cur)
        elif cur and "=" in line:
            k, v = line.strip().split("=", 1)
            cur["opts"][k] = v
    out = []
    for it in items:
        o = it["opts"]
        if "dir" in o and "out" in o:
            p = Path(o["dir"]) / o["out"]
            if p.exists() and Path(str(p) + ".aria2").exists():
                out.append({"url": it["url"], "path": p, "part": Path(str(p) + ".part"), "total": None,
                            "referer": o.get("referer"), "valid": None, "label": "last run",
                            "profile": None, "family": None})
    return out


# ---------------------------------------------------------------- cookies
def cookies_firefox(profile, tmp):
    src = profile / "cookies.sqlite"
    if not src.exists():
        return []
    conn = copy_db(src, tmp)
    rows = conn.execute("SELECT host, path, isSecure, expiry, name, value FROM moz_cookies").fetchall()
    conn.close()
    lines = []
    for host, path, secure, expiry, name, value in rows:
        expiry = int(expiry or 0)
        if expiry > 10**11:  # newer Firefox stores milliseconds
            expiry //= 1000
        lines.append("\t".join([host, "TRUE" if host.startswith(".") else "FALSE", path or "/",
                                "TRUE" if secure else "FALSE", str(expiry), name, value]))
    return lines


def cookies_chromium(browser, profile, tmp):
    """Chromium cookies are encrypted; let yt-dlp decrypt them (keyring/Keychain/DPAPI)."""
    if shutil.which("yt-dlp"):
        cmd = ["yt-dlp"]
    else:
        try:
            import yt_dlp  # noqa: F401
            cmd = [sys.executable, "-m", "yt_dlp"]
        except ImportError:
            return None
    out = Path(tmp) / f"cookies-{browser}-{abs(hash(str(profile)))}.txt"
    # yt-dlp complains that no URL was given, but it still writes the cookie file.
    subprocess.run(cmd + ["--cookies-from-browser", f"{browser}:{profile}", "--cookies", str(out)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not out.exists():
        return []
    return [l for l in out.read_text(encoding="utf-8", errors="replace").splitlines()
            if l.strip() and not l.startswith("#")]


def write_cookie_file(items, path, tmp):
    lines, done = [], set()
    for it in items:
        if not it["profile"] or norm(it["profile"]) in done:
            continue
        done.add(norm(it["profile"]))
        browser = it["label"].split(":")[0]
        try:
            if it["family"] == FF:
                got = cookies_firefox(it["profile"], tmp)
            else:
                got = cookies_chromium(browser, it["profile"], tmp)
                if got is None:
                    print(f"note: no cookies for {browser} (install yt-dlp to read Chromium cookies: "
                          f"pip install yt-dlp). Downloads that need a login may fail.")
                    continue
                if not got:
                    print(f"note: couldn't read {browser} cookies; continuing without them.")
            lines += got
        except (RuntimeError, sqlite3.Error) as e:
            print(f"note: no cookies from {it['label']}: {e}")
    if not lines:
        return False
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n")
    return True


# ------------------------------------------------------- prepare each file
def first_hole(path, size):
    """How many bytes from the start are safe to keep, judging by unwritten gaps in the file.

    Returns `size` when the file has no gap. A gap is only reported to the nearest
    disk block, so when there is one, 1 MiB before it is given up to stay on real data.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            hole = os.lseek(fd, 0, os.SEEK_HOLE)
        finally:
            os.close(fd)
    except (OSError, AttributeError):
        return size
    return size if hole >= size else max(0, hole - 1024 * 1024)


def mark_growing(items, wait=1.5):
    """Flag partial files that are still getting bigger: the browser is writing them right now."""
    sizes = {}
    for it in items:
        try:
            sizes[id(it)] = it["part"].stat().st_size
        except OSError:
            pass
    if not sizes:
        return
    time.sleep(wait)
    for it in items:
        try:
            if id(it) in sizes and it["part"].stat().st_size != sizes[id(it)]:
                it["active"] = True
        except OSError:
            pass


def prepare(item, dry):
    """Return (resume?, message). Never throws away usable downloaded data."""
    final, part, total, tag = item["path"], item["part"], item.get("total"), f"[{item['label']}]"
    final_size = final.stat().st_size if final.exists() else 0
    has_control = Path(str(final) + ".aria2").exists()

    if norm(part) != norm(final) and part.exists() and part.stat().st_size > 0:
        if item.get("active"):
            return False, (f"SKIP  {tag} {final.name}: the browser is still downloading it. "
                           "Pause it there, then run this again")
        if final_size > 0:
            return False, f"SKIP  {tag} {final.name}: both {part.name} and a non-empty {final.name} exist, check by hand"
        size = part.stat().st_size
        valid = min(first_hole(part, size), size if item.get("valid") is None else item["valid"])
        note = ""
        if valid < size:
            note = f" (keeping the {human(valid)} without gaps; the browser downloaded it in pieces)"
            size = valid
            if size == 0:
                return False, f"SKIP  {tag} {final.name}: no gap-free data to resume from"
        if not dry:
            if final.exists():
                final.unlink()  # 0-byte placeholder left by the browser
            part.rename(final)
            if final.stat().st_size > size:
                with open(final, "r+b") as f:
                    f.truncate(size)
        return True, (f"OK    {tag} {final.name}: resuming from {human(size)}"
                      + (f" / {human(total)}" if total else "") + note)

    if final_size > 0 and (has_control or not total or final_size < total):
        return True, f"OK    {tag} {final.name}: resuming from {human(final_size)} (earlier aria2c run)"
    if total and final_size >= total:
        return False, f"DONE  {tag} {final.name}: already complete"
    return False, f"SKIP  {tag} {final.name}: no partial data on disk, it would restart from zero"


def write_input(items, path):
    with open(path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(f"{it['url']}\n  dir={it['path'].parent}\n  out={it['path'].name}\n")
            if it.get("referer"):
                f.write(f"  referer={it['referer']}\n")


def session_count(path):
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line and not line[0].isspace())


# -------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-b", "--browser", action="append", choices=sorted(BROWSERS),
                    help="browser to read (repeatable; default: every one found)")
    ap.add_argument("--profile", action="append", default=[],
                    help="read this profile folder only (repeatable; see about:support or chrome://version)")
    ap.add_argument("--all", action="store_true",
                    help="don't ask which profiles to use, take every profile found")
    ap.add_argument("--add", nargs="+", action="append", default=[], metavar="ARG",
                    help="resume a partial file the browser doesn't list: --add PARTIAL_FILE URL [FINAL_NAME] "
                         "(repeatable; add --profile to send that browser's cookies)")
    ap.add_argument("--only", help="only downloads whose file name contains this text")
    ap.add_argument("-j", "--parallel", type=int, default=5, help="files downloaded at once (default 5)")
    ap.add_argument("-x", "--connections", type=int, default=4,
                    help="connections per file, 1-16 (default 4; use 1 if a site limits connections)")
    ap.add_argument("--retry-wait", type=int, default=10, help="seconds between aria2c retries (default 10)")
    ap.add_argument("--max-rounds", type=int, default=0, help="batch restarts before giving up, 0 = forever")
    ap.add_argument("--user-agent", help="User-Agent to send (default: matches the browser family)")
    ap.add_argument("--cookies", help="use this cookies.txt (Netscape format) instead of reading the browser's")
    ap.add_argument("--no-cookies", action="store_true", help="don't send any cookies")
    ap.add_argument("--original-url", action="store_true",
                    help="Chromium: use the URL before redirects (helps when the final link has expired)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be resumed, change nothing")
    ap.add_argument("aria2_args", nargs=argparse.REMAINDER, help="after --, extra options for aria2c")
    a = ap.parse_args()
    extra = [x for x in a.aria2_args if x != "--"]

    if not shutil.which("aria2c"):
        sys.exit("aria2c not found. Install it (sudo apt install aria2 / sudo pacman -S aria2 / brew install aria2).")

    # (label, family, profile path)
    sources = []
    if a.profile:
        for p in a.profile:
            p = Path(p).expanduser()
            fam = family_of_profile(p)
            if not fam:
                sys.exit(f"{p} doesn't look like a browser profile (no places.sqlite or History in it).")
            guess = next((n for n in (a.browser or []) if BROWSERS[n][0] == fam), None)
            if not guess:  # guess the browser name from the path, for cookie decryption
                low = str(p).lower()
                guess = next((n for n in BROWSERS if BROWSERS[n][0] == fam and n in low),
                             "chrome" if fam == CR else "firefox")
                if "google-chrome" in low or "google/chrome" in low:
                    guess = "chrome"
            sources.append((f"{guess}:{p.name}", fam, p))
    else:
        for name in a.browser or sorted(BROWSERS):
            for p in profiles_of(name):
                sources.append((f"{name}:{p.name}", BROWSERS[name][0], p))
    if not sources:
        sys.exit("No browser profiles found. Point to one with --profile "
                 "(Firefox: about:support → Profile Folder; Chromium: chrome://version → Profile Path).")

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    input_file, session_file, cookie_file, retry_file = (
        WORK_DIR / n for n in ("input.txt", "session.txt", "cookies.txt", "retry.txt"))

    with tempfile.TemporaryDirectory() as tmp:
        # read every profile first, so the menu can show how many downloads each has
        found = []  # (label, profile path, display name, items, notes, error)
        for label, fam, p in sources:
            notes = []
            try:
                got = from_firefox(p, label) if fam == FF else from_chromium(p, label, tmp, a.original_url, notes)
                err = None
            except (RuntimeError, sqlite3.Error, ValueError) as e:
                got, err = [], str(e)
            found.append((label, p, display_name(fam, p), got, notes, err))
        leftovers = from_old_session(session_file)
        if leftovers:
            found.append(("last run", WORK_DIR, "unfinished from the script's last run", leftovers, [], None))

        if a.add and not a.profile:
            chosen = []  # only the files given with --add
        elif a.profile or a.all or not sys.stdin.isatty():
            chosen = found
        else:
            chosen = choose_profiles(found)

        items = []
        print()
        for label, p, _, got, notes, err in chosen:
            if err:
                print(f"  {label}: can't read ({err})")
            for n in notes:
                print(n)
            items += got

        for spec in a.add:
            if len(spec) not in (2, 3):
                sys.exit("--add needs: PARTIAL_FILE URL [FINAL_NAME]")
            part, url = Path(spec[0]).expanduser(), spec[1]
            if not part.is_file():
                sys.exit(f"--add: {part} not found")
            if len(spec) == 3:
                name = spec[2]
            else:
                name = part.name
                for suffix in (".crdownload", ".part"):
                    if name.endswith(suffix):
                        name = name[: -len(suffix)]
                if name.startswith("Unconfirmed ") or name == part.name:
                    name = unquote(Path(urlparse(url).path).name) or name
            src = sources[0] if a.profile else None
            items.append({"url": url, "path": part.parent / name, "part": part, "total": None,
                          "referer": None, "valid": None, "label": src[0] if src else "added",
                          "profile": src[2] if src else None, "family": src[1] if src else None})
            if not src:
                print("note: no --profile given, so --add downloads go without cookies.")

        seen, unique = set(), []
        for it in items:  # same target file listed twice → keep the first
            key = norm(it["path"])
            if key not in seen:
                seen.add(key)
                unique.append(it)
        if a.only:
            unique = [it for it in unique if a.only.lower() in it["path"].name.lower()]
        if not unique:
            sys.exit("\nNo unfinished downloads found. (Private/incognito downloads aren't saved by browsers.)")

        print()
        mark_growing(unique)
        todo = []
        for it in unique:
            if not it["url"].lower().startswith(("http://", "https://", "ftp://", "sftp://")):
                print(f"SKIP  [{it['label']}] {it['path'].name}: {it['url'].split(':')[0]}: link, "
                      "only the browser can resume this")
                continue
            ok, msg = prepare(it, a.dry_run)
            print(msg)
            if ok:
                todo.append(it)
        if not todo:
            sys.exit("\nNothing to resume.")
        if a.dry_run:
            print(f"\nDry run: {len(todo)} download(s) would be resumed with aria2c.")
            return

        if a.no_cookies:
            have_cookies = False
        elif a.cookies:
            shutil.copyfile(Path(a.cookies).expanduser(), cookie_file)
            have_cookies = True
        else:
            have_cookies = write_cookie_file(todo, cookie_file, tmp)

    write_input(todo, input_file)
    session_file.unlink(missing_ok=True)

    families = {it["family"] for it in todo if it["family"]}
    ua = a.user_agent or (CHROME_UA if families == {CR} else DEFAULT_UA)
    base = [
        "aria2c",
        "--continue=true",                # pick up from the existing bytes
        "--always-resume=true",           # never silently restart from zero
        "--max-resume-failure-tries=0",
        "--auto-file-renaming=false", "--allow-overwrite=false",
        "--file-allocation=none",
        f"--max-concurrent-downloads={max(1, a.parallel)}",
        f"--max-connection-per-server={max(1, min(16, a.connections))}",
        f"--split={max(1, a.connections)}", "--min-split-size=5M",
        "--max-tries=0",                  # retry network errors forever
        f"--retry-wait={a.retry_wait}",
        "--connect-timeout=30", "--timeout=60",
        f"--save-session={session_file}", "--save-session-interval=15",
        f"--user-agent={ua}",
        "--summary-interval=0", "--console-log-level=warn",
    ]
    if have_cookies:
        base.append(f"--load-cookies={cookie_file}")
    base += extra

    print(f"\nStarting aria2c: {len(todo)} download(s), {min(len(todo), a.parallel)} at a time. "
          "Ctrl+C to stop, rerun to continue.\n")
    current_input, rnd, wait = input_file, 0, 15
    try:
        while True:
            rnd += 1
            code = subprocess.call(base + [f"--input-file={current_input}"])
            left = session_count(session_file)
            if code == 0 and left == 0:
                print("\nAll downloads finished.")
                break
            if code == 7 or left == 0:
                print(f"\naria2c stopped (exit code {code}). Rerun the script to continue.")
                break
            if a.max_rounds and rnd >= a.max_rounds:
                print(f"\n{left} download(s) still failing after {rnd} rounds; giving up. Rerun to try again.")
                break
            print(f"\n{left} download(s) failed (aria2c exit code {code}). Retrying in {wait}s "
                  f"(round {rnd + 1}). Ctrl+C to stop.")
            time.sleep(wait)
            wait = min(wait * 2, 300)
            shutil.copyfile(session_file, retry_file)
            current_input = retry_file
    except KeyboardInterrupt:
        print("\nStopped. Run the script again to continue; the downloaded data is kept.")
    finally:
        cookie_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
