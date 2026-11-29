# Browser Fetcher UK

QGIS plugin that fills the QGIS Browser with UK government map services: every dataset with a WMS,
WMTS, WFS, OGC API Features, WCS, XYZ or vector tile service in the catalogues of

- **England**: data.gov.uk; optionally also the DEFRA Data Services Platform catalogue, which adds
  about 90 datasets data.gov.uk lacks (Marine Management Organisation, a few Natural England and
  Rural Payments Agency ones)
- **Scotland**: Spatial Data Scotland
- **Wales**: Natural Resources Wales

plus built-in BGS, UKCEH, OpenStreetMap and Mapzen connections and any connections of your own.
About 3,000 connections in all. QGIS 3.30 or later, including QGIS 4.

## Install

Add the plugin repository `https://ZedeN1.github.io/qgis-plugins/plugins.xml` in
**Plugins > Manage and Install Plugins > Settings**, then install **Browser Fetcher UK**.
Open it from the toolbar or **Web > Browser Fetcher UK**.

## Use

The window has two steps, top to bottom.

1. **Fetch the catalogues.** Each of the four catalogues has its own row: a bar showing how long ago
   it was fetched (amber: out of date, red: its last fetch failed), its own **Fetch** and **Stop**
   buttons, and a progress bar while it is being fetched. **Fetch updates** (highlighted when
   something is out of date) fetches every catalogue older than 24 hours, and runs by itself each
   time you open the window (Settings; not when the shared folder cannot be reached).

   | Catalogue | Takes | Fetched by |
   |---|---|---|
   | England (data.gov.uk), Scotland, Wales | under a minute each | Fetch updates, once 24 hours old |
   | England (DEFRA catalogue), optional | about 3-4 minutes | its own **Fetch** button only |

   The DEFRA catalogue is optional (**Settings > Catalogues**): few people need what it adds, so
   Fetch updates leaves it alone; once you fetch it, its datasets are in the list like any other's.
   The age is in **Settings** ("never" leaves every catalogue to its own Fetch button). After a failed
   fetch, Fetch updates leaves that catalogue alone for 6 hours. A stopped fetch keeps every page
   fetched so far, and the next fetch of that catalogue carries on from there (on any computer that
   can see the folder). Fetching never changes your QGIS Browser, and you can keep working meanwhile.
   Each catalogue's changes join the list as soon as it finishes, so you can apply some while others
   are still fetching; each bar shows how many ticked changes its catalogue has to apply.
   The DEFRA bar reads e.g. "483 datasets, 93 only here": the rest are also in data.gov.uk and
   are taken from there.
2. **Tick the changes to apply.** The list compares the fetched catalogues with what is really in your
   Browser: new (green), updated, renamed, retired or reinstated (yellow) and removed (red) datasets,
   with the catalogue of each. Connections left by the old `AddConnectionsToQGIS.py` script are
   included (untidy old names show as Renamed, datasets no longer in the catalogues as Removed).
   Use the tick box in the header corner or the **Tick** menu (Default ticks, Untick all, Tick all new /
   updated / removed). Your ticks are remembered: an unticked change stays unticked (grey italics)
   until you tick it again. Default ticks everything except old-script-style connections whose URLs
   come from no catalogue the plugin knows, as those are probably your own.

Then **Apply** (make the ticked changes and keep the window open: only the unticked changes stay
listed), **OK** (apply and close) or **Cancel** (close without applying; fetches carry on). Nothing is
downloaded when applying. Every Apply first saves a backup of all your Browser connections;
**Settings > Restore backup** puts them back (last 10 kept). Connections with other names are never
touched.

- With DEFRA fetched, England is data.gov.uk plus the DEFRA catalogue's datasets that data.gov.uk
  lacks: a dataset is taken from the first catalogue in the list that has it (same name or any same
  link).
  data.gov.uk also lists some retired services.
- **Show** switches the list to your last Apply or to what each earlier fetch changed in its
  catalogue; any list can be saved as CSV.
- **Settings** opens to the right: EVY staff, shared and local folders, the out-of-date ages, custom connections, OS Data
  Hub keys, catalogues, XML export, backups, removal and the log.

### Shared folder (teams)

**Shared folder** (in Settings, ticked for EVY staff) fetches into, and applies from, a folder
shared with your team instead of your local folder. **EVY staff** is ticked by default and sets
Shared folder to match when you tick or untick it; untick it if you are not Edenvale Young staff (or
click *Not EVY staff?* in the warning when the O: drive cannot be reached). Both choices are
remembered, and either team can tick Shared folder and point it at any network folder. Catalogues are fetched into the
shared folder, so one person fetching is enough and everyone else only needs **Apply**. A lock per
catalogue stops two people fetching the same one at once; a fetch that stopped without finishing
(QGIS closed, laptop asleep) can be carried on by anyone after 15 minutes. When the shared folder
cannot be reached, the plugin uses the local folder (Apply keeps a local copy of the shared
catalogues for this). Back on the network, the newer fetch of each catalogue is used. Your own newer
fetch of an optional catalogue (DEFRA) can be shared with **Copy to shared folder** (after a preview of what
changes for everyone); a fetch interrupted off the network carries on in the local folder. Nothing
is copied automatically.

EVY staff mode also adds Ordnance Survey connections and the LIDAR WCS (`WCS EVY: LIDAR MapCache`)
through the EVY Niagara proxy, which only work on the EVY VPN.

### Ordnance Survey (your own OS Data Hub keys)

**Settings > OS Data Hub keys** takes your own keys from your
[OS Data Hub projects](https://osdatahub.os.uk/data/apis/projects) and adds OS Maps API (XYZ and WMTS),
OS NGD API Tiles, OS Vector Tile API, OS Features API and OS NGD API Features connections:

- **Open** key: connections named `OS: ...`, kept to OpenData (zoom levels / style sheets).
- **Premium** key: connections named `OS: Premium ...` with Premium data (another licence, Premium
  transactions may be charged). With only a Premium key, the Open XYZ and vector tile connections use
  it, still kept to OpenData zoom levels; the Open WMTS and Features API connections need an Open key.

OS's own OS NGD API Tiles style sheets go blank when you zoom in, so the plugin downloads them, fixes
their zoom ranges (the Open ones also stop asking for Premium tiles) and keeps the copies in your
profile folder, refreshing them every 30 days.

The keys are kept encrypted in the QGIS authentication database of your profile (QGIS asks for its
master password the first time; tick the option to store it in the Windows Credential Manager or
system keychain so it is not asked again). Connections and projects only hold a reference to it, so
projects saved with these layers open for colleagues who have entered their own keys.

### Custom connections and catalogues

- **Settings > Custom connections**: one list of the built-in and your own connections, each with a tick
  box to choose which are used. Add your own (import QGIS connection XML files, or pick connections
  already in your Browser) and export any of them to share.
- **Settings > Catalogues**: the catalogues searched (CKAN, DEFRA or GeoNetwork 4 APIs), their URLs,
  connection name prefixes, their order and which are optional. Import / export as JSON.
- **Export XML** saves every connection as QGIS XML files.

## Files

| Where | What |
|---|---|
| Data folder (shared or local) | `cache/` (one file per catalogue), `history/` (change CSV of each fetch), `work/` (unfinished fetches), `locks/`, `update.log`; `snapshot.json` from versions before 0.09 is still read |
| QGIS profile `BrowserFetcherUK/` | `applied.json` (last Apply), `owned.json` (connections the plugin added), `choices.json` (your ticks), `backups/` (last 10), `custom_connections.json`, `sources.json` |

## Issues

https://github.com/ZedeN1/BrowserFetcherUK/issues
