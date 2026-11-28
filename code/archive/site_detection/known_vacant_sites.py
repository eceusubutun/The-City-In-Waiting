# ==============================================================
# known_vacant_sites.py  -  site detection, layer 1: vacant sites already known in open data
# v0.1, 20 Nov 2026
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_detection\known_vacant_sites.py"
#
# What it does:
#   1. Barcelona municipal boundary (OpenStreetMap, via Nominatim)
#   2. OpenStreetMap: areas tagged as vacant or out of use
#        landuse = brownfield / construction / greenfield / vacant
#        any abandoned:* or disused:* tag, abandoned = yes, building = ruins
#   3. Urban Atlas 2012 (already on this computer): 13400 land without current use, 13300 construction sites
#      Urban Atlas 2018 / 2021 are used too if you put the .gpkg in C:\gis\inputs\urban_atlas_new\
#   4. merges overlapping areas into candidate sites, keeps sites >= MIN_AREA_M2,
#      records which sources found each site and its size class (S/M/L/XL as in the codebook)
#
# These are "known" sites: open data is incomplete and partly out of date (Urban Atlas 2012 is 14 years old).
# The next layers check them against the 2025 orthophoto and find the ones these sources miss.
#
# Outputs: C:\gis\auto\vacant_bcn_<date_time>\
#   vacant_sites.gpkg   layers: sites (merged candidates), osm, ua2012, (ua_new), boundary  -> open in QGIS
#   vacant_sites.csv    one row per site: id, area, size class, sources, OSM tags, centre (lat/lon)
#   overview.png        map of all sites, coloured by which sources found them
#   summary.json        counts per source and size class
# ==============================================================
import os, sys, json, glob, time, urllib.request, urllib.parse
from datetime import datetime

# --- 1. settings ---
GIS_DIR = r"C:\gis"
CITY_OSM_RELATION = 347950          # Barcelona municipality (OSM relation id)
CITY_NAME = "Barcelona"
UA2012_GPKG = os.path.join(GIS_DIR, "urban_atlas_2012", "ES002L2_BARCELONA_UA2012_revised_v021",
                           "ES002L2_BARCELONA_UA2012_revised_v021", "Data", "ES002L2_BARCELONA_UA2012_revised_v021.gpkg")
UA_NEW_DIR = os.path.join(GIS_DIR, "inputs", "urban_atlas_new")    # optional: Urban Atlas 2018 or 2021 .gpkg
UA_CODES = {"13400": "land without current use", "13300": "construction site"}
MIN_AREA_M2 = 1000                   # 0.1 ha; one 32 m analysis tile is ~1000 m2
CRS = "EPSG:25831"
USER_AGENT = "IAAC-MAA02-thesis-script (research)"
OVERPASS_SERVERS = ["https://overpass-api.de/api/interpreter",
                    "https://overpass.kumi.systems/api/interpreter",
                    "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
CACHE_DIR = os.path.join(GIS_DIR, "auto", "_cache_vacant")
OUT = os.path.join(GIS_DIR, "auto", "vacant_bcn_" + datetime.now().strftime("%Y%m%d_%H%M%S"))

import geopandas as gpd
import pandas as pd
from shapely.geometry import Polygon, LineString, shape
from shapely.ops import polygonize, unary_union


def log(*a):
    print(*a, flush=True)


def http(url, data=None, timeout=200):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")


def cached_json(name, fetch):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, name)
    if os.path.exists(path):
        log(f"   from cache: {path}  (delete it to download again)")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    data = fetch()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return data


# --- 2. boundary ---
def city_boundary():
    def fetch():
        q = urllib.parse.urlencode({"osm_ids": f"R{CITY_OSM_RELATION}", "format": "geojson", "polygon_geojson": 1})
        return json.loads(http("https://nominatim.openstreetmap.org/lookup?" + q))
    gj = cached_json(f"boundary_R{CITY_OSM_RELATION}.json", fetch)
    g = gpd.GeoDataFrame.from_features(gj["features"], crs="EPSG:4326")
    if g.empty:
        sys.exit("City boundary not found on Nominatim")
    return g[["geometry"]].to_crs(CRS)


# --- 3. OpenStreetMap ---
def overpass(query):
    last = None
    for url in OVERPASS_SERVERS:
        try:
            out = json.loads(http(url, data=urllib.parse.urlencode({"data": query}).encode()))
            log("   Overpass OK:", url)
            return out
        except Exception as e:
            log("   Overpass failed:", url, "-", e)
            last = e
            time.sleep(5)
    raise last


def osm_polygon(el):
    """Overpass 'out geom' element -> shapely polygon (or None for lines and points)."""
    if el["type"] == "way" and el.get("geometry"):
        pts = [(p["lon"], p["lat"]) for p in el["geometry"]]
        if len(pts) >= 4 and pts[0] == pts[-1]:
            poly = Polygon(pts)
            return poly if poly.is_valid else poly.buffer(0)
        return None
    if el["type"] == "relation" and el.get("tags", {}).get("type") in ("multipolygon", "boundary"):
        def rings(role):
            lines = [LineString([(p["lon"], p["lat"]) for p in m["geometry"]])
                     for m in el.get("members", []) if m.get("role", "outer") == role
                     and m.get("type") == "way" and len(m.get("geometry") or []) >= 2]
            return list(polygonize(unary_union(lines))) if lines else []
        outer = rings("outer")
        if not outer:
            return None
        geom = unary_union(outer)
        inner = rings("inner")
        if inner:
            geom = geom.difference(unary_union(inner))
        return geom if geom.is_valid else geom.buffer(0)
    return None


def osm_sites():
    area_id = 3600000000 + CITY_OSM_RELATION
    query = f"""[out:json][timeout:240];
area(id:{area_id})->.a;
(
  wr["landuse"~"^(brownfield|construction|greenfield|vacant)$"](area.a);
  wr[~"^(abandoned|disused)(:.*)?$"~"."](area.a);
  wr["building"="ruins"](area.a);
);
out tags geom;"""
    data = cached_json(f"osm_vacant_R{CITY_OSM_RELATION}.json", lambda: overpass(query))
    rows = []
    for el in data.get("elements", []):
        geom = osm_polygon(el)
        if geom is None or geom.is_empty:
            continue
        tags = el.get("tags", {})
        keys = [f"{k}={v}" for k, v in tags.items()
                if k in ("landuse", "building", "abandoned", "construction")
                or k.startswith("abandoned:") or k.startswith("disused:")]
        rows.append({"osm_id": f"{el['type'][0]}{el['id']}", "osm_name": tags.get("name", ""),
                     "osm_tags": "; ".join(keys), "geometry": geom})
    g = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326").to_crs(CRS) if rows else \
        gpd.GeoDataFrame(columns=["osm_id", "osm_name", "osm_tags", "geometry"], geometry="geometry", crs=CRS)
    log(f"   OSM areas: {len(g)}")
    return g


# --- 4. Urban Atlas ---
def list_layers(path):
    try:
        return [l[0] for l in gpd.list_layers(path).values]          # geopandas >= 1.0
    except Exception:
        try:
            import pyogrio
            return [l[0] for l in pyogrio.list_layers(path)]
        except Exception:
            import fiona
            return fiona.listlayers(path)


def urban_atlas(path, label):
    layers = list_layers(path)
    lyr = next((l for l in layers if "boundary" not in l.lower() and "urbancore" not in l.lower()), layers[0])
    codes = ", ".join(f"'{c}'" for c in UA_CODES)
    g, code_col = None, None
    for col in ("code_2012", "code_2018", "code_2021", "CODE2012", "CODE2018", "CODE2021"):
        try:
            g = gpd.read_file(path, layer=lyr, where=f"{col} IN ({codes})")
            code_col = col
            break
        except Exception:
            continue
    if g is None:
        log(f"   {label}: could not read the code column of layer {lyr}")
        return None
    g["ua_code"] = g[code_col].astype(str)
    g["ua_class"] = g["ua_code"].map(UA_CODES)
    g = g[["ua_code", "ua_class", "geometry"]].to_crs(CRS)
    log(f"   {label}: {len(g)} polygons ({', '.join(f'{c} {n}' for c, n in g['ua_code'].value_counts().items())})")
    return g


# --- 5. merge into candidate sites ---
def size_class(ha):
    return "S" if ha < 1 else "M" if ha < 5 else "L" if ha < 50 else "XL"


def merge(sources, boundary):
    city = boundary.geometry.union_all() if hasattr(boundary.geometry, "union_all") else boundary.unary_union
    parts = []
    for name, g in sources.items():
        if g is None or g.empty:
            continue
        g = g.copy()
        g["geometry"] = g.geometry.intersection(city)
        g = g[~g.geometry.is_empty]
        sources[name] = g
        parts.append(g.geometry)
    merged = unary_union(pd.concat(parts).tolist())
    polys = list(merged.geoms) if hasattr(merged, "geoms") else [merged]
    sites = gpd.GeoDataFrame({"geometry": polys}, crs=CRS)
    sites = sites[sites.area >= MIN_AREA_M2].reset_index(drop=True)
    sites["site_id"] = [f"BCN_{i + 1:04d}" for i in range(len(sites))]
    sites["area_m2"] = sites.area.round(0)
    sites["area_ha"] = (sites.area / 10000).round(2)
    sites["size_class"] = sites["area_ha"].apply(size_class)
    for name, g in sources.items():
        if g is None or g.empty:
            sites[f"in_{name}"] = 0
            continue
        hit = gpd.sjoin(sites[["site_id", "geometry"]], g, predicate="intersects", how="left")
        sites[f"in_{name}"] = sites["site_id"].isin(hit.dropna(subset=["index_right"])["site_id"]).astype(int)
        if name == "osm":
            agg = hit.dropna(subset=["index_right"]).groupby("site_id").agg(
                osm_ids=("osm_id", lambda s: "; ".join(sorted(set(s)))),
                osm_names=("osm_name", lambda s: "; ".join(sorted({x for x in s if x}))),
                osm_tags=("osm_tags", lambda s: " | ".join(sorted({x for x in s if x}))))
            sites = sites.merge(agg, on="site_id", how="left")
        if name.startswith("ua"):
            agg = hit.dropna(subset=["index_right"]).groupby("site_id")["ua_class"].agg(
                lambda s: "; ".join(sorted(set(s)))).rename(f"{name}_class")
            sites = sites.merge(agg, on="site_id", how="left")
    src_cols = [c for c in sites.columns if c.startswith("in_")]
    sites["sources"] = sites[src_cols].apply(lambda r: "+".join(c[3:] for c in src_cols if r[c]), axis=1)
    sites["n_sources"] = sites[src_cols].sum(axis=1)
    c = sites.geometry.centroid.to_crs("EPSG:4326")
    sites["lat"], sites["lon"] = c.y.round(6), c.x.round(6)
    return sites.fillna("")


# --- 6. outputs ---
def overview(sites, boundary):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(12, 11))
    boundary.boundary.plot(ax=ax, color="black", linewidth=0.6)
    combos = sites["sources"].value_counts().index.tolist()
    cmap = plt.get_cmap("tab10")
    from matplotlib.patches import Patch
    handles = []
    for i, combo in enumerate(combos):
        s = sites[sites["sources"] == combo]
        s.plot(ax=ax, color=cmap(i % 10), edgecolor=cmap(i % 10), linewidth=0.8)
        handles.append(Patch(color=cmap(i % 10), label=f"{combo}: {len(s)} sites, {s['area_ha'].sum():.0f} ha"))
    ax.set_title(f"{CITY_NAME}: vacant sites known in open data (>= {MIN_AREA_M2} m2), coloured by source", fontsize=11)
    ax.legend(handles=handles, fontsize=8, loc="lower right"); ax.set_axis_off()
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "overview.png"), dpi=170); plt.close(fig)


def main():
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)
    log("1/4 city boundary"); boundary = city_boundary()
    log("2/4 OpenStreetMap"); sources = {"osm": osm_sites()}
    log("3/4 Urban Atlas")
    sources["ua2012"] = urban_atlas(UA2012_GPKG, "Urban Atlas 2012") if os.path.exists(UA2012_GPKG) else None
    new = sorted(glob.glob(os.path.join(UA_NEW_DIR, "**", "*.gpkg"), recursive=True))
    if new:
        sources["ua_new"] = urban_atlas(new[0], "Urban Atlas (newer)")
    else:
        log(f"   no newer Urban Atlas in {UA_NEW_DIR} (optional)")
    log("4/4 merging into sites")
    sites = merge(sources, boundary)
    path = os.path.join(OUT, "vacant_sites.gpkg")
    sites.to_file(path, layer="sites", driver="GPKG")
    for name, g in sources.items():
        if g is not None and not g.empty:
            g.to_file(path, layer=name, driver="GPKG")
    boundary.to_file(path, layer="boundary", driver="GPKG")
    sites.drop(columns="geometry").to_csv(os.path.join(OUT, "vacant_sites.csv"), index=False, encoding="utf-8-sig")
    overview(sites, boundary)
    summary = {"city": CITY_NAME, "min_area_m2": MIN_AREA_M2, "n_sites": len(sites),
               "total_ha": round(float(sites["area_ha"].sum()), 1),
               "by_source_combination": sites["sources"].value_counts().to_dict(),
               "by_size_class": sites["size_class"].value_counts().to_dict(),
               "source_counts": {k: (0 if v is None else len(v)) for k, v in sources.items()},
               "date": datetime.now().strftime("%Y-%m-%d")}
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    log(json.dumps(summary, indent=2))
    log(f"Done in {time.time() - t0:.0f} s. Results: {OUT}")


if __name__ == "__main__":
    main()
