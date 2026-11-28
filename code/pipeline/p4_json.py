# p4_json.py - one JSON per site
# Blocks: detection evidence (step 2) · visual reading (step 3 group + patch mix) · context (OSM services nearby)
#         zoning (MUC, if the file is in C:\gis\inputs\muc\) · template (from the site group, cluster_templates.json)
# Every value carries its source; empty blocks say what is missing, so the website can show the gaps.
import os, glob
import numpy as np
from common import INPUTS, CRS, overpass, log, save_json, load_json, now

CONTEXT = {                      # name: (Overpass filter, counted within RADIUS_M)
    "metro":       '["railway"="station"]["station"="subway"]',
    "train":       '["railway"="station"]["station"!="subway"]',
    "bus_stop":    '["highway"="bus_stop"]',
    "pharmacy":    '["amenity"="pharmacy"]',
    "school":      '["amenity"~"^(school|kindergarten)$"]',
    "health":      '["amenity"~"^(clinic|hospital|doctors)$"]',
    "food_shop":   '["shop"~"^(supermarket|convenience|greengrocer)$"]',
    "park":        '["leisure"~"^(park|garden)$"]',
    "playground":  '["leisure"="playground"]',
    "market":      '["amenity"="marketplace"]',
    "community":   '["amenity"~"^(community_centre|library|social_centre)$"]',
}
RADIUS_M = 400
MUC_DIR = os.path.join(INPUTS, "muc")


def context_points(area_4326, cache):
    import geopandas as gpd
    from shapely.geometry import Point
    data = load_json(cache)
    if data is None:
        w, s, e, n = area_4326.total_bounds
        bb = f"{s - 0.01},{w - 0.01},{n + 0.01},{e + 0.01}"
        q = "[out:json][timeout:180];(" + "".join(
            f"node{f}({bb});way{f}({bb});" for f in CONTEXT.values()) + ");out center tags;"
        data = overpass(q)
        save_json(data, cache)
    rows = []
    for el in data.get("elements", []):
        lat, lon = (el.get("lat"), el.get("lon")) if el["type"] == "node" else \
                   (el.get("center", {}).get("lat"), el.get("center", {}).get("lon"))
        if lat is None:
            continue
        t = el.get("tags", {})
        for name, f in CONTEXT.items():
            if matches(t, f):
                rows.append({"kind": name, "name": t.get("name"), "geometry": Point(lon, lat)})
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326").to_crs(CRS)


def matches(tags, f):
    import re
    for key, op, val in re.findall(r'\["([^"]+)"(=|!=|~)"([^"]*)"\]', f):
        v = tags.get(key)
        if op == "=" and v != val: return False
        if op == "!=" and v == val: return False
        if op == "~" and (v is None or not re.match(val, v)): return False
    return True


def muc_layer(bounds):
    import geopandas as gpd
    files = glob.glob(os.path.join(MUC_DIR, "**", "*.shp"), recursive=True) + \
            glob.glob(os.path.join(MUC_DIR, "**", "*.gpkg"), recursive=True)
    files = [f for f in files if "qualif" in os.path.basename(f).lower()] or files
    if not files:
        return None, None
    m = gpd.read_file(files[0], bbox=tuple(bounds)).to_crs(CRS)
    col = next((c for c in m.columns if "qual" in c.lower() and "desc" not in c.lower()), None) or \
          next((c for c in m.columns if c.lower().startswith("codi")), None)
    desc = next((c for c in m.columns if "desc" in c.lower() or "nom" in c.lower()), None)
    return m, (col, desc, os.path.basename(files[0]))


def val(x):
    if x is None: return None
    try:
        if isinstance(x, (float, np.floating)) and np.isnan(x): return None
    except Exception:
        pass
    return x.item() if hasattr(x, "item") else x


def mix_shares(r, cols):
    """Patch-type mix as shares 0-1 (step 3 writes percentages)."""
    v = {c[3:]: float(r[c]) for c in cols if val(r[c])}
    tot = sum(v.values())
    scale = 100.0 if tot > 1.5 else 1.0
    return {k: round(x / scale, 3) for k, x in v.items()}


def run(ctx):
    import geopandas as gpd
    out = os.path.join(ctx["out"], "p4_json")
    os.makedirs(os.path.join(out, "sites"), exist_ok=True)
    s = gpd.read_file(ctx["classified"], layer="sites").to_crs(CRS)
    area = gpd.read_file(ctx["detected"], layer="area")
    log(f"   {len(s)} sites; context from OpenStreetMap ...")
    pts = context_points(area.to_crs("EPSG:4326"), os.path.join(out, "osm_context.json"))
    log(f"   {len(pts)} service points")
    muc, muc_cols = muc_layer(s.total_bounds)
    if muc is None:
        log("   MUC zoning not found in", MUC_DIR, "- zoning block left empty")

    groups = sorted(g for g in s["site_group"].dropna().unique() if g)
    tpl_path = os.path.join(ctx["out"], "cluster_templates.json")
    tpl = load_json(tpl_path, {}) or {}
    for g in groups:
        tpl.setdefault(g, {"template": "unassigned", "note": "set after looking at p3_classify/patch_types.png"})
    save_json(tpl, tpl_path)

    pt_cols = sorted(c for c in s.columns if c.startswith("pt_"))
    feats, ids = [], []
    for k, r in s.iterrows():
        sid = str(r.get("site_id") or r["uid"])
        if sid in ids:
            sid = r["uid"]
        ids.append(sid)
        g = r.geometry
        c = g.representative_point()
        near = {}
        for kind in CONTEXT:
            sub = pts[pts["kind"] == kind]
            if len(sub):
                d = sub.distance(c)
                near[kind] = {"nearest_m": int(d.min()), f"within_{RADIUS_M}m": int((d <= RADIUS_M).sum())}
            else:
                near[kind] = {"nearest_m": None, f"within_{RADIUS_M}m": 0}
        zoning = None
        if muc is not None and muc_cols[0]:
            inter = muc[muc.intersects(g)]
            if len(inter):
                inter = inter.assign(_a=inter.geometry.intersection(g).area).sort_values("_a", ascending=False)
                top = inter.iloc[0]
                zoning = {"qualification": val(top[muc_cols[0]]),
                          "description": val(top[muc_cols[1]]) if muc_cols[1] else None,
                          "share_of_site": round(float(top["_a"] / g.area), 2), "source": "MUC " + muc_cols[2]}
        grp = r.get("site_group") or None
        doc = {
            "site_id": sid, "place": ctx["place"], "created": now(),
            "geometry": {"area_m2": round(g.area), "perimeter_m": round(g.length),
                         "compactness": round(4 * np.pi * g.area / g.length ** 2, 2),
                         "centre_25831": [round(c.x), round(c.y)]},
            "detection": {
                "model_probability": val(r.get("ev_model_probability")),
                "possible_empty_building": bool(val(r.get("flag_possible_empty_building"))),
                "osm_active_share": val(r.get("ev_osm_active_share")),
                "building_share_catastro": val(r.get("ev_building_share")),
                "urban_atlas_unused_share": val(r.get("ev_urban_atlas_unused_share")),
                "surface_temperature_c": val(r.get("ev_surface_temperature")),
                "surface_temperature_vs_city_c": val(r.get("ev_surface_temperature_anomaly")),
                "surface_temperature_vs_surroundings_c": val(r.get("ev_surface_temperature_local")),
                "model_probability_of_whole_detection": val(r.get("ev_model_probability_parent")),
                "activity": None,
                "parent_detection": val(r.get("parent_id")), "osm_side": val(r.get("osm_side")),
                "source": "p1 SegFormer (uvl_bcn, all detections) + p2 layers (OSM, Catastro, Urban Atlas) + p2b Landsat surface temperature; activity not yet added"},
            "cadastre": {"n_buildings": val(r.get("cad_n_buildings")), "condition": val(r.get("cad_condition")),
                         "current_use": val(r.get("cad_current_use")), "years": val(r.get("cad_years")),
                         "source": "Catastro INSPIRE buildings (WFS)"},
            "visual": {"site_group": grp, "in_between": bool(val(r.get("in_between")) == 1),
                       "silhouette": val(r.get("site_silhouette")), "mixing": val(r.get("mixing")),
                       "patch_mix": mix_shares(r, pt_cols),
                       "source": "p3 DINOv2 patch types + K-Means (unsupervised)"},
            "context": {"radius_m": RADIUS_M, **near, "source": "OpenStreetMap (Overpass)"},
            "zoning": zoning or {"qualification": None, "note": "MUC file not added yet" if muc is None else "no MUC polygon"},
            "template": {"assigned": tpl.get(grp, {}).get("template", "unassigned") if grp else "unassigned",
                         "rule": "from the site group (cluster_templates.json)"},
        }
        save_json(doc, os.path.join(out, "sites", sid + ".json"))
        feats.append(doc)
    s["site_key"] = ids
    s.to_file(os.path.join(out, "sites_json.gpkg"), layer="sites", driver="GPKG")
    save_json(feats, os.path.join(out, "all_sites.json"))
    ctx["site_docs"] = os.path.join(out, "all_sites.json")
    ctx["sites_json_gpkg"] = os.path.join(out, "sites_json.gpkg")
    log(f"   {len(feats)} site JSONs in {os.path.join(out, 'sites')}")
    log(f"   site groups -> templates: edit {tpl_path} and re-run --from p4")
