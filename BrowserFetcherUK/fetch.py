"""Background tasks: fetch one catalogue into its cache, and read the data folders.

Each catalogue is fetched by its own SourceTask, holding that catalogue's lock
in the data folder (acquired by the caller), so catalogues can be fetched,
stopped and resumed one by one or all at once. Every page goes to
work/<source>.json, so a stopped or crashed fetch resumes where it stopped, on
any machine that can see the folder. A completed fetch replaces
cache/<source>.json; the connection list is the caches merged (merge).
"""
import os
import re
import time
import traceback

from qgis.core import QgsTask, QgsFeedback
from qgis.PyQt.QtCore import pyqtSignal

from . import changes, connections, store
from .sources import BASE_SLEEP, MAX_RETRIES, SLEEP_INCREMENT

# Attempts at a catalogue's first request in a run (MAX_RETRIES once it has answered).
FIRST_PAGE_RETRIES = 3

_TAGS = re.compile(r"<[^>]+>")


class LockLost(Exception):
    pass


# No "Task complete" pop-ups for quick background work.
SILENT = QgsTask.Flag.CanCancel | QgsTask.Flag.Silent


class _Task(QgsTask):
    message = pyqtSignal(str)

    def __init__(self, description, flags=SILENT):
        super().__init__(description, flags)
        self.feedback = QgsFeedback()
        self.error = None

    def cancel(self):
        self.feedback.cancel()
        super().cancel()

    def log(self, text):
        self.message.emit(text)

    def warn(self, text):
        self.log(f"<span style='color:#b36b00'>{text}</span>")

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.isCanceled():
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))


def _tagged(datasets, key):
    return [{"source": key, "name": d["name"], "services": d["services"]} for d in datasets]


def source_changes(old, new, key, label):
    """Change rows between two caches of one catalogue (for its history CSV)."""
    info = {key: {"label": label}}
    return changes.diff(
        connections.dataset_connections(_tagged((old or {}).get("datasets", []), key), info),
        connections.dataset_connections(_tagged((new or {}).get("datasets", []), key), info))


class SourceTask(_Task):
    """Fetch every page of one catalogue, then save it as that catalogue's cache.

    Progress goes out as counted(key, records done, total) for the dialog's
    bar of this catalogue; only milestones and problems go to the log (page by
    page progress is written to update.log only). Afterwards: complete (cache
    saved), error (failed, recorded in the cache as "tried" / "error"),
    lost_lock, or none of these (stopped).
    """

    counted = pyqtSignal(str, int, int)

    def __init__(self, source, folder, lock, on_finished):
        super().__init__(f"Browser Fetcher: {source.LABEL}", SILENT)
        self.source = source
        self.folder = folder
        self.lock = lock
        self.on_finished = on_finished
        self.complete = False
        self.lost_lock = False
        self.answered = False  # the catalogue has answered at least once in this run
        self.cache = None
        self.rows = []

    def log(self, text):
        store.append_log(self.folder, _TAGS.sub("", text))
        super().log(text)

    def log_detail(self, text):
        store.append_log(self.folder, text)

    def run(self):
        try:
            self.fetch()
            if self.isCanceled():
                return False
            self.publish()
            return True
        except LockLost as e:
            self.lost_lock = True
            self.error = str(e)
            return False
        except Exception as e:
            if self.isCanceled():
                return False
            self.error = str(e)
            if self.answered:
                self.warn(f"{self.source.LABEL}: failed ({e}); pages fetched so far are kept and "
                          f"its next fetch carries on from there")
            else:
                self.warn(f"{self.source.LABEL}: not answering at the moment ({e}); try again later. "
                          f"Its datasets from the last fetch are kept")
            self.log_detail(traceback.format_exc())
            self.record_failure()
            return False

    def check_lock(self):
        if not self.lock.still_mine():
            holder = self.lock.holder() or {}
            raise LockLost(f"the fetch was taken over by {holder.get('user', 'someone else')}")

    def save(self, work):
        self.check_lock()
        store.write_json(store.work_path(self.folder, self.source.KEY), work)

    def fetch(self):
        src = self.source
        work = store.read_work(self.folder, src.KEY)
        if work is None:
            work = {"started": store.now(), "total": None, "complete": False, "pages": {}}
        pages = work["pages"]
        offset, total = store.work_progress(work)
        if work.get("complete"):
            self.counted.emit(src.KEY, offset, total or offset)
            return
        self.counted.emit(src.KEY, offset, total or 0)
        if offset:
            self.log(f"{src.LABEL}: resuming at record {offset:,}" + (f" of {total:,}" if total else ""))
        else:
            self.log_detail(f"{src.LABEL}: starting")

        while not self.isCanceled():
            if total is not None and offset >= total:
                break
            raw = self.fetch_page(offset)
            if raw is None:
                return  # stopped
            count, raw = raw
            self.answered = True
            if total is None and count is not None:
                total = work["total"] = count
                self.log_detail(f"{src.LABEL}: {total} records in the catalogue")
            if not raw:
                break
            pages[str(offset)] = {"count": len(raw), "records": src.parse(raw)}
            self.save(work)
            offset += len(raw)
            if total:
                self.setProgress(min(100.0, 100.0 * offset / total))
                self.counted.emit(src.KEY, min(offset, total), total)
                self.log_detail(f"{src.LABEL}: {min(offset, total)} / {total}")
            self.sleep(BASE_SLEEP)

        if not self.isCanceled():
            work["complete"] = True
            self.save(work)
            self.setProgress(100.0)
            self.counted.emit(src.KEY, total or offset, total or offset)

    def fetch_page(self, offset):
        # A catalogue that has not answered once in this run is probably down: give up soon
        # rather than retry for half an hour. Once it answers, ride out occasional failures.
        tries = MAX_RETRIES if self.answered else FIRST_PAGE_RETRIES
        wait = BASE_SLEEP
        for attempt in range(1, tries + 1):
            try:
                return self.source.fetch_page(offset, self.feedback)
            except Exception as e:
                if self.isCanceled():
                    return None
                if attempt == tries:
                    raise RuntimeError(f"record {offset}: {e}; gave up after {tries} attempts")
                self.warn(f"{self.source.LABEL}: record {offset}: {e} "
                          f"(attempt {attempt}/{tries}, retrying in {wait} s)")
                self.sleep(wait)
                if self.isCanceled():
                    return None
                wait += SLEEP_INCREMENT
        return None

    def publish(self):
        """Replace the catalogue's cache with the completed work, with a history CSV of what
        changed in this catalogue."""
        src = self.source
        work = store.read_work(self.folder, src.KEY) or {"pages": {}, "total": None}
        recs = assemble(work)
        old = store.read_caches(self.folder).get(src.KEY) or {}
        from . import __version__
        self.cache = {"key": src.KEY, "label": src.LABEL, "fetched": store.now(),
                      "fetched_by": store.who(), "plugin_version": __version__,
                      "records": work.get("total"), "complete": True, "tried": None, "error": None,
                      "datasets": [{"name": r["name"], "services": r["services"]} for r in recs]}
        self.rows = source_changes(old, self.cache, src.KEY, src.LABEL)
        self.cache["changes"] = changes.summary(self.rows)
        self.check_lock()
        store.write_cache(self.folder, self.cache, self.rows)
        store.clear_work(self.folder, [src.KEY])
        self.complete = True
        self.log(f"{src.LABEL}: done, {len(recs):,} datasets with map services "
                 f"({changes.summary(self.rows)})")

    def record_failure(self):
        """Note the failed try in the cache (the datasets stay), so everyone sharing the folder
        sees it and Fetch updates leaves the catalogue alone for a while."""
        try:
            if not self.lock.still_mine():
                return
            src = self.source
            cache = store.read_caches(self.folder).get(src.KEY) or {
                "key": src.KEY, "label": src.LABEL, "fetched": None, "datasets": [], "complete": False}
            cache = dict(cache, tried=store.now(), error=self.error)
            cache.pop("legacy", None)
            store.write_cache(self.folder, cache)
        except OSError:
            pass

    def finished(self, result):
        self.lock.release()
        self.on_finished(self, result)


def _dataset_key(name):
    return name.replace("[RETIRED] ", "").casefold()


def merge(caches, srcs):
    """The connection list: the caches of the sources srcs (in their order) as one snapshot
    {created, sources{key: info}, datasets}. A dataset an earlier source already has (same name
    or any same link) is left out: England is data.gov.uk plus what only DEFRA lists."""
    datasets, info = [], {}
    names, urls = {}, {}  # -> label of the catalogue that has it
    created = ""
    for src in srcs:
        cache = caches.get(src.KEY)
        if not cache or not cache.get("fetched"):
            continue
        own_names, own_urls, dropped = {}, {}, {}
        for d in cache.get("datasets", []):
            name, links = _dataset_key(d["name"]), set(d["services"].values())
            other = names.get(name) or next((urls[u] for u in links if u in urls), None)
            if other:
                dropped[other] = dropped.get(other, 0) + 1
                continue
            datasets.append({"source": src.KEY, "name": d["name"], "services": d["services"]})
            own_names[name] = src.LABEL
            own_urls.update(dict.fromkeys(links, src.LABEL))
        names.update(own_names)
        urls.update(own_urls)
        total = len(cache.get("datasets", []))
        # total: datasets with map services in this catalogue; datasets: those used from it;
        # also_in: {label of an earlier catalogue: how many of this one's it already has}.
        info[src.KEY] = {"label": src.LABEL, "fetched": cache["fetched"], "total": total,
                         "datasets": total - sum(dropped.values()), "dropped": sum(dropped.values()),
                         "also_in": dropped}
        created = max(created, cache["fetched"])
    return {"created": created or None, "sources": info, "datasets": datasets}


def assemble(work):
    """Records of a work file in catalogue order, each id once (pages can overlap)."""
    seen = set()
    out = []
    for offset in sorted(work["pages"], key=int):
        for rec in work["pages"][offset]["records"]:
            if rec["id"] in seen:
                continue
            seen.add(rec["id"])
            out.append(rec)
    return out


def _work(folder):
    """{key: (records fetched, total)} of the unfinished fetches in a folder."""
    out = {}
    for key in store.work_keys(folder):
        work = store.read_work(folder, key)
        if work:
            out[key] = store.work_progress(work)
    return out


class StatusTask(_Task):
    """Reads the data folders (can hang for a while on an unreachable network drive)."""

    def __init__(self, settings, on_finished):
        super().__init__("Browser Fetcher: reading data folder", SILENT | QgsTask.Flag.Hidden)
        self.settings = settings
        self.on_finished = on_finished
        self.evy = settings["evy"]
        self.use_shared = settings["use_shared"]
        self.local_folder = settings["local"]
        self.shared_folder = settings["shared"]
        self.shared_ok = False
        self.fell_back = False       # shared folder ticked, but it cannot be reached
        self.local_caches = {}
        self.shared_caches = {}
        self.local_work = {}
        # Where fetches go (the shared folder for EVY staff when reachable): its locks and work.
        self.folder = self.local_folder
        self.locks = {}
        self.legacy_lock = None      # update.lock of a version before v0.09
        self.work = {}
        # Per catalogue, the cache to use: the newer of the shared and local ones.
        self.caches = {}
        self.origins = {}            # key -> "shared" / "local"
        self.local_newer = set()     # EVY staff: keys whose local cache is newer than the shared one
        self.reachable = False

    def run(self):
        try:
            os.makedirs(self.local_folder, exist_ok=True)
            self.local_caches = store.read_caches(self.local_folder)
            self.local_work = _work(self.local_folder)
            if self.use_shared:
                self.shared_ok = os.path.isdir(self.shared_folder)
                self.fell_back = not self.shared_ok
            if self.shared_ok:
                self.folder = self.shared_folder
                self.shared_caches = store.read_caches(self.shared_folder)
                self.work = _work(self.shared_folder)
            else:
                self.work = self.local_work
            self.locks = store.read_locks(self.folder)
            self.legacy_lock = store.read_lock(self.folder)
            self.reachable = True

            fetched = lambda c: (c or {}).get("fetched") or ""
            for key in set(self.local_caches) | set(self.shared_caches):
                local, shared = self.local_caches.get(key), self.shared_caches.get(key)
                if shared and fetched(shared) >= fetched(local):
                    self.caches[key], self.origins[key] = shared, "shared"
                else:
                    self.caches[key], self.origins[key] = local, "local"
                    if self.shared_ok and fetched(local):
                        self.local_newer.add(key)
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def finished(self, result):
        self.on_finished(self, result)
