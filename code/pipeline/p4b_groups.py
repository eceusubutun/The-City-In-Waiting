# p4b_groups.py - site clusters from the core JSONs (v0.2, 27 Nov 2026; v0.1 kept in archive/pipeline/p4b_groups_v1.py)
# Input: p4c_core\core_features.csv = the fields marked cluster = yes in core_template.json, for every site.
# Only sites >= 1,000 m2 with land cover are clustered (the website's default filter); smaller ones get no group.
# 1. fields missing for many sites or constant are left out (so clusters do not form around missing data)
# 2. of two fields that say the same thing (|r| > MAX_R) one is left out
# 3. z-scores; every block (form, ground, connectivity, ring, zoning, objects) gets the same total weight
# 4. UMAP (10 dimensions) + HDBSCAN: dense islands of similar sites, any size; sites that fit none = outliers;
#    min_cluster_size chosen by stability across UMAP seeds (adjusted Rand index; > 0.75 = stable, Hennig 2007).
#    (v0.2-0.3 used K-Means; removed 27 Nov, Ece: it missed the islands seen in the UMAP view; cluster() kept unused)
# 5. every cluster is described by the fields that set it apart (mean z-score), for the cluster JSON extensions
import os
import numpy as np
from common import INPUTS, CRS, log, save_json, load_json

K_RANGE = range(3, 11)
IN_BETWEEN = 0.1
MIN_FILLED = 0.8
MAX_R = 0.9
N_STAB, STAB_FRAC = 20, 0.8
# two readings of the same sites (27 Nov): "all" = every block; "site_only" = what the site itself is (form, ground,
# objects, zoning), without where it is (connectivity, 500 m ring). Location then stays a filter / description.
SITE_BLOCKS = ["form", "ground", "objects", "zoning"]      # Ece, 27 Nov: clusters by the site itself, not by location
SUB_K = range(2, 5)                                         # level 2: each main cluster split again by its own data
SUB_MIN_SITES = 60
# names of the DINOv2 patch types (p3_classify/patch_types.png), proposed 27 Nov from the example tiles; Ece to confirm / change
PATCH_NAMES = {"A": "bare earth / cleared ground", "B": "houses with yards", "C": "roads through scrub",
               "D": "tree-shaded paved open space", "E": "large flat roofs / parking", "F": "dry scrub",
               "G": "dense trees", "H": "paved industrial / works yard"}
NICE = {"trees_shrubs": "trees / shrubs", "grass_herbaceous": "grass", "bare_earth": "bare earth",
        "impervious_surface": "paved surface", "buildings": "buildings", "water": "water",
        "nearest_bus_stop_m": "bus stops", "nearest_rail_metro_m": "metro", "nearest_main_road_m": "main roads",
        "distance_to_centre_km": "the centre", "nearest_local_services_m": "supermarkets", "water_m": "water",
        "industrial_commercial": "industry / commerce", "green_open": "green / open land",
        "vacant_construction": "vacant land / construction", "food_shop": "food shops"}


def nice(x):
    return NICE.get(x, x.replace("_", " "))


def text(col, up):
    block, name = col.split("__", 1)
    if name.startswith("log_services_"):
        return ("more " if up else "fewer ") + nice(name[13:]) + " within 400 m"
    if block == "conn" or name in ("log_park_m", "log_nearest_vacant_m"):
        what = {"log_park_m": "parks", "log_nearest_vacant_m": "other vacant sites"}.get(name, nice(name[4:]))
        return ("far from " if up else "close to ") + what
    fixed = {"log_area": ("larger sites", "smaller sites"), "shape_index": ("irregular shape", "compact shape"),
             "log_parcels": ("many cadastral parcels", "few cadastral parcels"),
             "ndvi": ("greener (NDVI)", "less green (NDVI)"), "built_up_pct": ("dense built-up ring", "open ring"),
             "green_share": ("more green / open land around", "less green / open land around"),
             "building_share": ("more of the site under buildings (Catastro)", "less of the site under buildings (Catastro)"),
             "log_n_buildings": ("more separate buildings (Catastro)", "fewer separate buildings (Catastro)"),
             "declined_or_ruin_share": ("more declined / ruined buildings", "fewer declined / ruined buildings"),
             "log_n_structures": ("more structures (chimneys, rails ...)", "fewer structures")}
    if name in fixed:
        return fixed[name][0 if up else 1]
    if name.startswith("lc_"):
        return ("more " if up else "less ") + nice(name[3:]) + " (land cover)"
    if name.startswith("vis_"):
        return ("more " if up else "less ") + "'" + PATCH_NAMES.get(name[4:], "patch type " + name[4:]) + "' tiles"
    if name.startswith("soil_"):
        return ("on " if up else "not on ") + nice(name[5:]) + " soil"
    if name.startswith("ua_"):
        return ("more " if up else "less ") + nice(name[3:]) + " around (500 m)"
    if block == "zoning":
        return ("more " if up else "less ") + nice(name) + " zoning (MUC)"
    return ("higher " if up else "lower ") + nice(name)


def prep(C, cols, blocks_wanted, tag):
    """fields -> weighted z-scores (fields missing / constant / duplicated left out, equal weight per block)"""
    if blocks_wanted:
        cols = [c for c in cols if c.split("__")[0] in blocks_wanted]
    dropped = {}
    for c in cols:
        filled = C[c].notna().mean()
        if filled < MIN_FILLED:
            dropped[c] = f"filled for {filled:.0%} of sites"
        elif C[c].nunique() <= 1:
            dropped[c] = "same value for every site"
    cols = [c for c in cols if c not in dropped]
    X = C[cols].astype(float)
    X = X.fillna(X.median())
    corr = X.corr().abs()
    for i, a in enumerate(cols):
        if a in dropped:
            continue
        for b in cols[i + 1:]:
            if b not in dropped and corr.loc[a, b] > MAX_R:
                dropped[b] = f"says the same as {a} (r = {corr.loc[a, b]:.2f})"
    cols = [c for c in cols if c not in dropped]
    X = X[cols].values
    blocks = np.array([c.split("__")[0] for c in cols])
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = (X - mu) / sd
    W = Z.copy()
    for b in np.unique(blocks):
        m = blocks == b
        W[:, m] *= 1 / np.sqrt(m.sum())
    log(f"   [{tag}] {len(C)} sites on {len(cols)} fields in {len(np.unique(blocks))} blocks "
        f"({', '.join(f'{b} {int((blocks == b).sum())}' for b in np.unique(blocks))}); {len(dropped)} fields left out")
    return cols, blocks, X, Z, W, dropped


def cluster(C, cols, blocks_wanted, tag, k_range=K_RANGE, pre="S"):
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score, silhouette_samples, adjusted_rand_score
    if blocks_wanted:
        cols = [c for c in cols if c.split("__")[0] in blocks_wanted]
    dropped = {}
    for c in cols:
        filled = C[c].notna().mean()
        if filled < MIN_FILLED:
            dropped[c] = f"filled for {filled:.0%} of sites"
        elif C[c].nunique() <= 1:
            dropped[c] = "same value for every site"
    cols = [c for c in cols if c not in dropped]
    X = C[cols].astype(float)
    X = X.fillna(X.median())
    corr = X.corr().abs()
    for i, a in enumerate(cols):
        if a in dropped:
            continue
        for b in cols[i + 1:]:
            if b not in dropped and corr.loc[a, b] > MAX_R:
                dropped[b] = f"says the same as {a} (r = {corr.loc[a, b]:.2f})"
    cols = [c for c in cols if c not in dropped]
    X = X[cols].values
    blocks = np.array([c.split("__")[0] for c in cols])
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = (X - mu) / sd
    W = Z.copy()
    for b in np.unique(blocks):
        m = blocks == b
        W[:, m] *= 1 / np.sqrt(m.sum())
    log(f"   [{tag}] {len(C)} sites on {len(cols)} fields in {len(np.unique(blocks))} blocks "
        f"({', '.join(f'{b} {int((blocks == b).sum())}' for b in np.unique(blocks))}); {len(dropped)} fields left out")
    rng = np.random.default_rng(27)
    scan = []
    for k in k_range:
        if k >= len(C):
            break
        full = KMeans(n_clusters=k, n_init=10, random_state=42).fit(W)
        sil = float(silhouette_score(W, full.labels_))
        aris = []
        for _ in range(N_STAB):
            idx = rng.choice(len(W), int(STAB_FRAC * len(W)), replace=False)
            sub = KMeans(n_clusters=k, n_init=5, random_state=int(rng.integers(1e6))).fit(W[idx])
            aris.append(adjusted_rand_score(full.labels_, sub.predict(W)))
        scan.append({"k": k, "silhouette": round(sil, 3), "stability_ari": round(float(np.mean(aris)), 3)})
    k_best = max(scan, key=lambda t: t["silhouette"])["k"]
    lab = KMeans(n_clusters=k_best, n_init=20, random_state=42).fit(W).labels_
    sil = silhouette_samples(W, lab)
    best = next(t for t in scan if t["k"] == k_best)
    log(f"   [{tag}] k scan (silhouette / stability): " + ", ".join(f"{t['k']}: {t['silhouette']} / {t['stability_ari']}" for t in scan))
    log(f"   [{tag}] chosen k = {k_best} (silhouette {best['silhouette']}, stability {best['stability_ari']}"
        f"{' - stable' if best['stability_ari'] > 0.75 else ' - NOT stable, read the groups with care'})")
    groups = {}
    area_i = cols.index("form__log_area") if "form__log_area" in cols else None
    for g in range(k_best):
        m = lab == g
        diff = Z[m].mean(0)
        order = np.argsort(-np.abs(diff))[:6]
        groups[f"{pre}{g + 1}"] = {
            "n_sites": int(m.sum()),
            "defined_by": [{"field": cols[i], "block": str(blocks[i]), "z": round(float(diff[i]), 2),
                            "text": text(cols[i], diff[i] > 0)} for i in order],
            "mean_area_m2": int(np.exp(X[m, area_i].mean())) if area_i is not None else None,
            "block_profile": {str(b): round(float(np.abs(diff[blocks == b]).mean()), 2) for b in np.unique(blocks)}}
    for g, v in groups.items():
        log(f"   [{tag}] {g} ({v['n_sites']} sites): " + ", ".join(x["text"] for x in v["defined_by"][:4]))
    summary = {"k": k_best, "scan": scan, "chosen_by": "silhouette; stability = mean adjusted Rand index of 80 % subsamples",
               "n_sites": len(C), "fields": cols,
               "blocks": {str(b): [c for c in cols if c.startswith(str(b) + "__")] for b in np.unique(blocks)},
               "left_out": dropped, "in_between_sites": int((sil < IN_BETWEEN).sum()), "groups": groups}
    labels = {sid: (f"{pre}{g + 1}", float(si)) for sid, g, si in zip(C["site_id"], lab, sil)}
    summary["_W"] = W                                                       # weighted z-scores, for the views
    summary["_Z"], summary["_cols"], summary["_blocks"] = Z, cols, blocks
    return summary, labels

MIN_SIZES = [10, 15, 20, 30, 50]          # smallest cluster HDBSCAN may form; the most stable one is used
N_SEEDS = 5


def density_clusters(C, W, Z, cols, blocks, pre="U", tag="umap + hdbscan"):
    """UMAP to 10 dimensions (n_neighbors 15, min_dist 0: tight islands, as the UMAP docs advise for clustering)
    + HDBSCAN (density: islands of any size, sites that fit no island = outliers). min_cluster_size is chosen by
    stability: the same run with N_SEEDS different UMAP seeds, adjusted Rand index between them."""
    import umap
    from sklearn.metrics import adjusted_rand_score
    try:
        from sklearn.cluster import HDBSCAN
    except ImportError:
        from hdbscan import HDBSCAN
    embs = [umap.UMAP(n_components=10, n_neighbors=15, min_dist=0.0, random_state=sd).fit_transform(W)
            for sd in range(N_SEEDS)]
    scan = []
    for ms in MIN_SIZES:
        labs = [HDBSCAN(min_cluster_size=ms, min_samples=5).fit_predict(e) for e in embs]
        aris = [adjusted_rand_score(labs[0], l) for l in labs[1:]]
        lab = labs[0]
        scan.append({"min_cluster_size": ms, "n_clusters": int(len(set(lab)) - (-1 in lab)),
                     "outliers_pct": round(float((lab == -1).mean()) * 100, 1),
                     "stability_ari": round(float(np.mean(aris)), 3), "_lab": lab})
    log(f"   [{tag}] min size: clusters / outliers / stability: " +
        ", ".join(f"{t['min_cluster_size']}: {t['n_clusters']} / {t['outliers_pct']} % / {t['stability_ari']}" for t in scan))
    ok = [t for t in scan if t["n_clusters"] >= 2] or scan
    best = max(ok, key=lambda t: t["stability_ari"])
    hb = HDBSCAN(min_cluster_size=best["min_cluster_size"], min_samples=5).fit(embs[0])
    lab, prob = hb.labels_, getattr(hb, "probabilities_", np.ones(len(hb.labels_)))
    for t in scan:
        t.pop("_lab")
    log(f"   [{tag}] chosen min size {best['min_cluster_size']}: {best['n_clusters']} clusters, "
        f"{best['outliers_pct']} % outliers, stability {best['stability_ari']}"
        f"{' - stable' if best['stability_ari'] > 0.75 else ' - NOT stable, read with care'}")
    groups = {}
    ids = sorted(set(lab) - {-1}, key=lambda g: -(lab == g).sum())
    name = {g: f"{pre}{i + 1}" for i, g in enumerate(ids)}
    parent = C["site_id"].str.rsplit("-", n=1).str[0]
    area_i = cols.index("form__log_area") if "form__log_area" in cols else None
    X_area = C["form__log_area"].values
    for g in ids:
        m = lab == g
        diff = Z[m].mean(0)
        order = np.argsort(-np.abs(diff))[:6]
        top_parent = parent[m].value_counts()
        groups[name[g]] = {
            "n_sites": int(m.sum()),
            "defined_by": [{"field": cols[i], "block": str(blocks[i]), "z": round(float(diff[i]), 2),
                            "text": text(cols[i], diff[i] > 0)} for i in order],
            "mean_area_m2": int(np.exp(X_area[m].mean())),
            "largest_share_from_one_detection": round(float(top_parent.iloc[0] / m.sum()), 2),
            "typical_sites": [str(x) for x in C["site_id"].values[m][np.argsort(-prob[m])][:8]],
            "block_profile": {str(b): round(float(np.abs(diff[blocks == b]).mean()), 2) for b in np.unique(blocks)}}
        flag = groups[name[g]]["largest_share_from_one_detection"] > 0.5
        log(f"   [{tag}] {name[g]} ({int(m.sum())} sites){' - mostly pieces of ONE detection' if flag else ''}: "
            + ", ".join(x["text"] for x in groups[name[g]]["defined_by"][:4]))
    labels = {sid: (name[g] if g != -1 else "outlier") for sid, g in zip(C["site_id"], lab)}
    return {"method": "UMAP (10 dimensions, n_neighbors 15, min_dist 0) + HDBSCAN (min_samples 5)",
            "chosen_by": "min_cluster_size with the highest stability across 5 UMAP seeds (adjusted Rand index)",
            "scan": scan, "min_cluster_size": best["min_cluster_size"], "n_clusters": best["n_clusters"],
            "outliers_pct": best["outliers_pct"], "stability_ari": best["stability_ari"], "groups": groups}, labels


def typology_comparison(ctx, lab_u, out):
    tag = next(iter(v for v in lab_u.values() if v != "outlier"), "U")[0]
    """Ece's own typed sites (inputs\\catalonia_sites.gpkg, type_v5, drawn by hand, 26 Nov) against the clusters:
    which cluster the detected site under each typed polygon fell into. The typology was never used to make the clusters."""
    import geopandas as gpd, pandas as pd
    path = os.path.join(INPUTS, "catalonia_sites.gpkg")
    if not os.path.exists(path):
        return None
    t = gpd.read_file(path, layer="sites").to_crs(CRS)
    t = t[t["type_v5"].notna()]
    s = gpd.read_file(ctx["sites_json_gpkg"], layer="sites").to_crs(CRS)[["site_key", "geometry"]]
    s["cluster"] = s["site_key"].map(lab_u)
    s = s[s["cluster"].notna()]
    rows = []
    for _, r in t.iterrows():
        hit = s[s.intersects(r.geometry)]
        if not len(hit):
            continue
        hit = hit.assign(a=hit.geometry.intersection(r.geometry).area).groupby("cluster")["a"].sum()
        if hit.sum() / r.geometry.area < 0.2:                  # the typed polygon must be at least 20 % covered by sites
            continue
        rows.append({"typed_site": r.get("name") or r.get("site_id"), "type_v5": r["type_v5"], "cluster": hit.idxmax(),
                     "covered_pct": round(float(hit.sum() / r.geometry.area) * 100)})
    if not rows:
        log("   typology comparison: none of the typed sites overlaps a clustered site")
        return {"n": 0}
    df = pd.DataFrame(rows)
    df.to_csv(os.path.join(out, f"typology_comparison_{tag}.csv"), index=False, encoding="utf-8-sig")
    tab = pd.crosstab(df["type_v5"], df["cluster"])
    log(f"   typology comparison ({len(df)} of Ece's typed sites overlap clustered sites):\n" + tab.to_string())
    return {"n": len(df), "table": {str(k): {str(c): int(v) for c, v in row.items() if v} for k, row in tab.iterrows()},
            "sites": rows}


VIEW_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Clusters - UMAP / t-SNE</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>body{margin:0;font:14px Archivo,Arial,sans-serif}header{padding:10px 14px;border-bottom:2px solid #111}
select,button{font:inherit;margin-right:8px}#p{width:100vw;height:calc(100vh - 54px)}</style></head><body>
<header><b>Clusters of the sites</b> &middot; each dot = one site, placed by how similar its core JSON fields are
(U: form, ground, objects, zoning &middot; P: form, ground, objects; each on its own map) &middot; view <select id="v"><option value="u3">UMAP 3D</option><option value="u2">UMAP 2D</option>
<option value="t2">t-SNE 2D</option></select> colour <select id="c"><option value="umap">clusters with zoning (U)</option><option value="sub">physical clusters (P)</option></select></header>
<div id="p"></div><script>
const D = __DATA__;
const PAL = ["#1b1b1b","#e4002b","#2f6db5","#2e9e5b","#e08a00","#8a4fb5","#00a0b0","#b5651d","#d14fa0","#6b8e23","#7a7a7a","#f2c200"];
function draw(){ const v = document.getElementById("v").value, c = document.getElementById("c").value;
  const ids = [...new Set(D.map(d => d[c]))].sort((a, b) => a === "outlier" ? 1 : b === "outlier" ? -1 : a.localeCompare(b, undefined, {numeric: true})); const tr = ids.map((g, i) => { const s = D.filter(d => d[c] === g);
    const t = {name: g + " (" + s.length + ")", mode: "markers", text: s.map(d => d.id + " · " + d.umap + " · " + d.sub + " · " + d.area + " m²"),
      hoverinfo: "text", marker: {size: v === "u3" ? 3 : 5, color: g === "outlier" ? "#cfcfcf" : PAL[i % PAL.length], opacity: g === "outlier" ? .5 : .85}};
    const P = c === "sub" ? "p" : "";            // physical clusters are drawn on their own (zoning-free) map
    if (v === "u3") return {...t, type: "scatter3d", x: s.map(d => d[P + "u3"][0]), y: s.map(d => d[P + "u3"][1]), z: s.map(d => d[P + "u3"][2])};
    const k = P + (v === "u2" ? "u2" : "t2"); return {...t, type: "scattergl", x: s.map(d => d[k][0]), y: s.map(d => d[k][1])}; });
  Plotly.react("p", tr, {margin: {l: 0, r: 0, t: 10, b: 0}, legend: {itemsizing: "constant"},
    scene: {xaxis: {title: "x"}, yaxis: {title: "y"}, zaxis: {title: "z"}}}, {responsive: true}); }
document.getElementById("v").onchange = draw; document.getElementById("c").onchange = draw; draw();
</script></body></html>"""


def views(ctx, C, W, lab1, lab2, main, lab_u=None, PW=None):
    """UMAP (3D and 2D, n_neighbors 15, min_dist 0.1 as in AI Methods I Day 3) and t-SNE (2D) of the same weighted
    z-scores the clusters were made from; written as one interactive page (rotate the 3D view with the mouse)."""
    import json, umap
    from sklearn.manifold import TSNE
    u3 = umap.UMAP(n_components=3, n_neighbors=15, min_dist=0.1, random_state=42).fit_transform(W)
    u2 = umap.UMAP(n_components=2, n_neighbors=15, min_dist=0.1, random_state=42).fit_transform(W)
    t2 = TSNE(n_components=2, perplexity=30, random_state=42, init="pca").fit_transform(W)
    if PW is not None:        # the physical clusters get their own map (they were made without zoning)
        pu3 = umap.UMAP(n_components=3, n_neighbors=15, min_dist=0.1, random_state=42).fit_transform(PW)
        pu2 = umap.UMAP(n_components=2, n_neighbors=15, min_dist=0.1, random_state=42).fit_transform(PW)
        pt2 = TSNE(n_components=2, perplexity=30, random_state=42, init="pca").fit_transform(PW)
    else:
        pu3, pu2, pt2 = u3, u2, t2
    rows = []
    for i, sid in enumerate(C["site_id"]):
        m = lab1[sid][0]
        rows.append({"id": sid, "main": m, "sub": lab2.get(sid, ("-",))[0], "umap": (lab_u or {}).get(sid, "-"), "area": int(round(float(np.exp(C["form__log_area"].iloc[i])))),
                     "u3": [round(float(x), 3) for x in u3[i]], "u2": [round(float(x), 3) for x in u2[i]],
                     "t2": [round(float(x), 2) for x in t2[i]],
                     "pu3": [round(float(x), 3) for x in pu3[i]], "pu2": [round(float(x), 3) for x in pu2[i]],
                     "pt2": [round(float(x), 2) for x in pt2[i]]})
    d = os.path.join(ctx["out"], "p6_web", "img")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "clusters_view.html"), "w", encoding="utf-8") as fh:
        fh.write(VIEW_HTML.replace("__DATA__", json.dumps(rows)))
    import pandas as pd
    pd.DataFrame([{"site_id": r["id"], "main": r["main"], "sub": r["sub"], "umap3_x": r["u3"][0], "umap3_y": r["u3"][1],
                   "umap3_z": r["u3"][2], "umap2_x": r["u2"][0], "umap2_y": r["u2"][1], "tsne_x": r["t2"][0],
                   "tsne_y": r["t2"][1]} for r in rows]).to_csv(os.path.join(ctx["out"], "p4b_groups", "embedding.csv"), index=False)
    main["view"] = "img/clusters_view.html"
    log(f"   cluster views: {os.path.join(d, 'clusters_view.html')} (UMAP 3D / 2D, t-SNE)")


def run(ctx):
    import pandas as pd
    out = os.path.join(ctx["out"], "p4b_groups")
    os.makedirs(out, exist_ok=True)
    docs = load_json(ctx["site_docs"])
    F = pd.read_csv(ctx["core_features"])
    C = F[F["clustered"]].reset_index(drop=True)
    cols, blocks, X, Z, W, dropped = prep(C, [c for c in C.columns if "__" in c], SITE_BLOCKS, "site fields")
    dens, lab_u = density_clusters(C, W, Z, cols, blocks, "U", "with zoning")
    # second reading, 27 Nov (Ece: see both side by side): the site's physical character only, zoning left out
    pc, pb, PX, PZ, PW, pdrop = prep(C, [c for c in C.columns if "__" in c], ["form", "ground", "objects"], "physical fields")
    phys, lab_p = density_clusters(C, PW, PZ, pc, pb, "P", "physical only")
    summary = {**dens, "k": dens["n_clusters"], "n_sites": len(C), "fields": cols, "left_out": dropped,
               "blocks": {str(b): [c for c in cols if c.startswith(str(b) + "__")] for b in np.unique(blocks)},
               "source": "core_template.json v0.1 fields with cluster = yes, site blocks only (form, ground, objects, zoning)",
               "note": "K-Means (S clusters) removed 27 Nov (Ece): it cut the data into a few large regions and missed the dense islands"}
    names = load_json(os.path.join(INPUTS, f"cluster_names_{ctx['slug']}.json"), {}) or {}
    for res, lab in ((dens, lab_u), (phys, lab_p)):
        for g, v in res["groups"].items():
            v["name"] = names.get(g)
        res["typology_comparison"] = typology_comparison(ctx, lab, out)
    dens["reading"] = "the site with its zoning: form, ground, objects, zoning (MUC)"
    phys["reading"] = "the site's physical character only: form, ground, objects (zoning left out)"
    summary["umap_hdbscan"] = dens
    summary["physical"] = phys
    summary["patch_names"] = PATCH_NAMES
    try:
        views(ctx, C, W, {sid: (u, 0) for sid, u in lab_u.items()}, {sid: (u,) for sid, u in lab_p.items()}, summary, lab_u, PW)
    except Exception as e:
        log("   cluster views (UMAP / t-SNE) skipped:", e)
    for d in docs:
        sid = d["site_id"]
        u = lab_u.get(sid)
        d["groups"] = {"combined": u, "combined_in_between": u == "outlier", "umap": u, "phys": lab_p.get(sid),
                       "visual": d["visual"]["site_group"],
                       "source": dens["method"] + " on the core JSON fields of the site itself (form, ground, objects, zoning)"
                       if u else "not clustered: under 1,000 m2 or no land cover"}
        if "core" in d:
            d["core"]["case"]["cluster"] = {
                "with_zoning": {"id": u, "defined_by": [x["text"] for x in dens["groups"][u]["defined_by"]] if u in dens["groups"] else None},
                "physical": {"id": lab_p.get(sid), "defined_by": [x["text"] for x in phys["groups"][lab_p[sid]]["defined_by"]]
                             if lab_p.get(sid) in phys["groups"] else None},
                "method": dens["method"]}
        save_json(d, os.path.join(ctx["out"], "p4_json", "sites", sid + ".json"))
    save_json(docs, ctx["site_docs"])
    save_json(summary, os.path.join(out, "summary.json"))
    ctx["combined"] = os.path.join(out, "summary.json")
