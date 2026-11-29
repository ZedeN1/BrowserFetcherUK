"""Data folders, catalogue caches, history and the fetch locks.

Data folder layout (the shared NAS folder for EVY staff, else the local folder):
    cache/<source>.json                        datasets of one catalogue's last fetch
    history/YYMMDD_HHMMZ_<source>_changes.csv  what each fetch changed (last KEEP_HISTORY kept)
    work/<source>.json                         pages of an unfinished fetch (resume)
    locks/<source>.lock                        who is fetching that catalogue right now
    update.log                                 log of every fetch
Before v0.09 one snapshot.json held every catalogue (guarded by update.lock): it is
still read, for catalogues without a newer cache file, but no longer written.

The QGIS profile folder holds what this user has applied (applied.json) and
which connections the plugin owns (owned.json).
"""
import getpass
import glob
import json
import os
import re
import socket
import threading
import uuid
from datetime import datetime, timezone

from qgis.core import QgsApplication, QgsSettings

PROFILE_DIR = os.path.normpath(os.path.join(QgsApplication.qgisSettingsDirPath(), "BrowserFetcherUK"))
APPLIED_PATH = os.path.join(PROFILE_DIR, "applied.json")
# Ticks the user changed in the Changes list: row key -> ticked (kept until changed back).
CHOICES_PATH = os.path.join(PROFILE_DIR, "choices.json")

SHARED_DEFAULT = (r"O:\0000_ElectronicLibrary\Computing\Software\GIS\QGIS\plugins\Browser_Fetcher_UK_cache"
                  if os.name == "nt" else
                  "/net/O/0000_ElectronicLibrary/Computing/Software/GIS/QGIS/plugins/Browser_Fetcher_UK_cache")
LOCAL_DEFAULT = PROFILE_DIR

SETTINGS = "BrowserFetcherUK/"
KEEP_HISTORY = 24
# Unfinished update pages older than this are thrown away: the catalogue has moved on.
WORK_MAX_AGE_DAYS = 7
# A lock whose holder has not written a heartbeat for this long is treated as abandoned.
STALE_MINUTES = 15
HEARTBEAT_SECONDS = 60


# ------------------------------------------------------------------ settings
# Fetch updates refetches a catalogue (not an optional one) once its last fetch is older than
# this (0: never, only with the catalogue's own Fetch button).
FAST_HOURS_DEFAULT = 24
# After a failed fetch, Fetch updates leaves that catalogue alone for this long.
RETRY_HOURS = 6


def settings():
    """Saved choices; each is kept until the user changes it."""
    s = QgsSettings()
    return {
        "evy": s.value(SETTINGS + "evy_mode", True, type=bool),
        # Before v0.09 EVY staff always meant using the shared folder: that stays the default.
        "use_shared": s.value(SETTINGS + "use_shared", s.value(SETTINGS + "evy_mode", True, type=bool),
                              type=bool),
        "shared": s.value(SETTINGS + "shared_folder", "") or SHARED_DEFAULT,
        "local": s.value(SETTINGS + "local_folder", "") or LOCAL_DEFAULT,
        # New keys in v0.09 (0 meant "always fetch" for the old reuse_hours, now "never").
        "fast_hours": s.value(SETTINGS + "refetch_fast_hours", FAST_HOURS_DEFAULT, type=int),
        "auto_fetch": s.value(SETTINGS + "auto_fetch", True, type=bool),
    }


def set_setting(key, value):
    QgsSettings().setValue(SETTINGS + key, value)


def save_settings(evy, shared, local, use_shared=None):
    """use_shared None: as evy (the default)."""
    s = QgsSettings()
    s.setValue(SETTINGS + "evy_mode", bool(evy))
    s.setValue(SETTINGS + "use_shared", bool(evy if use_shared is None else use_shared))
    s.setValue(SETTINGS + "shared_folder", "" if os.path.normpath(shared) == SHARED_DEFAULT else shared)
    s.setValue(SETTINGS + "local_folder", "" if os.path.normpath(local) == LOCAL_DEFAULT else local)


# ---------------------------------------------------------------- utilities
def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def who():
    return f"{getpass.getuser()}@{socket.gethostname()}"


def parse_time(iso):
    return datetime.fromisoformat(iso)


def age_minutes(iso):
    return (datetime.now(timezone.utc) - parse_time(iso)).total_seconds() / 60


def describe(iso):
    """'2026-09-29 10:15 (today)' in local time."""
    when = parse_time(iso).astimezone()
    days = (datetime.now().astimezone().date() - when.date()).days
    age = "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"
    return f"{when:%Y-%m-%d %H:%M} ({age})"


def hhmm(iso):
    when = parse_time(iso).astimezone()
    if when.date() == datetime.now().astimezone().date():
        return f"{when:%H:%M}"
    return f"{when:%Y-%m-%d %H:%M}"


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path, data, indent=None):
    """Write atomically, so readers on other machines never see half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- snapshots
def snapshot_path(folder):
    return os.path.join(folder, "snapshot.json")


def read_snapshot(folder):
    return read_json(snapshot_path(folder))


def history_dir(folder):
    return os.path.join(folder, "history")


def change_files(folder):
    """History change CSVs, newest first."""
    return sorted(glob.glob(os.path.join(history_dir(folder), "*_changes.csv")), reverse=True)


def history_stamp(iso):
    """'260929_1232Z': UTC, so names from machines in different time zones sort and read alike."""
    return f"{parse_time(iso).astimezone(timezone.utc):%y%m%d_%H%M}Z"


def history_label(path):
    """Local 'YYYY-MM-DD HH:MM' of a history file (older names without Z are the writer's local time)."""
    m = re.match(r"(\d{6})_(\d{4})(Z?)_", os.path.basename(path))
    if not m:
        return os.path.basename(path)
    when = datetime.strptime(m.group(1) + m.group(2), "%y%m%d%H%M")
    if m.group(3):
        when = when.replace(tzinfo=timezone.utc).astimezone()
    return f"{when:%Y-%m-%d %H:%M}"


def history_source(path):
    """Catalogue key of a history CSV, or None for one from before v0.09 (every catalogue)."""
    m = re.match(r"\d{6}_\d{4}Z?_(.+)_changes\.csv$", os.path.basename(path))
    return m.group(1) if m else None


# ------------------------------------------------------------------- caches
# cache/<key>.json: {"key", "label", "fetched", "fetched_by", "plugin_version", "records",
# "complete", "datasets": [{"name", "services"}], "tried", "error"}. "fetched" is None until a
# fetch has completed; "tried" / "error" record the last failed attempt.
def cache_dir(folder):
    return os.path.join(folder, "cache")


def cache_path(folder, key):
    return os.path.join(cache_dir(folder), f"{key}.json")


def legacy_caches(folder):
    """The catalogues of a pre-v0.09 snapshot.json, as caches (read only)."""
    snap = read_snapshot(folder)
    if not snap:
        return {}
    out = {}
    for key, info in (snap.get("sources") or {}).items():
        sets = [{"name": d["name"], "services": d["services"]}
                for d in snap.get("datasets", []) if d.get("source") == key]
        if not info.get("fetched"):
            continue
        out[key] = {"key": key, "label": info.get("label", key), "fetched": info["fetched"],
                    "fetched_by": snap.get("created_by"), "records": info.get("records"),
                    "complete": info.get("complete", True), "datasets": sets,
                    "error": info.get("error"), "legacy": True}
    return out


def read_caches(folder):
    """{key: cache} of a data folder: its cache files, or the catalogues of a pre-v0.09
    snapshot.json where those are newer (fetched by a colleague on an older version)."""
    out = legacy_caches(folder)
    for path in glob.glob(os.path.join(cache_dir(folder), "*.json")):
        cache = read_json(path)
        if not isinstance(cache, dict) or not cache.get("key"):
            continue
        old = out.get(cache["key"])
        if old is None or (cache.get("fetched") or "") >= (old.get("fetched") or ""):
            out[cache["key"]] = cache
        elif cache.get("tried"):
            out[cache["key"]] = dict(old, tried=cache["tried"], error=cache.get("error"))
    return out


def write_cache(folder, cache, change_rows=None):
    """Save a catalogue's cache; with change_rows (after a completed fetch) also a history CSV."""
    write_json(cache_path(folder, cache["key"]), cache)
    if change_rows is not None and cache.get("fetched"):
        from . import changes
        hist = history_dir(folder)
        os.makedirs(hist, exist_ok=True)
        name = f"{history_stamp(cache['fetched'])}_{cache['key']}_changes.csv"
        changes.write_csv(os.path.join(hist, name), change_rows, cache["fetched"])
        prune_history(folder)


def prune_history(folder):
    hist = history_dir(folder)
    for pattern in ("*_snapshot.json", "*_changes.csv"):
        for path in sorted(glob.glob(os.path.join(hist, pattern)), reverse=True)[KEEP_HISTORY:]:
            try:
                os.remove(path)
            except OSError:
                pass


def read_applied():
    return read_json(APPLIED_PATH)


def write_applied(snapshot, origin, evy, conns):
    write_json(APPLIED_PATH, {"created": snapshot.get("created") if snapshot else None,
                              "origin": origin, "evy": evy, "applied": now(),
                              "connections": conns})


def append_log(folder, text):
    try:
        with open(os.path.join(folder, "update.log"), "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {who()} {text}\n")
    except OSError:
        pass


# ------------------------------------------------------------ work (resume)
def work_dir(folder):
    return os.path.join(folder, "work")


def work_path(folder, key):
    return os.path.join(work_dir(folder), f"{key}.json")


def read_work(folder, key):
    """Pages of an unfinished update for one source, or None if absent or too old."""
    work = read_json(work_path(folder, key))
    if not work or not work.get("started"):
        return None
    if age_minutes(work["started"]) > WORK_MAX_AGE_DAYS * 24 * 60:
        return None
    return work


def work_keys(folder):
    """Sources with an unfinished update."""
    return sorted(os.path.splitext(os.path.basename(p))[0]
                  for p in glob.glob(os.path.join(work_dir(folder), "*.json")))


def work_progress(work):
    """(records fetched, total or None) of a work file."""
    done = max((int(o) + p["count"] for o, p in work.get("pages", {}).items()), default=0)
    return done, work.get("total")


def clear_work(folder, keys):
    for key in keys:
        try:
            os.remove(work_path(folder, key))
        except OSError:
            pass
    try:
        os.rmdir(work_dir(folder))
    except OSError:
        pass


# --------------------------------------------------------------------- lock
class LockBusy(Exception):
    def __init__(self, info):
        super().__init__(f"update in progress by {info.get('user', '?')}")
        self.info = info


def lock_path(folder, key=None):
    """locks/<key>.lock for one catalogue; key None: the whole-folder update.lock of versions
    before v0.09 (still respected, never taken)."""
    if key is None:
        return os.path.join(folder, "update.lock")
    return os.path.join(folder, "locks", f"{key}.lock")


def read_locks(folder):
    """{key: lock info} of the catalogues being fetched into folder (stale ones included)."""
    out = {}
    for path in glob.glob(os.path.join(folder, "locks", "*.lock")):
        key = os.path.splitext(os.path.basename(path))[0]
        info = read_lock(folder, key)
        if info:
            out[key] = info
    return out


def read_lock(folder, key=None):
    """The lock's content plus "stale": True when its holder stopped writing heartbeats."""
    path = lock_path(folder, key)
    if not os.path.exists(path):
        return None
    info = read_json(path)
    if not info or "heartbeat" not in info:
        # Being written right now, or garbage: judge by the file time instead.
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat()
        except OSError:
            return None
        info = {"user": "?", "started": mtime, "heartbeat": mtime}
    info["stale"] = age_minutes(info["heartbeat"]) > STALE_MINUTES
    return info


class Lock:
    """locks/<key>.lock of one catalogue in a data folder. Only one holder at a time, on any
    machine, so two people never fetch the same catalogue into one folder at once.

    Created with O_CREAT | O_EXCL (atomic on local disks, SMB and NFS). The
    holder rewrites the heartbeat every HEARTBEAT_SECONDS from a thread; a
    lock without a heartbeat for STALE_MINUTES can be taken over, by renaming
    it away first so only one of several takers wins.
    """

    def __init__(self, folder, key=None):
        self.folder = folder
        self.key = key
        self.path = lock_path(folder, key)
        self.token = uuid.uuid4().hex
        self.info = None
        self._stop = threading.Event()
        self._thread = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        current = read_lock(self.folder, self.key)
        if current is not None:
            if not current["stale"]:
                raise LockBusy(current)
            aside = f"{self.path}.stale-{uuid.uuid4().hex[:8]}"
            try:
                os.rename(self.path, aside)
            except OSError:
                pass  # someone else took it over first; the create below tells
            else:
                moved = read_json(aside) or {}
                if moved.get("heartbeat", current["heartbeat"]) != current["heartbeat"]:
                    # Another taker replaced the stale lock between our read and rename:
                    # that lock is live, put it back.
                    try:
                        os.rename(aside, self.path)
                    except OSError:
                        pass
                    raise LockBusy(dict(moved, stale=False))
                try:
                    os.remove(aside)
                except OSError:
                    pass
        self.info = {"user": getpass.getuser(), "host": socket.gethostname(), "started": now(),
                     "heartbeat": now(), "token": self.token}
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise LockBusy(read_lock(self.folder, self.key) or {"user": "?"})
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.info, f)
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()
        return self

    def still_mine(self):
        info = read_json(self.path)
        return bool(info) and info.get("token") == self.token

    def holder(self):
        return read_lock(self.folder, self.key)

    def _beat(self):
        while not self._stop.wait(HEARTBEAT_SECONDS):
            if not self.still_mine():
                return
            self.info["heartbeat"] = now()
            try:
                write_json(self.path, self.info)
            except OSError:
                pass

    def release(self):
        self._stop.set()
        if self.still_mine():
            try:
                os.remove(self.path)
            except OSError:
                pass
