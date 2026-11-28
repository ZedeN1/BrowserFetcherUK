"""Style sheets for the OS NGD API Tiles connections, patched on this computer.

OS's own NGD styles (api.os.uk/.../ngd-base/styles/...) go blank in QGIS when zoomed in:
- Open data: tiles stop at z15, but the styles switch to Premium (OS NGD) layers from z16 and end
  the Open (Zoomstack) ones there; their source also says maxzoom 19, past what an Open key may
  fetch (HTTP 403).
- Premium: most layers stop at style zoom 20 (blank past about 1:200).
The fixed copies are written to the profile folder (OS does not state a licence for redistributing
its API styles) and the connections point at them (file:/// style URL; a saved project keeps the
layer's style, so it still draws on other computers). Sprites and fonts stay on api.os.uk (public).
"""
import copy
import json
import os
import time

from qgis.PyQt.QtCore import QUrl

from . import network, store

DIR = os.path.join(store.PROFILE_DIR, "ngd_styles")
SOURCE = "https://api.os.uk/maps/vector/ngd/ota/v1/collections/ngd-base/styles/"
# Style name in connection names -> OS style id (EPSG:3857).
STYLES = {"Outdoor": "3857", "Road": "road-3857", "Light": "light-3857", "Black and White": "blackwhite-3857"}
OPEN_MAX_TILE_ZOOM = 15      # last Open zoom level of OS NGD API Tiles (3857)
PREMIUM_MAX_TILE_ZOOM = 19
PREMIUM_FROM = 16            # first style zoom of OS's Premium (OS NGD) layers
OS_LAST_STYLE_ZOOM = 20      # OS's maxzoom on its most detailed layers
REFRESH_DAYS = 30            # fetch OS's styles again after this long


def file_name(style, open_data):
    return f"OS_NGD_3857_{'Open_' if open_data else ''}{style.replace(' ', '_')}.json"


def path(style, open_data):
    return os.path.join(DIR, file_name(style, open_data))


def url(style, open_data):
    return QUrl.fromLocalFile(path(style, open_data)).toString()


def patch(style, open_data):
    """A copy of an OS NGD style that keeps drawing when zoomed in (and, for Open data, only uses
    what Open tiles hold and never asks for tiles past z15)."""
    s = copy.deepcopy(style)
    layers = []
    for layer in s.get("layers", []):
        lo, hi = layer.get("minzoom"), layer.get("maxzoom")
        if open_data and lo is not None and lo >= PREMIUM_FROM:
            continue  # Premium data: not in Open tiles
        if hi is not None and hi >= (PREMIUM_FROM if open_data else OS_LAST_STYLE_ZOOM):
            del layer["maxzoom"]  # last level of this layer: keep drawing when zoomed in
        layers.append(layer)
    s["layers"] = layers
    for source in s.get("sources", {}).values():
        source["maxzoom"] = OPEN_MAX_TILE_ZOOM if open_data else PREMIUM_MAX_TILE_ZOOM
    return s


def missing():
    return [p for st in STYLES for o in (True, False) for p in [path(st, o)] if not os.path.isfile(p)]


def _age_days():
    times = [os.path.getmtime(p) for st in STYLES for o in (True, False)
             for p in [path(st, o)] if os.path.isfile(p)]
    return (time.time() - min(times)) / 86400 if times else None


def ensure(force=False):
    """Fetch and patch OS's NGD styles when any file is missing, they are older than REFRESH_DAYS,
    or force. Blocking (a few seconds). Returns "" when the files are ready, else what went wrong
    (old files, if any, are kept)."""
    age = _age_days()
    if not force and not missing() and age is not None and age < REFRESH_DAYS:
        return ""
    os.makedirs(DIR, exist_ok=True)
    try:
        for style, sid in STYLES.items():
            original = json.loads(network.request(SOURCE + sid, timeout=60))
            if not original.get("layers"):
                raise RuntimeError(f"no layers in OS style {sid}")
            for open_data in (True, False):
                tmp = path(style, open_data) + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(patch(original, open_data), f, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, path(style, open_data))
    except (RuntimeError, ValueError, OSError) as e:
        return f"could not fetch the OS NGD style sheets ({e})"
    return ""
