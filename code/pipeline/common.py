# ==============================================================
# common.py - shared settings and helpers for the pipeline (v0.1, 26 Nov 2026)
# Used by run.py and the step files p1 ... p6. Nothing to run here.
# ==============================================================
import os, sys, json, time, unicodedata
from datetime import datetime

GIS_DIR = r"C:\gis"
SCRIPT_DIR = os.path.join(GIS_DIR, "script")
AUTO_DIR = os.path.join(GIS_DIR, "auto")
INPUTS = os.path.join(GIS_DIR, "inputs")
PIPE_DIR = os.path.dirname(os.path.abspath(__file__))
CRS = "EPSG:25831"
USER_AGENT = "IAAC-MAA02-thesis-script (research)"
OVERPASS_SERVERS = ["https://overpass-api.de/api/interpreter",
                    "https://overpass.kumi.systems/api/interpreter",
                    "https://overpass.private.coffee/api/interpreter"]

# ---- evidence weights for the vacancy score (step 2). Change here, the website shows them. ----
SCORE_WEIGHTS = {
    "model_probability": 0.45,     # segmentation model: probability of vacant land
    "no_building": 0.25,           # 1 - share of the site covered by Catastro buildings
    "urban_atlas_unused": 0.15,    # share of the site in Urban Atlas class 13400 "land without current use"
    "no_osm_active_use": 0.15,     # 1 - share of the site in OSM active uses (parks, pitches, beach ...)
}
# layers planned but not yet in (kept as empty columns so the JSON and website already have a place for them)
PLANNED_LAYERS = ["activity"]


def log(*a):
    print(*a, flush=True)


def slug(t):
    """Same slug as site_detection/uvl_bcn.py, so the detection folders are found."""
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return "".join(c if c.isalnum() else "_" for c in t.lower()).strip("_")


def http_get(url, params=None, timeout=120, tries=3, binary=False):
    import requests
    last = None
    for k in range(tries):
        try:
            r = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": USER_AGENT})
            if r.status_code == 200:
                return r.content if binary else r.text
            last = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:
            last = str(e)
        time.sleep(3 * (k + 1))
    raise RuntimeError(f"download failed ({url}): {last}")


def overpass(query, timeout=180):
    import requests
    last = None
    for server in OVERPASS_SERVERS:
        for k in range(2):
            try:
                r = requests.post(server, data={"data": query}, timeout=timeout, headers={"User-Agent": USER_AGENT})
                if r.status_code == 200:
                    return r.json()
                last = f"{server}: HTTP {r.status_code}"
            except Exception as e:
                last = f"{server}: {e}"
            time.sleep(5)
    raise RuntimeError("Overpass failed: " + str(last))


def save_json(obj, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2, default=str)


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")
