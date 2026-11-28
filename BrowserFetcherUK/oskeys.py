"""The user's own OS Data Hub API keys (https://osdatahub.os.uk/data/apis/projects).

Each key is kept in the QGIS authentication database of the profile (encrypted with the QGIS
master password, untouched by plugin updates) as an "API Header" configuration that sends the
header "key: <key>" on every request. Connections refer to it by id (authcfg), so the key is in
no connection setting, project file, backup or export. The ids are fixed, so a project saved by
one user opens for anyone who has entered their own key in this plugin.

Listing the configurations does not need the master password; storing one does (QGIS asks).
"""
from qgis.core import QgsApplication, QgsAuthMethodConfig

from . import network

OPEN, PREMIUM = "open", "premium"
LEVELS = (OPEN, PREMIUM)
LABELS = {OPEN: "Open", PREMIUM: "Premium"}
IDS = {OPEN: "bfuoso1", PREMIUM: "bfuosp1"}
NAMES = {level: f"Browser Fetcher UK: OS Data Hub ({LABELS[level]})" for level in LEVELS}
METHOD = "APIHeader"
HEADER = "key"
PROJECTS_URL = "https://osdatahub.os.uk/data/apis/projects"

# A tile over central London at the first zoom level that is Premium on OS Maps API (z17) and
# the last Open one (z16): Open keys get 403 at z17.
_TEST = "https://api.os.uk/maps/raster/v1/zxy/Road_3857/{z}/{x}/{y}.png"
_TEST_TILES = {16: (32744, 21792), 17: (65489, 43584)}


def _manager():
    return QgsApplication.authManager()


def available():
    """{level: authcfg id} of the keys stored (no master password needed)."""
    ids = set(_manager().configIds())
    return {level: cid for level, cid in IDS.items() if cid in ids}


def store_key(level, key):
    """Save (or replace) the key of this level. QGIS asks for the master password if needed.
    Returns True when stored."""
    cfg = QgsAuthMethodConfig(METHOD)
    cfg.setId(IDS[level])
    cfg.setName(NAMES[level])
    cfg.setUri("https://api.os.uk")
    cfg.setConfig(HEADER, key.strip())
    result = _manager().storeAuthenticationConfig(cfg, True)
    return result if isinstance(result, bool) else bool(result[0])


def remove_key(level):
    if IDS[level] in _manager().configIds():
        return bool(_manager().removeAuthenticationConfig(IDS[level]))
    return True


def check_key(key):
    """What the key gives on OS Maps API: (OPEN or PREMIUM, "") or (None, reason)."""
    def get(z):
        x, y = _TEST_TILES[z]
        return network.request(_TEST.format(z=z, x=x, y=y), headers={HEADER: key.strip()}, timeout=30)

    try:
        get(16)
    except RuntimeError as e:
        if "401" in str(e):
            return None, "OS Data Hub does not accept this key (HTTP 401)"
        return None, f"could not check the key: {e}"
    try:
        get(17)
        return PREMIUM, ""
    except RuntimeError as e:
        if "403" in str(e):
            return OPEN, ""
        return None, f"could not check the key: {e}"
