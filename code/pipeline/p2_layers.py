# p2_layers.py - evidence layers for every AI detection (nothing is removed, nothing is scored)
# Base: ALL detections of step 1 before any filter (layer sites_before_filter): vacant probability >= 0.5, >= 1000 m2.
# Each detection is SPLIT along the OSM active-use boundaries (Ece, 26 Nov): the part inside an active use and the part
# outside become separate sites, both kept (inside parts may be underused land). Only slivers < MIN_PIECE_M2 are dropped.
# Layers, each saved as its own map layer and as a value per site:
#   OSM active uses      (parks, pitches, beaches, squares, roads/rail buffers ...)  -> share of the site
#   Catastro buildings   (INSPIRE WFS, with condition / current use / year)            -> share of the site + flag
#   Urban Atlas 2012     class 13400 "land without current use"                        -> share of the site (confirmation)
# Planned: surface temperature, activity. Filtering happens on the website, with values the user sets.
import os, hashlib, importlib.util
import numpy as np
from common import INPUTS, CRS, SCRIPT_DIR, PLANNED_LAYERS, http_get, log, save_json

CATASTRO_BU = "https://ovc.catastro.meh.es/INSPIRE/wfsBU.aspx"
CACHE = os.path.join(INPUTS, "cache", "catastro_bu")
UA_FILE = os.path.join(INPUTS, "ua2012_13400_25831.gpkg")
TILE_M = 500
MIN_PIECE_M2 = 200              # pieces left by the split smaller than this are slivers (road edges), not sites
MIN_WIDTH_M = 10                # parts of a piece narrower than this (strips along the cut edge, sidewalks) are trimmed off
MIN_KEPT_SHARE = 0.5            # a piece that loses more than half its area to that trim is a leftover strip: dropped
# both set from Ece's 100 labelled sites (27 Nov): 10 m / 0.5 drops 19 of 53 not_vacant and 4 of 45 vacant
EMPTY_BUILDING_SHARE = 0.5      # Ece, 26 Nov: a site mostly covered by buildings is kept and marked "possible empty building"


def catastro_buildings(bounds):
    """Building footprints (Catastro INSPIRE) in a bbox, as a GeoDataFrame in EPSG:25831."""
    import geopandas as gpd, pandas as pd
    os.makedirs(CACHE, exist_ok=True)
    x0, y0, x1, y1 = bounds
    parts = []
    for tx in np.arange(x0, x1, TILE_M):
        for ty in np.arange(y0, y1, TILE_M):
            bb = (tx, ty, min(tx + TILE_M, x1), min(ty + TILE_M, y1))
            key = hashlib.md5(("%.0f,%.0f,%.0f,%.0f" % bb).encode()).hexdigest()[:12]
            path = os.path.join(CACHE, key + ".gml")
            if not os.path.exists(path):
                data = http_get(CATASTRO_BU, params={
                    "service": "wfs", "version": "2.0.0", "request": "getfeature", "typenames": "BU.Building",
                    "srsname": "EPSG::25831", "bbox": "%.0f,%.0f,%.0f,%.0f" % bb}, binary=True)
                with open(path, "wb") as fh:
                    fh.write(data)
            with open(path, "rb") as fh:
                head = fh.read(4000)
            if b"member" not in head and b"Building" not in head:
                continue
            try:
                g = gpd.read_file(path)
            except Exception:
                continue
            if len(g) == 0 or g.geometry.isna().all():
                continue
            if g.crs is None:
                g = g.set_crs(CRS)
            g = g.to_crs(CRS)
            gx0, gy0, _, _ = g.total_bounds
            if gx0 > 1e6 and gy0 < 1e6:            # axis order came back swapped
                from shapely.ops import transform
                g["geometry"] = g.geometry.apply(lambda s: transform(lambda x, y, z=None: (y, x), s))
            parts.append(g)
    if not parts:
        return gpd.GeoDataFrame(geometry=[], crs=CRS)
    b = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs=CRS)
    return b[b.geometry.notna() & b.geometry.is_valid]


def first_col(df, names):
    for n in names:
        for c in df.columns:
            if n in c.lower():
                return c
    return None


def osm_active(area):
    """Same OSM active-use query as step 1 (site_detection/uvl_bcn.py), so both use one definition."""
    path = os.path.join(SCRIPT_DIR, "site_detection", "uvl_bcn.py")
    spec = importlib.util.spec_from_file_location("uvl_bcn", path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m.osm_active_use(area)


def share(geom, union):
    if union is None or union.is_empty:
        return 0.0
    return round(float(geom.intersection(union).area / geom.area), 3)


def run(ctx):
    import geopandas as gpd, pandas as pd
    from shapely.geometry import box
    out = os.path.join(ctx["out"], "p2_layers")
    os.makedirs(out, exist_ok=True)
    gpkg = os.path.join(out, "sites_layers.gpkg")
    sites = gpd.read_file(ctx["detected"], layer="sites_before_filter").to_crs(CRS)
    sites = sites[sites.geometry.notna() & ~sites.geometry.is_empty].reset_index(drop=True)
    sites["geometry"] = sites.geometry.buffer(0)
    area = gpd.read_file(ctx["detected"], layer="area").to_crs(CRS)
    log(f"   {len(sites)} AI detections (all, before any filter)")
    sites["ev_model_probability"] = sites["score"].astype(float)

    # --- OSM active uses ---
    cache = os.path.join(out, "osm_active.gpkg")
    if os.path.exists(cache):
        act = gpd.read_file(cache)
    else:
        act = osm_active(area)
        act = act if act is not None else gpd.GeoDataFrame(geometry=[], crs=CRS)
        act.to_file(cache, driver="GPKG")
    act_u = act.geometry.union_all() if len(act) else None
    near = sites.geometry.buffer(30).union_all()
    if act_u is not None:
        rows = []
        for _, s in sites.iterrows():
            parts = [("outside", s.geometry.difference(act_u)), ("inside", s.geometry.intersection(act_u))]
            n = 0
            for side, geom in parts:
                for p in getattr(geom, "geoms", [geom]):
                    if p.is_empty or p.geom_type not in ("Polygon", "MultiPolygon") or p.area < MIN_PIECE_M2:
                        continue
                    if MIN_WIDTH_M:   # opening: cut off strips narrower than MIN_WIDTH_M; drop leftover strips
                        q = p.buffer(-MIN_WIDTH_M / 2).buffer(MIN_WIDTH_M / 2).intersection(p)
                        if q.is_empty or q.area < MIN_KEPT_SHARE * p.area or q.area < MIN_PIECE_M2:
                            continue
                        polys = [g for g in getattr(q, "geoms", [q]) if g.geom_type == "Polygon"]
                        if not polys:
                            continue
                        p = max(polys, key=lambda g: g.area)
                    n += 1
                    r = s.copy(); r["geometry"] = p; r["parent_id"] = s["site_id"]
                    r["site_id"] = f"{s['site_id']}-{n}"; r["osm_side"] = f"{side} OSM active use"
                    r["area_m2"] = round(p.area)
                    rows.append(r)
        sites = gpd.GeoDataFrame(rows, geometry="geometry", crs=CRS).reset_index(drop=True)
        log(f"   split along OSM active uses: {len(sites)} pieces "
            f"({(sites['osm_side'] == 'inside OSM active use').sum()} inside, {(sites['osm_side'] == 'outside OSM active use').sum()} outside)")
    sites["ev_osm_active_share"] = [share(g, act_u) for g in sites.geometry]

    # --- AI probability of each piece (not of the whole detection), from step 1's probability raster ---
    sites["ev_model_probability_parent"] = sites["ev_model_probability"]
    prob_tif = os.path.join(os.path.dirname(ctx["detected"]), "prob.tif")
    if os.path.exists(prob_tif):
        import rasterio
        from rasterio.mask import mask as rmask
        with rasterio.open(prob_tif) as ds:
            vals = []
            for g in sites.geometry:
                try:
                    a, _ = rmask(ds, [g], crop=True, filled=False)
                    v = a.compressed()
                    vals.append(round(float(v.mean()) / 250, 3) if v.size else np.nan)
                except ValueError:
                    vals.append(np.nan)
        sites["ev_model_probability"] = vals
        log("   AI probability per piece from prob.tif")
    else:
        log("   prob.tif not found (detection made before 27 Nov): pieces keep the probability of their detection."
            "  Re-run with --fresh to get per-piece values.")
    act_near = gpd.GeoDataFrame(geometry=[act_u.intersection(near)] if act_u is not None else [], crs=CRS)
    act_near = act_near.explode(index_parts=False)
    act_near.to_file(gpkg, layer="osm_active", driver="GPKG")

    # --- Urban Atlas 2012, class 13400 ---
    frame = gpd.GeoDataFrame(geometry=[box(*sites.total_bounds)], crs=CRS)
    ua = gpd.read_file(UA_FILE, bbox=frame).to_crs(CRS) if os.path.exists(UA_FILE) else gpd.GeoDataFrame(geometry=[], crs=CRS)
    log(f"   Urban Atlas 13400 polygons in the area: {len(ua)}")
    ua_u = ua.geometry.union_all() if len(ua) else None
    sites["ev_urban_atlas_unused_share"] = [share(g, ua_u) for g in sites.geometry]
    ua[["geometry"]].to_file(gpkg, layer="urban_atlas_unused", driver="GPKG")

    # --- Catastro buildings ---
    log("   Catastro buildings (cached after the first run) ...")
    sh, n_b, cond, use, year, blds = [], [], [], [], [], []
    for k, s in sites.iterrows():
        try:
            b = catastro_buildings(s.geometry.buffer(5).bounds)
        except Exception as e:
            log(f"      {s['site_id']}: Catastro failed ({e})"); b = None
        if b is None:
            sh.append(np.nan); n_b.append(np.nan); cond.append(None); use.append(None); year.append(None); continue
        inside = b[b.intersects(s.geometry)] if len(b) else b
        cover = inside.geometry.intersection(s.geometry).area.sum() / s.geometry.area if len(inside) else 0.0
        sh.append(round(min(float(cover), 1.0), 3)); n_b.append(int(len(inside)))
        cc, uc, yc = first_col(b, ["conditionofconstruction"]), first_col(b, ["currentuse"]), first_col(b, ["beginning"])
        cond.append("; ".join(sorted({str(v) for v in inside[cc].dropna()})) if cc and len(inside) else None)
        use.append("; ".join(sorted({str(v) for v in inside[uc].dropna()})) if uc and len(inside) else None)
        year.append("; ".join(sorted({str(v)[:4] for v in inside[yc].dropna()})) if yc and len(inside) else None)
        if len(inside):
            blds.append(gpd.GeoDataFrame({"site_id": s["site_id"],
                                          "condition": inside[cc].astype(str).values if cc else None,
                                          "current_use": inside[uc].astype(str).values if uc else None,
                                          "year": inside[yc].astype(str).str[:4].values if yc else None},
                                         geometry=inside.geometry.values, crs=CRS))
        if (k + 1) % 50 == 0:
            log(f"      {k + 1}/{len(sites)}")
    sites["ev_building_share"] = sh
    sites["cad_n_buildings"] = n_b
    sites["cad_condition"] = cond
    sites["cad_current_use"] = use
    sites["cad_years"] = year
    sites["flag_possible_empty_building"] = [bool(v > EMPTY_BUILDING_SHARE) if v == v else False for v in sh]
    if blds:
        bl = gpd.GeoDataFrame(pd.concat(blds, ignore_index=True), geometry="geometry", crs=CRS)
        bl = bl[~bl.geometry.apply(lambda g: g.wkb).duplicated()]
        bl.to_file(gpkg, layer="catastro_buildings", driver="GPKG")
    for p in PLANNED_LAYERS:
        sites["ev_" + p] = np.nan
    sites["label"] = "vacant"
    sites.to_file(gpkg, layer="sites", driver="GPKG")
    sites.drop(columns="geometry").to_csv(os.path.join(out, "sites_layers.csv"), index=False, encoding="utf-8-sig")
    summ = {"n_sites_after_split": len(sites), "min_piece_m2": MIN_PIECE_M2, "min_width_m": MIN_WIDTH_M, "min_kept_share": MIN_KEPT_SHARE,
            "osm_active_share > 0.5": int((sites["ev_osm_active_share"] > 0.5).sum()),
            "possible empty buildings": int(sites["flag_possible_empty_building"].sum()),
            "urban_atlas_unused_share > 0.3": int((sites["ev_urban_atlas_unused_share"] > 0.3).sum()),
            "planned_layers": PLANNED_LAYERS, "rule_possible_empty_building": f"building share > {EMPTY_BUILDING_SHARE}"}
    save_json(summ, os.path.join(out, "summary.json"))
    log("   ", summ)
    ctx["layers"] = gpkg
