# ==============================================================
# categorize_sites.py  -  pipeline step 2: categorising vacant sites without labels (unsupervised)
# v0.3, 22 Nov 2026 (two ways: manual / detected; + CSV of coordinates anywhere in ES / FR / NL / DE-NRW, national open orthophotos)
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_categorization\categorize_sites.py"
#       -> for now: only the sites found by step 1 (way 2). Later both ways, each in its own folder:
#          1) step2_catalonia_... varied vacant sites across Catalonia drawn by hand (C:\gis\inputs\catalonia_sites.gpkg)
#          2) step2_detected_...  the sites found by step 1 (newest C:\gis\auto\detect_*\detected_sites.gpkg)
#   python "...categorize_sites.py" catalonia   -> only way 1
#   python "...categorize_sites.py" manual      -> the Sant Marti check-square sites (my_sites.gpkg)
#   python "...categorize_sites.py" detected    -> only way 2
#   python "...categorize_sites.py" both        -> both sets together in ONE run (shared patch types, comparable)
#   python "...categorize_sites.py" "C:\...\some_sites.gpkg"   -> any gpkg with a "sites" layer
#   python "C:\gis\script\site_categorization\categorize_sites.py" "C:\gis\inputs\europe_sites.csv"
#       -> sites given as coordinates in several countries. CSV columns: name, lat, lon, size_m, country
#          (country = ES, FR, NL or DE-NRW; size_m = side of the square read around the point, e.g. 300).
#          Images come from each country's open orthophoto service, so colours differ between countries:
#          each site's colours are standardised before the model sees them, but check whether groups follow countries.
#
# Two levels (same method as AI Methods I, Day 3; nothing here uses Ece's type labels):
#   level 1  tiles -> patch types : every site is cut into 32 m tiles of the 25 cm orthophoto; DINOv2 turns each tile
#            into numbers; PCA + K-Means groups tiles into patch types (A, B, C ...). Silhouette per tile.
#   level 2  sites -> site groups : each site becomes its mix of patch types (e.g. 40 % B, 35 % E ...);
#            K-Means on these mixes groups the sites (k chosen by silhouette). Low site silhouette = an
#            in-between site; high mixing = a site that holds several patch types.
#   Only afterwards, if some sites carry Ece's type_v5, the groups are compared with it (adjusted Rand index).
#
# Outputs: C:\gis\auto\step2_<manual|detected|both>_<date_time>\
#   sites_step2.gpkg   sites + patch-type mix (pt_A ...), site_group, site_silhouette, in_between, mixing, n_tiles
#   tiles_step2.gpkg   every tile with its patch type and silhouette (to view in QGIS)
#   patch_types.png    8 typical tiles of each patch type
#   umap_tiles.png     tile images placed on the UMAP map
#   site_mix.png       patch-type mix of every site, ordered by site group
#   umap_sites.png     sites on a UMAP map, coloured by group, in-between sites as rings
#   summary.json       settings, scores, comparison with type_v5 (if available), library versions
# ==============================================================
import os, sys, io, glob, json, time, hashlib
from datetime import datetime
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
GIS_DIR = r"C:\gis"
MANUAL = os.path.join(GIS_DIR, "inputs", "my_sites.gpkg")
CATALONIA = os.path.join(GIS_DIR, "inputs", "catalonia_sites.gpkg")   # varied sites across Catalonia, drawn by hand
CACHE = os.path.join(GIS_DIR, "egitim_uvl", "site_ortho_25cm")
WMS = "https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms"
WMS_LAYER, YEAR, RES = "ortofoto_color_serie_anual", "2025", 0.25
TILE_PX = 128                 # 32 m tiles
MIN_INSIDE = 0.5              # a tile counts for a site if at least half of it is inside the site
K_TILES = 8                   # number of patch types (as in the karo_umap test)
K_SITES = range(3, 11)        # site groups to test (3-10); chosen by silhouette
IN_BETWEEN = 0.1              # site silhouette below this = in-between site
MODEL = "facebook/dinov2-small"
BATCH, SEED = 32, 42
LETTERS = "ABCDEFGHIJKLMNOP"
USER_AGENT = "IAAC-MAA02-thesis-script (research)"
# open national orthophoto WMS (all accept EPSG:3857)
PROVIDERS = {
    "ES": ("https://www.ign.es/wms-inspire/pnoa-ma", "OI.OrthoimageCoverage"),            # IGN PNOA, CC BY 4.0
    "FR": ("https://data.geopf.fr/wms-r/wms", "ORTHOIMAGERY.ORTHOPHOTOS"),                # IGN Geoplateforme, Etalab
    "NL": ("https://service.pdok.nl/hwh/luchtfotorgb/wms/v1_0", "Actueel_ortho25"),       # PDOK, CC BY 4.0
    "DE-NRW": ("https://www.wms.nrw.de/geobasis/wms_nw_dop", "nw_dop_rgb"),               # Geobasis NRW, dl-de/zero
}
NORMALIZE_COLOUR = True       # CSV mode: standardise each site's colours (different cameras per country)
OUT = os.path.join(GIS_DIR, "auto", "step2_" + datetime.now().strftime("%Y%m%d_%H%M%S"))


def log(*a):
    print(*a, flush=True)


def site_ortho(x0, y0, x1, y1):
    """25 cm RGB for a bounding box (EPSG:25831), downloaded in 1000 px pieces, cached."""
    import requests
    os.makedirs(CACHE, exist_ok=True)
    x0, y0 = np.floor(x0), np.floor(y0)
    w, h = int(np.ceil((x1 - x0) / RES)), int(np.ceil((y1 - y0) / RES))
    key = hashlib.md5(f"{x0}_{y0}_{w}_{h}".encode()).hexdigest()[:12]
    path = os.path.join(CACHE, f"{key}.png")
    if os.path.exists(path):
        return np.array(Image.open(path).convert("RGB")), x0, y0 + h * RES
    img = np.zeros((h, w, 3), np.uint8)
    top = y0 + h * RES
    for r in range(0, h, 1000):
        for c in range(0, w, 1000):
            hh, ww = min(1000, h - r), min(1000, w - c)
            bx0, by1 = x0 + c * RES, top - r * RES
            for attempt in range(3):
                try:
                    resp = requests.get(WMS, params={
                        "SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "LAYERS": WMS_LAYER, "STYLES": "",
                        "CRS": "EPSG:25831", "BBOX": f"{bx0},{by1 - hh * RES},{bx0 + ww * RES},{by1}",
                        "WIDTH": ww, "HEIGHT": hh, "FORMAT": "image/jpeg", "TIME": YEAR},
                        timeout=120, headers={"User-Agent": USER_AGENT})
                    if "image" in resp.headers.get("Content-Type", ""):
                        img[r:r + hh, c:c + ww] = np.array(Image.open(io.BytesIO(resp.content)).convert("RGB"))
                        break
                except Exception as e:
                    log("   retry:", e)
                time.sleep(3)
    Image.fromarray(img).save(path)
    return img, x0, top


def wms_square(url, layer, lat, lon, size_m):
    """size_m x size_m ground square around a point at ~25 cm, from an EPSG:3857 WMS, cached."""
    import requests
    os.makedirs(CACHE, exist_ok=True)
    key = hashlib.md5(f"{url}{layer}{lat:.6f}{lon:.6f}{size_m}".encode()).hexdigest()[:12]
    path = os.path.join(CACHE, f"pt_{key}.png")
    n = int(round(size_m / RES))
    R = 6378137.0
    x = np.radians(lon) * R; y = np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) * R
    half = size_m / 2 / np.cos(np.radians(lat))                       # web-mercator metres per ground metre
    if os.path.exists(path):
        return np.array(Image.open(path).convert("RGB")), (x - half, y - half, x + half, y + half)
    img = np.zeros((n, n, 3), np.uint8); step = 2 * half / n
    for r in range(0, n, 1000):
        for c in range(0, n, 1000):
            hh, ww = min(1000, n - r), min(1000, n - c)
            bx0, by1 = x - half + c * step, y + half - r * step
            for attempt in range(3):
                try:
                    resp = requests.get(url, params={
                        "SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "LAYERS": layer, "STYLES": "",
                        "CRS": "EPSG:3857", "BBOX": f"{bx0},{by1 - hh * step},{bx0 + ww * step},{by1}",
                        "WIDTH": ww, "HEIGHT": hh, "FORMAT": "image/jpeg"}, timeout=120, headers={"User-Agent": USER_AGENT})
                    if "image" in resp.headers.get("Content-Type", ""):
                        img[r:r + hh, c:c + ww] = np.array(Image.open(io.BytesIO(resp.content)).convert("RGB"))
                        break
                    log("   server answered:", resp.text[:200])
                except Exception as e:
                    log("   retry:", e)
                time.sleep(3)
    Image.fromarray(img).save(path)
    return img, (x - half, y - half, x + half, y + half)


def load_points(csv_path):
    import pandas as pd, geopandas as gpd
    from shapely.geometry import box
    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    rows = []
    for k, r in df.iterrows():
        country = str(r.get("country", "")).strip().upper()
        if country not in PROVIDERS:
            log(f"   skipped {r.get('name')}: country '{country}' not in {list(PROVIDERS)}"); continue
        size = float(r.get("size_m", 300) if pd.notna(r.get("size_m", 300)) else 300)
        url, layer = PROVIDERS[country]
        img, (x0, y0, x1, y1) = wms_square(url, layer, float(r["lat"]), float(r["lon"]), size)
        rows.append({"uid": f"P{k:03d}_{str(r['name'])[:30]}", "name": r["name"], "country": country,
                     "type_v5": r.get("type_v5", None) if "type_v5" in df else None, "input": "points",
                     "geometry": box(x0, y0, x1, y1), "_img": img})
        log(f"   {r['name']} ({country}) {img.shape[1]}x{img.shape[0]} px")
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:3857")


def load_sites(paths):
    import geopandas as gpd, pandas as pd
    parts = []
    for p in paths:
        if not os.path.exists(p):
            continue
        g = gpd.read_file(p, layer="sites").to_crs("EPSG:25831")
        g = g[g.geometry.notna() & ~g.geometry.is_empty].copy()
        if "label" in g:
            g = g[g["label"].fillna("vacant") == "vacant"].copy()
        g["input"] = os.path.basename(os.path.dirname(p)) if "detect_" in p else os.path.splitext(os.path.basename(p))[0]
        parts.append(g)
        log(f"  {p}: {len(g)} vacant sites")
    sites = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:25831")
    sites["uid"] = [f"{'D' if str(i).startswith('detect_') else 'M'}{k:04d}_{sid}" for k, (i, sid) in
                    enumerate(zip(sites["input"], sites.get("site_id", [""] * len(sites))))]
    return sites


def newest_detection():
    found = glob.glob(os.path.join(GIS_DIR, "auto", "detect_*", "detected_sites.gpkg"))
    if not found:
        sys.exit("No step 1 result found (auto\\detect_*). Run uvl_bcn.py tespit first.")
    return max(found, key=os.path.getmtime)


def resolve_inputs(args):
    """'manual' = my_sites.gpkg, 'detected' = newest step 1 result, 'both' = the two together, or file paths."""
    if args == ["manual"]:
        return [MANUAL]
    if args == ["catalonia"]:
        return [CATALONIA]
    if args == ["detected"]:
        return [newest_detection()]
    if args == ["both"]:
        return [newest_detection(), MANUAL]
    return args


def cut_tiles(sites):
    from rasterio import features
    from rasterio.transform import from_origin
    tiles, meta = [], []
    for k, s in sites.iterrows():
        x0, y0, x1, y1 = s.geometry.bounds
        if "_img" in sites and s.get("_img") is not None:                    # CSV point sites
            img = s["_img"]; ox, oy = x0, y1; res = (x1 - x0) / img.shape[1]
            if NORMALIZE_COLOUR:
                f = img.astype("float32"); m, sd = f.mean((0, 1)), f.std((0, 1)) + 1e-6
                img = np.clip((f - m) / sd * 45 + 115, 0, 255).astype(np.uint8)
        else:
            img, ox, oy = site_ortho(x0, y0, x1, y1); res = RES
        T = from_origin(ox, oy, res, res)
        inside = features.rasterize([(s.geometry, 1)], out_shape=img.shape[:2], transform=T, fill=0).astype(bool)
        n0 = len(tiles)
        for r in range(0, img.shape[0] - TILE_PX + 1, TILE_PX):
            for c in range(0, img.shape[1] - TILE_PX + 1, TILE_PX):
                if inside[r:r + TILE_PX, c:c + TILE_PX].mean() < MIN_INSIDE:
                    continue
                t = img[r:r + TILE_PX, c:c + TILE_PX]
                if (t.max(axis=2) < 8).mean() > 0.3:
                    continue
                tiles.append(t)
                meta.append({"uid": s["uid"], "x0": ox + c * res, "y1": oy - r * res, "res": res})
        if len(tiles) == n0:                                   # small site: one tile at its centre
            cx, cy = s.geometry.representative_point().coords[0]
            c = int(np.clip((cx - ox) / res - TILE_PX / 2, 0, max(0, img.shape[1] - TILE_PX)))
            r = int(np.clip((oy - cy) / res - TILE_PX / 2, 0, max(0, img.shape[0] - TILE_PX)))
            t = img[r:r + TILE_PX, c:c + TILE_PX]
            if t.shape[:2] == (TILE_PX, TILE_PX):
                tiles.append(t); meta.append({"uid": s["uid"], "x0": ox + c * res, "y1": oy - r * res, "res": res})
    log(f"  {len(tiles)} tiles of {TILE_PX * RES:.0f} m from {len(sites)} sites")
    return np.stack(tiles), meta


def features_dino(tiles):
    import torch
    from transformers import AutoImageProcessor, AutoModel
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    proc = AutoImageProcessor.from_pretrained(MODEL)
    model = AutoModel.from_pretrained(MODEL, use_safetensors=True).to(dev).eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(tiles), BATCH):
            b = proc(images=[Image.fromarray(t) for t in tiles[i:i + BATCH]], return_tensors="pt").to(dev)
            out.append(model(**b).pooler_output.float().cpu().numpy())
    return np.concatenate(out)


def umap2(Z, n_neighbors=15):
    try:
        import umap
        return umap.UMAP(n_components=2, n_neighbors=n_neighbors, min_dist=0.1, random_state=SEED).fit_transform(Z)
    except ImportError:
        from sklearn.manifold import TSNE
        return TSNE(n_components=2, perplexity=min(30, len(Z) - 1), random_state=SEED).fit_transform(Z)


def main():
    t0 = time.time()
    import geopandas as gpd
    from shapely.geometry import box
    from sklearn.preprocessing import StandardScaler
    from sklearn.decomposition import PCA
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_samples, silhouette_score, adjusted_rand_score
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.offsetbox import OffsetImage, AnnotationBbox
    global OUT
    paths = resolve_inputs(sys.argv[1:])
    csv_mode = len(paths) == 1 and paths[0].lower().endswith(".csv")
    tag = "points" if csv_mode else ("catalonia" if paths == [CATALONIA] else
           "manual" if all("detect_" not in p for p in paths) else ("detected" if MANUAL not in paths else "both"))
    OUT = os.path.join(GIS_DIR, "auto", f"step2_{tag}_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    OUT = os.environ.get("PIPE_STEP2_OUT") or OUT          # pipeline/run.py sets its own output folder
    os.makedirs(OUT, exist_ok=True)
    log(f"inputs ({tag}):", paths)
    log("1/4 sites"); sites = load_points(paths[0]) if csv_mode else load_sites(paths)
    log("2/4 tiles + features"); tiles, meta = cut_tiles(sites); X = features_dino(tiles)
    log("3/4 level 1: patch types")
    Z = PCA(n_components=min(50, X.shape[1], len(X) - 1), random_state=SEED).fit_transform(StandardScaler().fit_transform(X))
    km = KMeans(n_clusters=K_TILES, n_init=10, random_state=SEED).fit(Z)
    pt = km.labels_; sil_t = silhouette_samples(Z, pt); U = umap2(Z)
    log(f"   patch types: {K_TILES}, mean silhouette {sil_t.mean():.3f}")
    log("4/4 level 2: site groups")
    uids = list(sites["uid"]); idx = {u: i for i, u in enumerate(uids)}
    mix = np.zeros((len(uids), K_TILES)); ntiles = np.zeros(len(uids), int)
    for m, p in zip(meta, pt):
        mix[idx[m["uid"]], p] += 1; ntiles[idx[m["uid"]]] += 1
    has = ntiles > 0
    mix[has] = mix[has] / ntiles[has, None]
    H = np.sqrt(mix[has])                                                          # Hellinger distance for mixes
    scan = [(k, silhouette_score(H, KMeans(n_clusters=k, n_init=10, random_state=SEED).fit_predict(H)))
            for k in K_SITES if k < has.sum()]
    if not scan:
        sys.exit("Too few sites with tiles for site groups (need at least 4).")
    k_s = max(scan, key=lambda t: t[1])[0]
    g = KMeans(n_clusters=k_s, n_init=10, random_state=SEED).fit_predict(H)
    sil_s = silhouette_samples(H, g)
    ent = -(mix[has] * np.log(np.where(mix[has] > 0, mix[has], 1))).sum(1) / np.log(K_TILES)
    Us = umap2(H, n_neighbors=min(10, int(has.sum()) - 1))
    log(f"   site groups: {k_s} (silhouette scan {[(k, round(s, 3)) for k, s in scan]})")
    sites["n_tiles"] = ntiles
    for j in range(K_TILES):
        sites[f"pt_{LETTERS[j]}"] = np.round(100 * mix[:, j], 1)
    sites["site_group"] = ""; sites["site_silhouette"] = np.nan; sites["mixing"] = np.nan; sites["in_between"] = -1
    hi = np.where(has)[0]
    sites.loc[hi, "site_group"] = [f"G{v + 1}" for v in g]
    sites.loc[hi, "site_silhouette"] = np.round(sil_s, 3)
    sites.loc[hi, "mixing"] = np.round(ent, 3)
    sites.loc[hi, "in_between"] = (sil_s < IN_BETWEEN).astype(int)
    comparison = None
    if "type_v5" in sites:
        lab = sites.loc[hi, "type_v5"].fillna("")
        sel = (lab != "").values
        if sel.sum() >= 5:
            comparison = {"n_sites_with_type_v5": int(sel.sum()),
                          "ari_site_groups_vs_type_v5": round(float(adjusted_rand_score(lab[sel], g[sel])), 3)}
            log("   comparison with type_v5:", comparison)
    # --- outputs ---
    sites.drop(columns=[c for c in ["_img"] if c in sites]).to_file(os.path.join(OUT, "sites_step2.gpkg"), layer="sites", driver="GPKG")
    tg = gpd.GeoDataFrame([{"uid": m["uid"], "patch_type": LETTERS[p], "silhouette": round(float(s), 3),
                            "geometry": box(m["x0"], m["y1"] - TILE_PX * m["res"], m["x0"] + TILE_PX * m["res"], m["y1"])}
                           for m, p, s in zip(meta, pt, sil_t)], geometry="geometry", crs=sites.crs)
    tg.to_file(os.path.join(OUT, "tiles_step2.gpkg"), layer="tiles", driver="GPKG")
    cmap = plt.get_cmap("tab10"); col = [cmap(i % 10) for i in range(max(K_TILES, k_s))]
    fig, axes = plt.subplots(K_TILES, 8, figsize=(11, K_TILES * 1.45))
    for c in range(K_TILES):
        ids = np.where(pt == c)[0]; ids = ids[np.argsort(-sil_t[ids])][:8]
        for j in range(8):
            a = axes[c, j]; a.axis("off")
            if j < len(ids):
                a.imshow(tiles[ids[j]])
        axes[c, 0].set_title(f"patch type {LETTERS[c]} (n={int((pt == c).sum())})", fontsize=8, loc="left", color=col[c])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "patch_types.png"), dpi=140); plt.close(fig)
    fig, ax = plt.subplots(figsize=(13, 13)); ax.scatter(U[:, 0], U[:, 1], s=1, color="lightgrey")
    for i in np.random.default_rng(SEED).choice(len(tiles), size=min(500, len(tiles)), replace=False):
        ax.add_artist(AnnotationBbox(OffsetImage(tiles[i], zoom=0.2), (U[i, 0], U[i, 1]), frameon=True,
                                     bboxprops=dict(edgecolor=col[pt[i]], linewidth=1.2), pad=0.05))
    ax.set_title("Tiles of the vacant sites on the UMAP map (frame colour = patch type)"); ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "umap_tiles.png"), dpi=120); plt.close(fig)
    order = np.argsort(g * 10 - sil_s)
    fig, ax = plt.subplots(figsize=(10, max(4, 0.18 * len(order) + 1.5))); left = np.zeros(len(order))
    for j in range(K_TILES):
        v = mix[hi][order, j] * 100
        ax.barh(range(len(order)), v, left=left, color=col[j], label=f"patch type {LETTERS[j]}"); left += v
    ax.set_yticks(range(len(order)))
    ax.set_yticklabels([f"G{g[o] + 1}  {uids[hi[o]][:22]}" for o in order], fontsize=5); ax.invert_yaxis()
    ax.set_xlabel("% of the site's tiles"); ax.legend(ncol=4, fontsize=7, loc="upper center", bbox_to_anchor=(0.5, -0.04))
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "site_mix.png"), dpi=150); plt.close(fig)
    fig, ax = plt.subplots(figsize=(9, 8))
    for c in range(k_s):
        m = (g == c) & (sil_s >= IN_BETWEEN)
        ax.scatter(Us[m, 0], Us[m, 1], s=40, color=col[c], label=f"site group G{c + 1}")
    b = sil_s < IN_BETWEEN
    ax.scatter(Us[b, 0], Us[b, 1], s=70, facecolors="none", edgecolors=[col[c] for c in g[b]], linewidths=1.2,
               label="in-between site")
    for i, o in enumerate(hi):
        ax.annotate(uids[o].split("_", 1)[-1][:14] + (f" ({sites.loc[o, 'country']})" if "country" in sites else ""),
                    (Us[i, 0], Us[i, 1]), fontsize=5, alpha=0.7)
    ax.legend(fontsize=8); ax.set_xticks([]); ax.set_yticks([])
    ax.set_title("Vacant sites by their mix of patch types (UMAP)")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "umap_sites.png"), dpi=170); plt.close(fig)
    vers = {}
    for mname in ["sklearn", "umap", "torch", "transformers"]:
        try:
            vers[mname] = __import__(mname).__version__
        except Exception:
            vers[mname] = "not installed"
    summary = {"inputs": paths, "n_sites": int(len(sites)), "n_sites_with_tiles": int(has.sum()), "n_tiles": len(tiles),
               "tile_m": TILE_PX * RES, "patch_types": K_TILES, "tile_silhouette_mean": round(float(sil_t.mean()), 3),
               "site_groups": int(k_s), "site_silhouette_scan": [(k, round(s, 3)) for k, s in scan],
               "in_between_sites": int((sil_s < IN_BETWEEN).sum()), "comparison": comparison, "model": MODEL,
               "versions": vers, "date": datetime.now().strftime("%Y-%m-%d")}
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    log(json.dumps({k: summary[k] for k in ("n_sites_with_tiles", "n_tiles", "site_groups", "in_between_sites", "comparison")}))
    log(f"Done in {time.time() - t0:.0f} s. Results: {OUT}")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        # no argument: the two ways, one after the other, each in its own folder
        import subprocess
        for mode in ["catalonia"]:         # for now: the varied hand-drawn Catalonia sites (add "detected" later)
            log(f"===== step 2 on {mode} sites =====")
            subprocess.run([sys.executable, os.path.abspath(__file__), mode], check=False)
    else:
        main()
