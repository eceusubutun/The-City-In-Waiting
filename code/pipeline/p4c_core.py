# p4c_core.py - the core JSON of every site (core_template.json v0.1, 27 Nov 2026)
# Blocks: case + site + objects + current_conditions (was "before" in the 1.1 / 1.2 case template).
# Same sources and rules as the Can Batllo automation (spatial_reading/steps s11-s16, rules decided by Ece,
# 16 Nov 2026), but every dataset is downloaded ONCE for the whole city and then read for all sites.
# Writes: doc["core"] in every site JSON (p4_json\sites\), p4c_core\core\<site>.json, and
#         p4c_core\core_features.csv = the clustering features (fields with cluster = yes in the template).
# Not yet: slope and vegetation height (DTM / nDSM tiles), flood risk, padro surroundings (see template).
import os, glob, json, math, time, hashlib
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from common import GIS_DIR, INPUTS, CRS, http_get, overpass, log, save_json, load_json, now

CENTRE = ("Placa de Catalunya", 41.38701, 2.17000)
RING_M = 500
GRID_M = 5                                   # raster cell for the 500 m ring shares (buildings, Urban Atlas)
CORE_MIN_AREA = 1000                         # clustered sites (same as the website default filter)
UA_FILE = next(iter(glob.glob(os.path.join(GIS_DIR, "urban_atlas_2012", "**", "*BARCELONA*UA2012*.gpkg"), recursive=True)), None)
UA_LAYER = "ES002L2_BARCELONA_UA2012_revised"
GEO_WMS = "https://geoserveis.icgc.cat/servei/catalunya/geologia-territorial/wms"
MUC = "https://gissrv.diba.cat/arcgis/rest/services/CARTOBASE/MUC/MapServer/1/query"
CATASTRO_CP = "https://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx"
CP_CACHE = os.path.join(INPUTS, "cache", "catastro_cp")
MUC_CACHE = os.path.join(INPUTS, "cache", "muc")
STRUCTURES = {"man_made": "^(chimney|silo|storage_tank|tower|water_tower|gasometer|crane|works|kiln|bunker_silo)$",
              "historic": "^(ruins|industrial|building)$", "power": "^(substation|plant)$"}
UA_GROUPS = {   # Urban Atlas 2012 code -> ring class
    "residential": lambda c: c.startswith("111") or c.startswith("112") or c == "11300",
    "industrial_commercial": lambda c: c == "12100",
    "transport": lambda c: c[:3] in ("122", "123", "124"),
    "green_open": lambda c: c[:3] in ("141", "142") or c[0] in "235",
    "vacant_construction": lambda c: c[:3] in ("133", "134"),
}
LITHO = [("made_ground", ("reblert", "antròpic", "antropic")),
         ("gravel", ("grava", "graves", "còdol", "codol", "conglomerat")),
         ("sand", ("sorra", "sorres", "arena", "arenes")),
         ("silt", ("llim", "llims", "lim", "loess")),
         ("clay", ("argila", "argiles", "lutita", "lutites", "marga", "margues")),
         ("rock", ("calcàri", "calcari", "granit", "pissarr", "gres", "dolomi", "esquist", "basalt"))]
PERM = {"gravel": "permeable", "sand": "permeable", "silt": "semi_permeable", "clay": "impermeable",
        "rock": "unknown", "made_ground": "unknown", "unknown": "unknown"}
MUC_GROUPS = [("green_system", "SV"), ("equipment_system", "SE"), ("other_system", "S"),
              ("residential", "R"), ("activity", "A"), ("mixed", "M"), ("non_developable", "N")]


# ---------------- OSM (one query for the city) ----------------
def osm_city(bounds_4326, cache):
    data = load_json(cache)
    if data is None:
        w, s, e, n = bounds_4326
        bb = f"{s - 0.02},{w - 0.02},{n + 0.02},{e + 0.02}"
        q = (f"[out:json][timeout:300];("
             f'node["highway"="bus_stop"]({bb});nwr["railway"="station"]({bb});'
             f'way["highway"~"^(motorway|trunk|primary)$"]({bb});nwr["shop"="supermarket"]({bb});'
             f'way["natural"="coastline"]({bb});nwr["natural"="water"]({bb});way["waterway"="river"]({bb});'
             f'nwr["leisure"="park"]({bb});way["landuse"="railway"]({bb});'
             f'way["railway"~"^(rail|disused|abandoned)$"]({bb});'
             + "".join(f'nwr["{k}"~"{v}"]({bb});' for k, v in STRUCTURES.items())
             + f'relation["boundary"="administrative"]["admin_level"~"^(9|10)$"]({bb});'
             f");out geom;")
        data = overpass(q, timeout=400)
        save_json(data, cache)
    return data.get("elements", [])


def el_geom(el):
    from shapely.geometry import Point, LineString, Polygon
    from shapely.ops import polygonize, unary_union
    t = el["type"]
    if t == "node":
        return Point(el["lon"], el["lat"])
    if t == "way":
        pts = [(p["lon"], p["lat"]) for p in el.get("geometry", [])]
        if len(pts) < 2:
            return None
        if len(pts) >= 4 and pts[0] == pts[-1] and not el.get("tags", {}).get("highway") \
                and el.get("tags", {}).get("natural") != "coastline" and "waterway" not in el.get("tags", {}) \
                and el.get("tags", {}).get("railway") is None:
            return Polygon(pts)
        return LineString(pts)
    if t == "relation":
        lines = [LineString([(p["lon"], p["lat"]) for p in m["geometry"]]) for m in el.get("members", [])
                 if m.get("type") == "way" and m.get("role", "outer") in ("outer", "") and len(m.get("geometry", [])) >= 2]
        polys = list(polygonize(unary_union(lines))) if lines else []
        return unary_union(polys) if polys else None
    return None


def osm_layers(els):
    """OSM elements -> dict of GeoDataFrames (EPSG:25831), one per kind the core needs."""
    import geopandas as gpd, re
    kinds = {k: [] for k in ("bus_stop", "metro", "train_above_ground", "main_road", "supermarket", "water",
                             "park", "rail_yard", "rail_line", "structure", "barri", "district")}
    for el in els:
        tg = el.get("tags", {})
        g = el_geom(el)
        if g is None or g.is_empty:
            continue
        if not g.is_valid:
            import shapely
            g = shapely.make_valid(g)
        row = {"geometry": g, "name": tg.get("name"), "tag": None}
        if tg.get("highway") == "bus_stop":
            kinds["bus_stop"].append(row)
        if tg.get("railway") == "station":
            op = (tg.get("operator", "") + " " + tg.get("network", "")).upper()
            if tg.get("station") == "subway" and "FGC" not in op and "FERROCARRILS" not in op:
                kinds["metro"].append(row)                                     # Ece: metro only, FGC excluded
            under = tg.get("location") == "underground" or str(tg.get("level", "0")).startswith("-")
            if tg.get("train") == "yes" and tg.get("station") not in ("subway", "light_rail") and not under:
                kinds["train_above_ground"].append(row)
        if re.match("^(motorway|trunk|primary)$", tg.get("highway", "")):
            kinds["main_road"].append(row)
        if tg.get("shop") == "supermarket":
            kinds["supermarket"].append(row)
        culvert = tg.get("tunnel") in ("culvert", "yes") or tg.get("amenity") == "fountain"
        if not culvert and (tg.get("natural") == "coastline" or tg.get("waterway") == "river"
                            or (tg.get("natural") == "water" and tg.get("water") in ("river", "lake", "reservoir", "lagoon"))):
            kinds["water"].append(row)                                         # Ece: canals, ponds, fountains excluded
        if tg.get("leisure") == "park":
            kinds["park"].append(row)
        if tg.get("landuse") == "railway":
            kinds["rail_yard"].append(row)
        if el["type"] == "way" and tg.get("railway") in ("rail", "disused", "abandoned"):
            kinds["rail_line"].append({**row, "tag": "railway=" + tg["railway"]})
        for k, v in STRUCTURES.items():
            if tg.get(k) and re.match(v, tg[k]):
                kinds["structure"].append({**row, "tag": f"{k}={tg[k]}"})
        if tg.get("boundary") == "administrative" and el["type"] == "relation":
            if tg.get("admin_level") == "10":
                kinds["barri"].append(row)
            elif tg.get("admin_level") == "9":
                kinds["district"].append(row)
    out = {}
    for k, rows in kinds.items():
        g = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326") if rows else \
            gpd.GeoDataFrame({"name": [], "tag": []}, geometry=[], crs="EPSG:4326")
        out[k] = g.to_crs(CRS)
    return out


def nearest_m(layer, geom, exclude_inside=False):
    import shapely
    if layer is None or not len(layer):
        return None
    geoms = layer.geometry.values
    if exclude_inside:
        geoms = geoms[~shapely.within(geoms, geom)]
        if not len(geoms):
            return None
    tree = shapely.STRtree(geoms)
    i, d = tree.query_nearest(geom, return_distance=True)
    return int(round(float(d[0]))) if len(d) else None


# ---------------- Catastro parcels (CP), same tiling as the buildings in p2 ----------------
def catastro_parcels(bounds):
    import geopandas as gpd, pandas as pd
    os.makedirs(CP_CACHE, exist_ok=True)
    x0, y0, x1, y1 = bounds
    parts = []
    for tx in np.arange(x0, x1, 500):
        for ty in np.arange(y0, y1, 500):
            bb = (tx, ty, min(tx + 500, x1), min(ty + 500, y1))
            key = hashlib.md5(("%.0f,%.0f,%.0f,%.0f" % bb).encode()).hexdigest()[:12]
            path = os.path.join(CP_CACHE, key + ".gml")
            if not os.path.exists(path):
                data = http_get(CATASTRO_CP, params={
                    "service": "wfs", "version": "2.0.0", "request": "getfeature", "typenames": "CP.CadastralParcel",
                    "srsname": "EPSG::25831", "bbox": "%.0f,%.0f,%.0f,%.0f" % bb}, binary=True)
                with open(path, "wb") as fh:
                    fh.write(data)
            try:
                g = gpd.read_file(path)
            except Exception:
                continue
            if len(g) == 0 or g.geometry.isna().all():
                continue
            g = (g.set_crs(CRS) if g.crs is None else g).to_crs(CRS)
            gx0, gy0, _, _ = g.total_bounds
            if gx0 > 1e6 and gy0 < 1e6:                                       # axis order swapped
                from shapely.ops import transform
                g["geometry"] = g.geometry.apply(lambda s: transform(lambda x, y, z=None: (y, x), s))
            parts.append(g)
    if not parts:
        return None
    p = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs=CRS)
    p = p[p.geometry.notna() & p.geometry.is_valid]
    ref = next((c for c in p.columns if "nationalcadastral" in c.lower()), None) or \
          next((c for c in p.columns if "reference" in c.lower() or c.lower() == "localid"), None)
    p["cp_ref"] = p[ref].astype(str) if ref else p.index.astype(str)
    return p.drop_duplicates("cp_ref")


# ---------------- Catastro tiles: only tiles that touch `need`, 6 downloads at a time ----------------
def catastro_tiles(bounds, need, url, typename, cache):
    """Same 500 m tile boxes and cache names as p2.catastro_buildings (so tiles already downloaded are reused),
    but only the tiles that touch `need` (a shapely geometry), downloaded in parallel."""
    import geopandas as gpd, pandas as pd, shapely
    os.makedirs(cache, exist_ok=True)
    x0, y0, x1, y1 = bounds
    tiles = []
    for tx in np.arange(x0, x1, 500):
        for ty in np.arange(y0, y1, 500):
            bb = (tx, ty, min(tx + 500, x1), min(ty + 500, y1))
            if need is not None and not need.intersects(shapely.box(*bb)):
                continue
            key = hashlib.md5(("%.0f,%.0f,%.0f,%.0f" % bb).encode()).hexdigest()[:12]
            tiles.append((bb, os.path.join(cache, key + ".gml")))
    missing = [t for t in tiles if not os.path.exists(t[1])]
    log(f"      {len(tiles)} tiles needed, {len(tiles) - len(missing)} in cache, {len(missing)} to download")

    def fetch(t):
        bb, path = t
        try:
            data = http_get(url, params={"service": "wfs", "version": "2.0.0", "request": "getfeature", "typenames": typename,
                                         "srsname": "EPSG::25831", "bbox": "%.0f,%.0f,%.0f,%.0f" % bb}, binary=True)
        except Exception as e:
            log(f"      tile {bb[:2]} failed, skipped ({str(e)[:80]}); run again later to fill it")
            return
        with open(path + ".part", "wb") as fh:
            fh.write(data)
        os.replace(path + ".part", path)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        for n, _ in enumerate(ex.map(fetch, missing)):
            if (n + 1) % 50 == 0:
                el = time.time() - t0
                log(f"      {n + 1} / {len(missing)} tiles · about {el / (n + 1) * (len(missing) - n - 1) / 60:.0f} min left")
    parts = []
    for bb, path in tiles:
        if not os.path.exists(path):
            continue
        with open(path, "rb") as fh:
            head = fh.read(4000)
        if b"member" not in head.lower():                                  # BU uses featureMember, CP member
            continue
        try:
            g = gpd.read_file(path)
        except Exception:
            continue
        if len(g) == 0 or g.geometry.isna().all():
            continue
        g = (g.set_crs(CRS) if g.crs is None else g).to_crs(CRS)
        gx0, gy0, _, _ = g.total_bounds
        if gx0 > 1e6 and gy0 < 1e6:                                           # axis order swapped
            from shapely.ops import transform
            g["geometry"] = g.geometry.apply(lambda q: transform(lambda x, y, z=None: (y, x), q))
        parts.append(g)
    if not parts:
        return gpd.GeoDataFrame(geometry=[], crs=CRS)
    b = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs=CRS)
    b = b[b.geometry.notna() & b.geometry.is_valid]
    idc = next((c for c in b.columns if c.lower() in ("gml_id", "localid")), None)
    return (b.drop_duplicates(idc) if idc else b).reset_index(drop=True)


# ---------------- MUC zoning (Diputacio de Barcelona ArcGIS service) ----------------
def esri_polygon(rings):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    outer, holes = [], []
    for r in rings:
        signed = sum(r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1] for i in range(len(r) - 1))
        (outer if signed < 0 else holes).append(Polygon(r))                 # clockwise = outer
    g = unary_union(outer) if outer else None
    for h in holes:
        g = g.difference(h) if g is not None else g
    return g


def muc_city(bounds):
    import geopandas as gpd
    os.makedirs(MUC_CACHE, exist_ok=True)
    x0, y0, x1, y1 = bounds
    rows = []
    for tx in np.arange(x0, x1, 1000):
        for ty in np.arange(y0, y1, 1000):
            bb = (tx, ty, min(tx + 1000, x1), min(ty + 1000, y1))
            path = os.path.join(MUC_CACHE, "%.0f_%.0f.json" % bb[:2])
            feats = load_json(path)
            if feats is None:
                feats, off = [], 0
                while True:
                    import requests
                    body = {"geometry": "%.0f,%.0f,%.0f,%.0f" % bb, "geometryType": "esriGeometryEnvelope",
                            "inSR": 25831, "outSR": 25831, "spatialRel": "esriSpatialRelIntersects",
                            "outFields": "C_QUAL_MUC,D_QUAL_AJT", "returnGeometry": "true", "f": "json",
                            "resultOffset": off, "resultRecordCount": 1000}
                    js = requests.post(MUC, data=body, timeout=120).json()
                    if "error" in js:
                        raise RuntimeError(f"MUC service: {js['error']}")
                    got = js.get("features", [])
                    feats += got
                    if not js.get("exceededTransferLimit") or not got:
                        break
                    off += len(got)
                save_json(feats, path)
            for f in feats:
                g = esri_polygon(f["geometry"]["rings"]) if f.get("geometry", {}).get("rings") else None
                if g is not None and not g.is_empty:
                    rows.append({"code": f["attributes"].get("C_QUAL_MUC"), "desc": f["attributes"].get("D_QUAL_AJT"), "geometry": g})
    if not rows:
        return None
    m = gpd.GeoDataFrame(rows, geometry="geometry", crs=CRS)
    # a polygon that crosses several 1 km tiles comes back once per tile: keep it once (27 Nov bug: shares > 100 %)
    m = m[~(m["code"].astype(str) + m.geometry.apply(lambda g: g.wkb_hex)).duplicated()].reset_index(drop=True)
    m["geometry"] = m.geometry.buffer(0)
    return m


def muc_group(code):
    c = (code or "").upper()
    for name, prefix in MUC_GROUPS:
        if c.startswith(prefix):
            return name
    return "other"


# ---------------- geology (ICGC 1:50,000, one point per site) ----------------
def geology_at(xy):
    import urllib.parse
    x, y = xy
    p = {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetFeatureInfo", "LAYERS": "unitats-geologiques-50000",
         "QUERY_LAYERS": "unitats-geologiques-50000", "STYLES": "", "CRS": "EPSG:25831",
         "BBOX": f"{x - 25},{y - 25},{x + 25},{y + 25}", "WIDTH": 51, "HEIGHT": 51, "I": 25, "J": 25,
         "INFO_FORMAT": "application/geo+json", "FEATURE_COUNT": 1}
    try:
        raw = http_get(GEO_WMS + "?" + urllib.parse.urlencode(p))
        js = json.loads(raw)
        pr = js["features"][0]["properties"] if js.get("features") else {}
        low = {k.lower(): v for k, v in pr.items()}
        out = {"code": low.get("codi"), "description": low.get("descripcio") or low.get("descripció")}
        if not out["code"]:
            out["raw"] = raw[:300]
        return out
    except Exception as e:
        return {"code": None, "description": None, "error": str(e)[:100]}


def soil_from(desc):
    low = (desc or "").lower()
    first = None
    for soil, words in LITHO:
        for w in words:
            k = low.find(w)
            if k >= 0 and (first is None or k < first[1]):
                first = (soil, k)
    soil = first[0] if first else "unknown"
    if any(w in low for w in dict(LITHO)["clay"]) and any(w in low for w in dict(LITHO)["silt"]):
        soil = "silt"                                                         # Ece: clay + silt/loess -> silt
    return soil


# ---------------- ring shares from rasters (buildings, Urban Atlas) ----------------
class Grid:
    def __init__(self, bounds):
        from rasterio.transform import from_origin
        x0, y0, x1, y1 = bounds
        self.x0, self.y1 = math.floor(x0 / GRID_M) * GRID_M, math.ceil(y1 / GRID_M) * GRID_M
        self.W = int(math.ceil((x1 - self.x0) / GRID_M))
        self.H = int(math.ceil((self.y1 - y0) / GRID_M))
        self.T = from_origin(self.x0, self.y1, GRID_M, GRID_M)

    def burn(self, shapes, dtype="uint8"):
        from rasterio import features
        return features.rasterize(shapes, out_shape=(self.H, self.W), transform=self.T, fill=0, dtype=dtype, all_touched=False)

    def window(self, geom):
        from rasterio import features
        from rasterio.transform import from_origin
        gx0, gy0, gx1, gy1 = geom.bounds
        c0 = max(int((gx0 - self.x0) // GRID_M), 0); c1 = min(int((gx1 - self.x0) // GRID_M) + 1, self.W)
        r0 = max(int((self.y1 - gy1) // GRID_M), 0); r1 = min(int((self.y1 - gy0) // GRID_M) + 1, self.H)
        T = from_origin(self.x0 + c0 * GRID_M, self.y1 - r0 * GRID_M, GRID_M, GRID_M)
        m = features.geometry_mask([geom], out_shape=(r1 - r0, c1 - c0), transform=T, invert=True)
        return (slice(r0, r1), slice(c0, c1)), m


def clean(x):
    """NaN -> None everywhere (NaN is not valid JSON and breaks the website)."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, float) and math.isnan(x):
        return None
    return x.item() if hasattr(x, "item") and not isinstance(x, (str, bytes)) else x


def val(x):
    if x is None:
        return None
    try:
        if isinstance(x, float) and math.isnan(x):
            return None
    except Exception:
        pass
    return x.item() if hasattr(x, "item") else x


def run(ctx):
    import geopandas as gpd, pandas as pd, shapely
    from shapely.geometry import Point
    import importlib
    p2 = importlib.import_module("p2_layers")
    out = os.path.join(ctx["out"], "p4c_core")
    os.makedirs(os.path.join(out, "core"), exist_ok=True)
    docs = load_json(ctx["site_docs"])
    byid = {d["site_id"]: d for d in docs}
    s = gpd.read_file(ctx["sites_json_gpkg"], layer="sites").to_crs(CRS)
    s = s[s["site_key"].isin(byid)].reset_index(drop=True)
    area_poly = gpd.read_file(ctx["detected"], layer="area").to_crs(CRS)
    city_km2 = float(area_poly.geometry.area.sum()) / 1e6
    R_km = math.sqrt(city_km2 / math.pi)
    centre = gpd.GeoSeries([Point(CENTRE[2], CENTRE[1])], crs="EPSG:4326").to_crs(CRS).iloc[0]
    sb = s.total_bounds
    rb = (sb[0] - RING_M - 50, sb[1] - RING_M - 50, sb[2] + RING_M + 50, sb[3] + RING_M + 50)
    log(f"   {len(s)} sites · city {city_km2:.1f} km2 (R = {R_km:.2f} km)")

    # --- datasets, once for the city ---
    log("   OSM (one query for the city) ...")
    osm = osm_layers(osm_city(gpd.GeoSeries(area_poly.geometry, crs=CRS).to_crs("EPSG:4326").total_bounds,
                              os.path.join(out, "osm_core.json")))
    log("   " + ", ".join(f"{k} {len(v)}" for k, v in osm.items()))
    log("   Catastro buildings (whole city + 500 m, 500 m tiles; slow the first time, cached after) ...")
    bld_gpkg = os.path.join(out, "catastro_city.gpkg")                       # read the ~5,000 tiles only once
    try:
        bld = gpd.read_file(bld_gpkg, layer="buildings")
    except Exception:
        bld = catastro_tiles(rb, None, p2.CATASTRO_BU, "BU.Building", p2.CACHE)  # whole city (Ece, 27 Nov)
        try:
            bld[[c for c in bld.columns if bld[c].dtype != object or c == "geometry" or c.lower() in
             ("conditionofconstruction", "currentuse", "beginning", "gml_id", "localid")] +
            [c for c in bld.columns if any(k in c.lower() for k in ("condition", "currentuse", "beginning")) and bld[c].dtype == object]
            ].loc[:, lambda x: ~x.columns.duplicated()].to_file(bld_gpkg, layer="buildings", driver="GPKG")
        except Exception as e:
            log("      (could not save the city buildings file, next run reads the tiles again:", str(e)[:80], ")")
    cc, uc, yc = p2.first_col(bld, ["conditionofconstruction"]), p2.first_col(bld, ["currentuse"]), p2.first_col(bld, ["beginning"])
    log(f"   {len(bld)} buildings")
    log("   Catastro parcels ...")
    try:
        try:
            cp = gpd.read_file(os.path.join(out, "catastro_city.gpkg"), layer="parcels")
        except Exception:
            cp = catastro_tiles(rb, None, CATASTRO_CP, "CP.CadastralParcel", CP_CACHE)
            keep = [c for c in cp.columns if c == "geometry" or "reference" in c.lower() or c.lower() in ("localid", "gml_id")]
            try:
                cp[keep].to_file(os.path.join(out, "catastro_city.gpkg"), layer="parcels", driver="GPKG")
            except Exception as e:
                log("      (could not save the city parcels file:", str(e)[:80], ")")
        if len(cp):
            ref = next((c for c in cp.columns if "nationalcadastral" in c.lower()), None) or \
                  next((c for c in cp.columns if "reference" in c.lower() or c.lower() == "localid"), None)
            cp["cp_ref"] = cp[ref].astype(str) if ref else cp.index.astype(str)
            cp = cp.drop_duplicates("cp_ref").reset_index(drop=True)
        else:
            cp = None
        log(f"   {0 if cp is None else len(cp)} parcels")
    except Exception as e:
        cp = None; log("   parcels not available:", e)
    log("   MUC zoning ...")
    try:
        muc = muc_city(sb)
        log(f"   {0 if muc is None else len(muc)} MUC polygons")
    except Exception as e:
        muc = None; log("   MUC not available:", e)
    log("   Urban Atlas 2012 ...")
    ua = None
    if UA_FILE:
        ua = gpd.read_file(UA_FILE, layer=UA_LAYER, bbox=gpd.GeoSeries([shapely.box(*rb)], crs=CRS).to_crs(3035).iloc[0].bounds).to_crs(CRS)
        ua["code"] = ua["code_2012"].astype(str)
    grid = Grid(rb)
    bld_r = grid.burn(((g, 1) for g in bld.geometry if g is not None)) if len(bld) else None
    ua_codes = list(UA_GROUPS)
    ua_r = None
    if ua is not None:
        def gidx(c):
            for i, k in enumerate(ua_codes):
                if UA_GROUPS[k](c):
                    return i + 1
            return len(ua_codes) + 1
        ua_r = grid.burn(((g, gidx(c)) for g, c in zip(ua.geometry, ua["code"])))
    log("   geology (ICGC, one point per site) ...")
    gcache = load_json(os.path.join(out, "geology.json"), {}) or {}
    todo = [(r["site_key"], r.geometry.representative_point()) for _, r in s.iterrows()
            if not (gcache.get(r["site_key"]) or {}).get("code")]                # new or empty answers again
    with ThreadPoolExecutor(max_workers=4) as ex:
        for (sid, _), res in zip(todo, ex.map(lambda t: geology_at((t[1].x, t[1].y)), todo)):
            gcache[sid] = res
    save_json(gcache, os.path.join(out, "geology.json"))
    n_geo = sum(1 for v in gcache.values() if v.get("code"))
    log(f"   geology found for {n_geo} / {len(gcache)} sites")
    if n_geo == 0 and gcache:
        log("   ICGC answer for the first site:", next(iter(gcache.values())).get("raw") or next(iter(gcache.values())))
    lc_dir = ctx.get("landcover_dir") or os.path.join(ctx["out"], "p4d_landcover", "sites")
    sites_all = s[["site_key", "geometry"]].copy()
    parent = {d["site_id"]: d["detection"].get("parent_detection") for d in docs}
    tree_sites = shapely.STRtree(sites_all.geometry.values)
    bld_tree = shapely.STRtree(bld.geometry.values) if len(bld) else None

    letters = sorted({k for dd in docs for k in dd["visual"]["patch_mix"]})
    yards = osm["rail_yard"][osm["rail_yard"].geometry.area >= 10000]       # Ece: rail yard >= 1 ha
    rows = []
    for i, r in s.iterrows():
        sid, g = r["site_key"], r.geometry
        d = byid[sid]
        c = g.representative_point()
        c4326 = gpd.GeoSeries([c], crs=CRS).to_crs(4326).iloc[0]
        area, per = g.area, g.length
        shape_index = 0.25 * per / math.sqrt(area)
        rect = g.minimum_rotated_rectangle
        xs, ys = rect.exterior.coords.xy
        sides = sorted({round(math.hypot(xs[k + 1] - xs[k], ys[k + 1] - ys[k]), 2) for k in range(4)})
        elong = (sides[-1] / sides[0]) if sides and sides[0] > 0 else None
        parcel_shape = "linear" if elong and elong >= 4 else "regular" if shape_index <= 1.2 else "irregular"
        ring = g.buffer(RING_M).difference(g)

        # parcels (>= 50 % of the parcel inside the site)
        refs = []
        if cp is not None:
            cand = cp.iloc[cp.sindex.query(g, predicate="intersects")]
            for _, p in cand.iterrows():
                if p.geometry.area > 0 and p.geometry.intersection(g).area / p.geometry.area >= 0.5:
                    refs.append(p["cp_ref"])

        # connectivity + water
        conn = {"nearest_bus_stop_m": nearest_m(osm["bus_stop"], g),
                "nearest_rail_metro_m": nearest_m(osm["metro"], g),
                "nearest_main_road_m": nearest_m(osm["main_road"], g),
                "distance_to_centre_km": round(centre.distance(g) / 1000, 2),
                "nearest_local_services_m": nearest_m(osm["supermarket"], g, exclude_inside=True)}
        services = {k: d["context"].get(k, {}).get("within_400m") for k in
                    ("school", "health", "pharmacy", "park", "community", "food_shop", "playground", "market")}
        water_m = nearest_m(osm["water"], g)

        # ring shares
        ring_pct, built_pct = {}, None
        win, m = grid.window(ring)
        if bld_r is not None and m.any():
            built_pct = round(float(bld_r[win][m].mean()) * 100, 1)
        if ua_r is not None and m.any():
            vals = ua_r[win][m]
            ring_pct = {k: round(float((vals == j + 1).mean()) * 100, 1) for j, k in enumerate(ua_codes)}
            ring_pct["other"] = round(100 - sum(ring_pct.values()), 1)

        # location + urban network (rules Ece, 16 Nov)
        rel = conn["distance_to_centre_km"] / R_km
        if rel < 0.25:
            location = "centre"
        elif rel <= 0.75:
            location = "inner_city"
        else:
            location = "peri_urban" if ring_pct.get("green_open", 0) > 0 and ua is not None and \
                any(UA_GROUPS["green_open"](cd) and cd[0] in "23" for cd in ua.iloc[ua.sindex.query(g.buffer(RING_M), predicate="intersects")]["code"]) else "periphery"
        near_station = nearest_m(osm["train_above_ground"], g)
        near_yard = nearest_m(yards, g)
        if water_m is not None and water_m <= 100:
            urban_network = "waterfront"
        elif (near_station is not None and near_station <= 100) or (near_yard is not None and near_yard <= 100):
            urban_network = "transport_hub"
        elif built_pct is not None and built_pct < 20:
            urban_network = "isolated"
        else:
            urban_network = "embedded"
        res_a, ind_a = ring_pct.get("residential", 0), ring_pct.get("industrial_commercial", 0)
        res_of_built = res_a / (res_a + ind_a) if (res_a + ind_a) else 0
        context = "residential" if res_of_built >= 0.6 else "industrial" if res_of_built <= 0.4 else "mixed"
        sensitivity = "high" if res_a >= 30 else "low" if ind_a > res_a else "moderate"
        if not ring_pct:
            context = sensitivity = "unknown"

        # admin
        def admin_name(layer):
            if not len(layer):
                return None
            hit = layer[layer.geometry.contains(c)]
            n = hit.iloc[0]["name"] if len(hit) else None
            return n if isinstance(n, str) else None

        # parks
        parks = osm["park"]
        near_parks = parks[parks.geometry.distance(g) <= RING_M] if len(parks) else parks
        park_m = nearest_m(parks, g)

        # nearest other vacant site (other detections only)
        cand = sites_all.iloc[tree_sites.query(g.buffer(3000))]
        cand = cand[(cand["site_key"] != sid) & (cand["site_key"].map(parent) != parent.get(sid))]
        nv = int(round(float(cand.geometry.distance(g).min()))) if len(cand) else None

        # geology
        gu = gcache.get(sid, {})
        soil = soil_from(gu.get("description"))

        # zoning
        zoning = None
        zshares = {}
        if muc is not None:
            zm = muc.iloc[muc.sindex.query(g, predicate="intersects")]
            if len(zm):
                zi = zm.assign(geometry=zm.geometry.intersection(g)).dissolve(by=["code", "desc"], dropna=False)
                za = zi.geometry.area.sort_values(ascending=False)                 # union per code: no double counting
                parts = [{"code": cd, "description": ds, "share": round(float(a / area), 3)} for (cd, ds), a in za.items() if a / area >= 0.01]
                zoning = {"plan": "MUC (Diputacio de Barcelona service)", "qualifications": parts}
                for (cd, ds), a in za.items():
                    k = muc_group(cd)
                    zshares[k] = zshares.get(k, 0) + float(a / area)

        # objects: Catastro buildings + OSM structures on the site
        objs, n_bad, b_area = [], 0, 0.0
        if bld_tree is not None:
            for j in bld_tree.query(g, predicate="intersects"):
                b = bld.iloc[j]
                a_in = b.geometry.intersection(g).area
                if a_in < 5:
                    continue
                b_area += a_in
                cond = str(val(b.get(cc)) or "") if cc else ""
                n_bad += cond.lower() in ("declined", "ruin")
                if len(objs) < 20:
                    objs.append({"name": "building", "object_class": "building", "footprint_m2": round(a_in),
                                 "year": str(val(b.get(yc)) or "")[:4] or None if yc else None,
                                 "condition": cond or None, "current_use": str(val(b.get(uc)) or "") or None if uc else None,
                                 "source": "Catastro INSPIRE BU", "provenance": "source_documented"})
        n_bld = sum(1 for j in (bld_tree.query(g, predicate="intersects") if bld_tree is not None else [])
                    if bld.iloc[j].geometry.intersection(g).area >= 5)
        st = osm["structure"]
        st_in = st[st.geometry.intersects(g)] if len(st) else st
        rl = osm["rail_line"]
        rl_in = rl[rl.geometry.intersects(g)] if len(rl) else rl
        for _, o in pd.concat([st_in, rl_in]).iterrows():
            objs.append({"name": o["tag"], "object_class": "infrastructure_element" if str(o["tag"]).startswith("railway") else "machinery_equipment",
                         "label": o["name"] if isinstance(o["name"], str) else None, "source": "OpenStreetMap", "provenance": "source_documented"})

        lc = load_json(os.path.join(lc_dir, sid + ".json"))
        veg = lc.get("vegetated_pct") if lc else None
        trees = lc["land_cover_pct"]["trees_shrubs"] if lc else None
        if lc is None:
            succession = None
        elif veg < 10:
            succession = "unknown"
        else:
            tf = trees / veg if veg else 0
            succession = "shrub" if tf >= 0.2 else "grassland"     # young_woodland needs vegetation height (pending)

        core = {
            "template": "core_template.json v0.1", "created": now(),
            "case": {"site_id": sid, "parent_detection": parent.get(sid),
                     "coordinates": {"lat": round(c4326.y, 6), "lon": round(c4326.x, 6)},
                     "admin": {"city": ctx["place"], "district": admin_name(osm["district"]), "barri": admin_name(osm["barri"])},
                     "year_built": min([o["year"] for o in objs if o.get("year") and o["year"].isdigit()], default=None),
                     "cluster": None},
            "site": {"area_m2": round(area), "perimeter_m": round(per), "shape_index": round(shape_index, 3),
                     "parcel_shape": parcel_shape, "elongation": round(elong, 2) if elong else None,
                     "cadastral_ref": refs, "n_parcels": len(refs) if cp is not None else None,
                     "mean_slope_deg": None, "slope": None,
                     "geology": {"soil_type": soil, "permeability": PERM[soil], "unit": gu.get("code"),
                                 "description": (gu.get("description") or "")[:200] or None},
                     "water_proximity_m": water_m, "flood_risk": None,
                     "location": location, "location_ratio": round(rel, 2), "urban_network": urban_network,
                     "connectivity": conn, "services_400m": services},
            "objects": objs,
            "current_conditions": {
                "land_cover_pct": lc["land_cover_pct"] if lc else None,
                "vegetation": {"present": (veg or 0) > 0 if lc else None, "ndvi_mean": lc.get("ndvi_mean") if lc else None,
                               "vegetated_pct": veg, "tree_canopy_cover_pct": trees, "vegetation_height_m": None},
                "succession_stage": succession,
                "visual_patch_mix": d["visual"]["patch_mix"],
                "zoning": zoning,
                "surrounding_context": context, "neighbour_sensitivity": sensitivity,
                "ring_landuse_pct": ring_pct or None, "surrounding_built_up_pct": built_pct,
                "nearby_green_spaces": {"names": sorted({n for n in near_parks["name"] if isinstance(n, str) and n})[:15] if len(near_parks) else [],
                                        "nearest_distance_m": park_m,
                                        "green_share_pct": ring_pct.get("green_open"), "buffer_m": RING_M},
                "nearest_other_vacant_site_m": nv,
                "detection_evidence": "see the detection block of this site JSON",
                "not_available_yet": ["years_vacant", "cause_of_vacancy", "status", "contamination", "previous_use_risk",
                                      "site_layout", "enclosure", "surface_substrate", "infrastructure", "maintenance",
                                      "terrain_vague", "human_traces", "heritage_value", "access", "ownership",
                                      "reuse_cost", "response_to_vacancy", "planning_status", "surroundings (padro)",
                                      "mean_slope_deg", "vegetation_height_m", "flood_risk"]},
            "provenance": {
                "site": "source_documented: site polygon; Catastro CP; ICGC geology 1:50,000 (1 point); OSM (Overpass); rules Ece 16 Nov 2026",
                "objects": "source_documented: Catastro INSPIRE BU, OSM man_made / historic / power / railway",
                "current_conditions": "land cover ai_detected (mat6, image only); ring shares: Urban Atlas 2012 and Catastro at 5 m, 500 m ring; MUC service; DINOv2 patch mix",
                "evidence_status": "provisional"},
        }
        core = clean(core)
        d["core"] = core
        save_json(core, os.path.join(out, "core", sid + ".json"))

        f = {"site_id": sid, "clustered": bool(area >= CORE_MIN_AREA and lc is not None),
             "form__log_area": math.log(area), "form__shape_index": shape_index,
             "form__log_parcels": math.log1p(len(refs)) if cp is not None else None}
        for k, v in (lc["land_cover_pct"].items() if lc else []):
            f[f"ground__lc_{k}"] = v
        f["ground__ndvi"] = lc.get("ndvi_mean") if lc else None
        for k in letters:                                                    # a letter not in the mix = 0 %
            f[f"ground__vis_{k}"] = math.sqrt(d["visual"]["patch_mix"].get(k, 0.0))
        for sname in ("sand", "gravel", "silt", "clay", "rock", "made_ground"):
            f[f"ground__soil_{sname}"] = float(soil == sname)
        for k, v in conn.items():
            f[f"conn__log_{k}"] = math.log1p(v) if v is not None else None
        f["conn__log_water_m"] = math.log1p(water_m) if water_m is not None else None
        for k, v in services.items():
            f[f"conn__log_services_{k}"] = math.log1p(v) if v is not None else None
        for k in ua_codes:
            f[f"ring__ua_{k}"] = ring_pct.get(k)
        f["ring__built_up_pct"] = built_pct
        f["ring__green_share"] = ring_pct.get("green_open")
        f["ring__log_park_m"] = math.log1p(park_m) if park_m is not None else None
        f["ring__log_nearest_vacant_m"] = math.log1p(nv) if nv is not None else None
        if muc is not None:
            for name, _ in MUC_GROUPS + [("other", "")]:
                f[f"zoning__{name}"] = zshares.get(name, 0.0)
        f["objects__building_share"] = b_area / area * 100
        f["objects__log_n_buildings"] = math.log1p(n_bld)
        f["objects__declined_or_ruin_share"] = n_bad / n_bld if n_bld else 0.0
        f["objects__log_n_structures"] = math.log1p(len(st_in) + len(rl_in))
        rows.append(f)
        if (i + 1) % 200 == 0:
            log(f"   {i + 1} / {len(s)} sites")

    save_json(docs, ctx["site_docs"])
    for d in docs:
        if "core" in d:
            save_json(d, os.path.join(ctx["out"], "p4_json", "sites", d["site_id"] + ".json"))
    feat = pd.DataFrame(rows)
    feat.to_csv(os.path.join(out, "core_features.csv"), index=False, encoding="utf-8-sig")
    fc = feat[feat["clustered"]]
    filled = {c: round(float(fc[c].notna().mean()) * 100) for c in feat.columns if "__" in c}
    summ = {"n_sites": len(feat), "n_clustered": int(feat["clustered"].sum()), "min_area_clustered_m2": CORE_MIN_AREA,
            "features_filled_pct": filled, "datasets": {"osm": {k: len(v) for k, v in osm.items()},
            "catastro_buildings": len(bld), "catastro_parcels": None if cp is None else len(cp),
            "muc_polygons": None if muc is None else len(muc), "urban_atlas": None if ua is None else len(ua)}}
    save_json(summ, os.path.join(out, "summary.json"))
    low = [c for c, p in filled.items() if p < 90]
    log(f"   core JSONs: {len(feat)} sites, {summ['n_clustered']} to cluster (>= {CORE_MIN_AREA} m2 with land cover)")
    if low:
        log("   features filled for < 90 % of the clustered sites:", low)
    ctx["core_features"] = os.path.join(out, "core_features.csv")
