# p6_web.py - website prototype: every layer on the map, filters set by the user, site cards
# Writes C:\gis\auto\pipeline_<place>\p6_web\ (index.html + data.js + img\). Open index.html in Chrome or Edge.
import os, json, shutil
from common import PIPE_DIR, PLANNED_LAYERS, log, load_json, now


def layer_geojson(gpkg, layer, keep=(), tol=1.0):
    import geopandas as gpd
    try:
        g = gpd.read_file(gpkg, layer=layer)
    except Exception:
        return {"type": "FeatureCollection", "features": []}
    if len(g) == 0:
        return {"type": "FeatureCollection", "features": []}
    g["geometry"] = g.geometry.simplify(tol)
    g = g[[c for c in keep if c in g.columns] + ["geometry"]].to_crs("EPSG:4326")
    return json.loads(g.to_json(drop_id=True))


def run(ctx):
    import geopandas as gpd
    from shapely.geometry import mapping
    out = os.path.join(ctx["out"], "p6_web")
    os.makedirs(os.path.join(out, "img"), exist_ok=True)
    docs = {d["site_id"]: d for d in load_json(ctx["site_docs"])}
    s = gpd.read_file(ctx["sites_json_gpkg"], layer="sites").to_crs("EPSG:4326")
    s["geometry"] = s.geometry.simplify(0.000005)
    # validation sample (Ece's checks), matched by location so it survives re-runs
    from common import INPUTS, CRS
    vpath = os.path.join(INPUTS, f"validation_{ctx['slug']}.gpkg")
    n_checked = 0
    if os.path.exists(vpath):
        v = gpd.read_file(vpath, layer="sample").to_crs(CRS)
        v = v[v["truth"].fillna("").isin(["vacant", "not_vacant", "unsure"])]
        s25 = gpd.read_file(ctx["sites_json_gpkg"], layer="sites").to_crs(CRS)
        for _, r in v.iterrows():
            hit = s25[s25.contains(r.geometry.representative_point())]
            if len(hit) and hit.iloc[0]["site_key"] in docs:
                docs[hit.iloc[0]["site_key"]]["validation"] = {"truth": r["truth"], "notes": r.get("notes") or ""}
                n_checked += 1
        log(f"   validation: {n_checked} checked sites matched")
    feats = [{"type": "Feature", "geometry": mapping(r.geometry), "properties": {"doc": docs[r["site_key"]]}}
             for _, r in s.iterrows() if r["site_key"] in docs]
    area = gpd.read_file(ctx["detected"], layer="area").to_crs("EPSG:4326")
    lay = ctx["layers"]
    layers = {
        "osm_active": layer_geojson(lay, "osm_active", tol=1.5),
        "catastro_buildings": layer_geojson(lay, "catastro_buildings", keep=("site_id", "condition", "current_use", "year")),
        "urban_atlas_unused": layer_geojson(lay, "urban_atlas_unused"),
    }
    heat = load_json(ctx.get("heat", ""), None)
    if heat and os.path.exists(ctx.get("heat_png", "")):
        shutil.copy(ctx["heat_png"], os.path.join(out, "img", "lst.png")); heat["png"] = "img/lst.png"
    img = {}
    for key, name in [("patch", "patch_types.png"), ("umap", "umap_sites.png")]:
        src = os.path.join(ctx.get("classify_dir", ""), name)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(out, "img", name)); img[key] = "img/" + name
    data = {"place": ctx["place"], "created": now(), "planned": PLANNED_LAYERS,
            "groups": sorted({d["visual"]["site_group"] for d in docs.values() if d["visual"]["site_group"]}),
            "combined": load_json(ctx.get("combined", ""), {}) or {},
            "img": img, "area": json.loads(area.to_json()), "layers": layers, "heat": heat,
            "sites": {"type": "FeatureCollection", "features": feats}}
    with open(os.path.join(out, "data.js"), "w", encoding="utf-8") as fh:
        fh.write("window.PIPE = " + json.dumps(data, ensure_ascii=False, default=str) + ";\n")
    shutil.copy(os.path.join(PIPE_DIR, "web_template.html"), os.path.join(out, "index.html"))
    log(f"   website: {os.path.join(out, 'index.html')} ({os.path.getsize(os.path.join(out, 'data.js')) / 1e6:.1f} MB data)")
    ctx["web"] = os.path.join(out, "index.html")
