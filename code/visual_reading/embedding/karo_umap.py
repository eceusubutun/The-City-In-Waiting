# ==============================================================
# karo_umap.py  -  visual reading, level 1: tiles -> patch types (unsupervised)
# v0.2, 20 Nov 2026 (dendrogram, stability check, model comparison)
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   pip install scikit-learn==1.9.1 umap-learn==0.5.12 matplotlib   (once; same versions as the course)
#   python "C:\gis\script\visual_reading\embedding\karo_umap.py"
#
# What it does (same method as AI Methods I, Day 3 + hackathon notebook 1):
#   1. cuts every site's 25 cm orthophoto into square tiles (TILE_PX)
#   2. turns every tile into a feature vector with a pretrained image model,
#      no labels and no training (DINOv2 = self-supervised; ResNet-18 = the course's CNN)
#   3. scale -> PCA -> K-Means; k chosen with the silhouette score
#   4. silhouette per tile: low or negative = the tile sits BETWEEN two clusters ("in-between")
#   5. UMAP for the picture (2D) and 3D coordinates in the table
#   6. explains each cluster with data NOT used for clustering:
#      land-cover classes (mat6 model / corrected labels) and NDVI
#   7. site composition: share of each patch type per site (preview of level 2)
#
# Outputs: C:\gis\auto\umap_<date_time>\
#   tiles.csv                 one row per tile: site, position, cluster, silhouette, UMAP x/y/z, land cover %, NDVI
#   tiles.gpkg                the same as squares, to open in QGIS (EPSG:25831)
#   k_scan.png                elbow + silhouette for each k
#   umap_clusters.png         UMAP coloured by cluster; in-between tiles drawn as rings
#   umap_sites.png            UMAP coloured by site
#   umap_tiles.png            the tile images themselves placed on the UMAP map
#   cluster_examples.png      8 example tiles per cluster
#   cluster_profiles.csv/png  mean land cover % and NDVI per cluster (the "why it is here")
#   site_composition.csv/png  share of each cluster per site
#   map_<site>.png            the orthophoto with the cluster of every tile; in-between tiles hatched
#   features.npz              raw feature vectors (to re-run clustering without the model)
#   dendrogram.png            family tree of the clusters (Ward), with example tiles
#   stability.csv             K-Means repeated with new seeds / 90 % of tiles (ARI)
#   settings.json             settings, scores and library versions of the run
# One folder per model (dinov2\, resnet18\) + model_comparison.csv
# ==============================================================
import os, sys, glob, json, csv, time
from datetime import datetime
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

# --- 1. settings ---
GIS_DIR = r"C:\gis"
TRAIN_DIR = os.path.join(GIS_DIR, "egitim")           # one folder per site: rgb_2025.tif, irc_2025.tif, on_etiket.tif
CB_RGB = os.path.join(GIS_DIR, "inputs", "can_batllo_RGB_2025.tif")
CB_IRC = os.path.join(GIS_DIR, "inputs", "can_batllo_IRC_2025.tif")
CB_BOUNDARY = os.path.join(GIS_DIR, "inputs", "can_batllo_boundary_25831.gpkg")
CB_CLASSES_GLOB = os.path.join(GIS_DIR, "auto", "mat6_2025_*", "mat6_fused_classes.tif")   # newest is used

TILE_PX = 128            # 128 px x 0.25 m = 32 m tiles. 64 = 16 m (finer), 256 = 64 m (coarser)
MIN_INSIDE = 0.5         # Can Batlló: keep a tile if at least half of it is inside the site boundary
MAX_EMPTY = 0.3          # skip tiles with more than 30 % black / no-data pixels
MODELS = ["dinov2", "resnet18"]   # each gets its own results folder, then they are compared
                         # "dinov2"   = facebook/dinov2-small, self-supervised (learned without labels)
                         # "resnet18" = the course's CNN (Day 4: torchvision ResNet-18, ImageNet)
                         # "histogram"= colour histograms, no model (quick test)
STABILITY_RUNS = 10      # K-Means repeated with other seeds and on 90 % of the tiles
BATCH = 32
K_RANGE = range(4, 13)   # numbers of clusters to test
K_FIXED = 8              # set e.g. 7 to force k after looking at k_scan.png
IN_BETWEEN = 0.05        # silhouette below this = in-between tile
SEED = 42

CLASS_NAMES = {1: "trees", 2: "grass", 3: "bare_earth", 4: "water", 5: "impervious", 6: "buildings"}
OUT = os.path.join(GIS_DIR, "auto", "umap_" + datetime.now().strftime("%Y%m%d_%H%M%S"))


def log(*a):
    print(*a, flush=True)


# --- 2. read the sites ---
def read_raster(path):
    """Returns (array HxWxC or HxW, transform or None)."""
    try:
        import rasterio
        with rasterio.open(path) as src:
            arr = src.read()
            arr = arr[0] if arr.shape[0] == 1 else np.moveaxis(arr, 0, -1)
            return arr, src.transform, src.crs
    except ImportError:
        return np.array(Image.open(path)), None, None


def to_grid(path, ref_transform, ref_shape, ref_crs, nearest=True):
    """Reproject a raster onto the grid of the reference image (needed when sizes differ)."""
    import rasterio
    from rasterio.warp import reproject, Resampling
    with rasterio.open(path) as src:
        out = np.zeros((src.count,) + ref_shape, dtype=src.dtypes[0])
        for b in range(src.count):
            reproject(rasterio.band(src, b + 1), out[b], dst_transform=ref_transform, dst_crs=ref_crs,
                      resampling=Resampling.nearest if nearest else Resampling.bilinear)
    return out[0] if out.shape[0] == 1 else np.moveaxis(out, 0, -1)


def ndvi_of(irc):
    nir, red = irc[..., 0].astype("float32"), irc[..., 1].astype("float32")   # ICGC IRC: 1 NIR, 2 red, 3 green
    return (nir - red) / np.maximum(nir + red, 1)


def load_sites():
    sites = []
    for d in sorted(glob.glob(os.path.join(TRAIN_DIR, "*", ""))):
        name = os.path.basename(os.path.normpath(d))
        rgb_p = os.path.join(d, "rgb_2025.tif")
        if not os.path.exists(rgb_p):
            continue
        rgb, T, crs = read_raster(rgb_p)
        site = {"name": name, "rgb": rgb[..., :3], "T": T, "crs": crs, "inside": None, "classes": None, "ndvi": None}
        if os.path.exists(os.path.join(d, "on_etiket.tif")):
            site["classes"] = read_raster(os.path.join(d, "on_etiket.tif"))[0]
        if os.path.exists(os.path.join(d, "irc_2025.tif")):
            irc = read_raster(os.path.join(d, "irc_2025.tif"))[0]
            if irc.shape[:2] == rgb.shape[:2]:
                site["ndvi"] = ndvi_of(irc)
        sites.append(site)

    if os.path.exists(CB_RGB):
        rgb, T, crs = read_raster(CB_RGB)
        site = {"name": "can_batllo", "rgb": rgb[..., :3], "T": T, "crs": crs, "inside": None, "classes": None, "ndvi": None}
        runs = sorted(glob.glob(CB_CLASSES_GLOB))
        if runs:
            cls = read_raster(runs[-1])[0]
            if cls.shape == rgb.shape[:2]:
                site["classes"] = cls
        if T is not None:
            try:
                if os.path.exists(CB_IRC):
                    site["ndvi"] = ndvi_of(to_grid(CB_IRC, T, rgb.shape[:2], crs, nearest=False))
                import geopandas as gpd
                from rasterio import features
                b = gpd.read_file(CB_BOUNDARY).to_crs(crs)
                site["inside"] = features.geometry_mask(b.geometry, out_shape=rgb.shape[:2], transform=T, invert=True)
            except Exception as e:
                log("  Can Batlló boundary / NDVI skipped:", e)
        sites.append(site)
    return sites


def cut_tiles(sites):
    tiles, meta = [], []
    for s in sites:
        H, W = s["rgb"].shape[:2]
        n0 = len(tiles)
        for r in range(0, H - TILE_PX + 1, TILE_PX):
            for c in range(0, W - TILE_PX + 1, TILE_PX):
                img = s["rgb"][r:r + TILE_PX, c:c + TILE_PX]
                if (img.max(axis=2) < 8).mean() > MAX_EMPTY:
                    continue
                if s["inside"] is not None and s["inside"][r:r + TILE_PX, c:c + TILE_PX].mean() < MIN_INSIDE:
                    continue
                m = {"site": s["name"], "row": r, "col": c}
                if s["T"] is not None:
                    x0, y0 = s["T"] * (c, r)
                    x1, y1 = s["T"] * (c + TILE_PX, r + TILE_PX)
                    m.update(x_min=round(x0, 2), y_max=round(y0, 2), x_max=round(x1, 2), y_min=round(y1, 2))
                if s["classes"] is not None:
                    win = s["classes"][r:r + TILE_PX, c:c + TILE_PX]
                    valid = win[win > 0]
                    for k, v in CLASS_NAMES.items():
                        m[f"pct_{v}"] = round(100 * (valid == k).mean(), 1) if valid.size else np.nan
                if s["ndvi"] is not None:
                    m["ndvi_mean"] = round(float(s["ndvi"][r:r + TILE_PX, c:c + TILE_PX].mean()), 3)
                tiles.append(img)
                meta.append(m)
        log(f"  {s['name']}: {len(tiles) - n0} tiles")
    return np.stack(tiles), meta


# --- 3. features (no labels, no training) ---
def features_histogram(tiles):
    out = []
    for t in tiles:
        h = [np.histogram(t[..., b], bins=16, range=(0, 255))[0] for b in range(3)]
        g = np.abs(np.diff(t.mean(axis=2), axis=1)).mean()          # a little texture
        out.append(np.concatenate(h + [[g]]) / t[..., 0].size)
    return np.array(out, dtype="float32")


def features_resnet18_torchvision(tiles):
    """The course's way (Day 4, notebook 3): torchvision ResNet-18 with ImageNet weights, last layer removed."""
    import torch
    from torchvision.models import resnet18, ResNet18_Weights
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    weights = ResNet18_Weights.DEFAULT
    model = resnet18(weights=weights)
    model.fc = torch.nn.Identity()                      # 512 numbers per image instead of 1000 class scores
    model = model.to(dev).eval()
    prep = weights.transforms()
    log(f"  model torchvision ResNet-18 (ImageNet) on {dev}")
    feats = []
    with torch.no_grad():
        for i in range(0, len(tiles), BATCH):
            x = torch.stack([prep(Image.fromarray(t)) for t in tiles[i:i + BATCH]]).to(dev)
            feats.append(model(x).float().cpu().numpy())
    return np.concatenate(feats)


def features_model(tiles, model_name):
    import torch
    if model_name == "resnet18":
        try:
            return features_resnet18_torchvision(tiles)
        except ImportError:
            log("  torchvision not installed: loading ResNet-18 through transformers instead")
    from transformers import AutoImageProcessor, AutoModel
    name = {"dinov2": "facebook/dinov2-small", "resnet18": "microsoft/resnet-18"}[model_name]
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    log(f"  model {name} on {dev} (downloaded the first time)")
    proc = AutoImageProcessor.from_pretrained(name)
    model = AutoModel.from_pretrained(name, use_safetensors=True).to(dev).eval()
    feats = []
    with torch.no_grad():
        for i in range(0, len(tiles), BATCH):
            batch = proc(images=[Image.fromarray(t) for t in tiles[i:i + BATCH]], return_tensors="pt").to(dev)
            out = model(**batch)
            f = out.pooler_output
            feats.append(f.reshape(f.shape[0], -1).float().cpu().numpy())
            if i // BATCH % 10 == 0:
                log(f"    {min(i + BATCH, len(tiles))} / {len(tiles)}")
    return np.concatenate(feats)


# --- 4. clustering, silhouette, UMAP ---
def analyse(X):
    from sklearn.preprocessing import StandardScaler
    from sklearn.decomposition import PCA
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score, silhouette_samples
    Xs = StandardScaler().fit_transform(X)
    n_pc = min(50, Xs.shape[1], Xs.shape[0] - 1)
    pca = PCA(n_components=n_pc, random_state=SEED).fit(Xs)
    Z = pca.transform(Xs)
    log(f"  PCA: {n_pc} components keep {100 * pca.explained_variance_ratio_.sum():.0f} % of the variance")
    scan = []
    for k in K_RANGE:
        km = KMeans(n_clusters=k, n_init=10, random_state=SEED).fit(Z)
        scan.append({"k": k, "inertia": km.inertia_, "silhouette": silhouette_score(Z, km.labels_)})
        log(f"    k={k:2d}  silhouette={scan[-1]['silhouette']:.3f}")
    k = K_FIXED or max(scan, key=lambda r: r["silhouette"])["k"]
    km = KMeans(n_clusters=k, n_init=10, random_state=SEED).fit(Z)
    sil = silhouette_samples(Z, km.labels_)
    try:
        import umap
        U2 = umap.UMAP(n_components=2, n_neighbors=15, min_dist=0.1, random_state=SEED).fit_transform(Z)
        U3 = umap.UMAP(n_components=3, n_neighbors=15, min_dist=0.1, random_state=SEED).fit_transform(Z)
        method = "UMAP"
    except ImportError:
        from sklearn.manifold import TSNE
        log("  umap-learn not installed: using t-SNE (pip install umap-learn for UMAP)")
        U2 = TSNE(n_components=2, perplexity=30, random_state=SEED).fit_transform(Z)
        U3 = TSNE(n_components=3, perplexity=30, random_state=SEED).fit_transform(Z)
        method = "t-SNE"
    return k, km.labels_, sil, U2, U3, scan, method, Z, km


def stability(Z, labels, k):
    """Course checklist: good clusters survive a new random_state and dropping a few rows.
    Adjusted Rand index (ARI): 1 = identical grouping, 0 = no better than chance."""
    from sklearn.cluster import KMeans
    from sklearn.metrics import adjusted_rand_score
    rng = np.random.default_rng(SEED)
    rows = []
    for run in range(STABILITY_RUNS):
        seed_lab = KMeans(n_clusters=k, n_init=10, random_state=1000 + run).fit_predict(Z)
        keep = rng.choice(len(Z), size=int(0.9 * len(Z)), replace=False)
        sub = KMeans(n_clusters=k, n_init=10, random_state=SEED).fit(Z[keep])
        rows.append({"run": run, "ari_new_seed": round(adjusted_rand_score(labels, seed_lab), 3),
                     "ari_90pct_tiles": round(adjusted_rand_score(labels, sub.predict(Z)), 3)})
    with open(os.path.join(OUT, "stability.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    a = np.mean([r["ari_new_seed"] for r in rows]); b = np.mean([r["ari_90pct_tiles"] for r in rows])
    log(f"   stability (ARI, 1 = same clusters): new seed {a:.2f}, 90 % of tiles {b:.2f}")
    return round(float(a), 3), round(float(b), 3)


def dendrogram_fig(Z, labels, k, tiles, sil, col):
    """Course Day 3, 4.3 'a family tree': Ward linkage on the cluster centres, with example tiles,
    plus the agreement between K-Means and Ward clustering on all tiles (ARI)."""
    import matplotlib.pyplot as plt
    from scipy.cluster.hierarchy import linkage, dendrogram
    from sklearn.cluster import AgglomerativeClustering
    from sklearn.metrics import adjusted_rand_score
    centres = np.array([Z[labels == c].mean(axis=0) for c in range(k)])
    L = linkage(centres, method="ward")
    ward = AgglomerativeClustering(n_clusters=k, linkage="ward").fit_predict(Z)
    ari = adjusted_rand_score(labels, ward)
    fig = plt.figure(figsize=(max(8, 1.3 * k), 7))
    ax = fig.add_axes([0.05, 0.38, 0.9, 0.55])
    d = dendrogram(L, labels=[f"cluster {c}" for c in range(k)], ax=ax, color_threshold=0, above_threshold_color="black")
    ax.set_title(f"Family tree of the patch types (Ward on cluster centres). K-Means vs Ward on all tiles: ARI = {ari:.2f}",
                 fontsize=9)
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    order = [int(t.get_text().split()[-1]) for t in ax.get_xticklabels()]
    for t in ax.get_xticklabels():
        t.set_color(col[int(t.get_text().split()[-1])])
    n = len(order)
    for pos, c in enumerate(order):
        idx = np.where(labels == c)[0]
        idx = idx[np.argsort(-sil[idx])][:3]
        for j, i in enumerate(idx):
            a = fig.add_axes([0.05 + 0.9 * (pos + 0.1) / n, 0.25 - j * 0.115, 0.9 * 0.8 / n, 0.11])
            a.imshow(tiles[i]); a.set_xticks([]); a.set_yticks([])
            for s in a.spines.values():
                s.set_edgecolor(col[c]); s.set_linewidth(1.5)
    fig.savefig(os.path.join(OUT, "dendrogram.png"), dpi=160); plt.close(fig)
    log(f"   K-Means vs Ward agreement (ARI): {ari:.2f}")
    return round(float(ari), 3)


# --- 5. figures and tables ---
def figures(tiles, meta, k, labels, sil, U2, scan, method, sites):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.offsetbox import OffsetImage, AnnotationBbox
    cmap = plt.get_cmap("tab20" if k > 10 else "tab10")
    col = [cmap(i % cmap.N) for i in range(k)]
    between = sil < IN_BETWEEN
    site_names = sorted({m["site"] for m in meta})

    fig, ax = plt.subplots(1, 2, figsize=(11, 4))
    ax[0].plot([r["k"] for r in scan], [r["inertia"] for r in scan], "o-"); ax[0].set_title("Elbow (inertia)")
    ax[1].plot([r["k"] for r in scan], [r["silhouette"] for r in scan], "o-", color="tab:orange")
    ax[1].axvline(k, color="red", ls="--"); ax[1].set_title(f"Silhouette (chosen k = {k})")
    for a in ax: a.set_xlabel("k")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "k_scan.png"), dpi=150); plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 8))
    for c in range(k):
        m = (labels == c) & ~between
        ax.scatter(U2[m, 0], U2[m, 1], s=9, color=col[c], label=f"cluster {c}")
    ax.scatter(U2[between, 0], U2[between, 1], s=22, facecolors="none", edgecolors=[col[c] for c in labels[between]],
               linewidths=0.8, label=f"in-between (silhouette < {IN_BETWEEN})")
    ax.set_title(f"{method} of {len(tiles)} tiles ({TILE_PX * 0.25:.0f} m), coloured by cluster")
    ax.legend(markerscale=2, fontsize=8, loc="best"); ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "umap_clusters.png"), dpi=170); plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 8))
    scm = plt.get_cmap("tab20")
    for i, s in enumerate(site_names):
        m = np.array([mm["site"] == s for mm in meta])
        ax.scatter(U2[m, 0], U2[m, 1], s=9 if s != "can_batllo" else 22, color=scm(i % 20), label=s,
                   edgecolors="black" if s == "can_batllo" else "none", linewidths=0.4)
    ax.set_title(f"{method} coloured by site"); ax.legend(markerscale=2, fontsize=8)
    ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "umap_sites.png"), dpi=170); plt.close(fig)

    fig, ax = plt.subplots(figsize=(14, 14))
    rng = np.random.default_rng(SEED)
    show = rng.choice(len(tiles), size=min(600, len(tiles)), replace=False)
    ax.scatter(U2[:, 0], U2[:, 1], s=1, color="lightgrey")
    for i in show:
        ab = AnnotationBbox(OffsetImage(tiles[i], zoom=0.18), (U2[i, 0], U2[i, 1]), frameon=True,
                            bboxprops=dict(edgecolor=col[labels[i]], linewidth=1.2), pad=0.05)
        ax.add_artist(ab)
    ax.set_title(f"Tile images placed on the {method} map (frame colour = cluster)")
    ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "umap_tiles.png"), dpi=130); plt.close(fig)

    n_ex = 8
    fig, axes = plt.subplots(k, n_ex, figsize=(n_ex * 1.4, k * 1.5))
    axes = np.atleast_2d(axes)
    for c in range(k):
        idx = np.where(labels == c)[0]
        idx = idx[np.argsort(-sil[idx])][:n_ex]          # the most typical tiles of the cluster
        for j in range(n_ex):
            a = axes[c, j]; a.axis("off")
            if j < len(idx):
                a.imshow(tiles[idx[j]])
        axes[c, 0].set_title(f"cluster {c} (n={int((labels == c).sum())})", fontsize=8, loc="left", color=col[c])
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "cluster_examples.png"), dpi=150); plt.close(fig)

    # profiles: variables NOT used for clustering
    keys = [f"pct_{v}" for v in CLASS_NAMES.values()] + ["ndvi_mean"]
    rows = []
    for c in range(k):
        mm = [meta[i] for i in np.where(labels == c)[0]]
        row = {"cluster": c, "n_tiles": len(mm), "in_between_pct": round(100 * between[labels == c].mean(), 1),
               "mean_silhouette": round(float(sil[labels == c].mean()), 3)}
        for key in keys:
            vals = [m[key] for m in mm if key in m and not (isinstance(m[key], float) and np.isnan(m[key]))]
            row[key] = round(float(np.mean(vals)), 2) if vals else ""
        sites_c = {}
        for m in mm:
            sites_c[m["site"]] = sites_c.get(m["site"], 0) + 1
        row["main_sites"] = "; ".join(f"{s} {n}" for s, n in sorted(sites_c.items(), key=lambda t: -t[1])[:3])
        rows.append(row)
    with open(os.path.join(OUT, "cluster_profiles.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    cls_keys = [f"pct_{v}" for v in CLASS_NAMES.values()]
    if all(r[cls_keys[0]] != "" for r in rows):
        fig, ax = plt.subplots(figsize=(9, 0.5 * k + 1.5))
        ccol = {"pct_trees": "#2d6a2d", "pct_grass": "#9acd32", "pct_bare_earth": "#c8a165", "pct_water": "#3b82c4",
                "pct_impervious": "#9e9e9e", "pct_buildings": "#d9534f"}
        left = np.zeros(k)
        for key in cls_keys:
            v = np.array([float(r[key] or 0) for r in rows])
            ax.barh(range(k), v, left=left, color=ccol[key], label=key[4:]); left += v
        ax.set_yticks(range(k)); ax.set_yticklabels([f"cluster {c}" for c in range(k)]); ax.invert_yaxis()
        ax.set_xlabel("% of tile area (land-cover model, not used for clustering)")
        ax.legend(ncol=6, fontsize=7, loc="upper center", bbox_to_anchor=(0.5, -0.12))
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "cluster_profiles.png"), dpi=150); plt.close(fig)

    # site composition (level 2 preview)
    comp = []
    for s in site_names:
        m = np.array([mm["site"] == s for mm in meta])
        row = {"site": s, "n_tiles": int(m.sum()), "in_between_pct": round(100 * between[m].mean(), 1)}
        for c in range(k):
            row[f"cluster_{c}_pct"] = round(100 * (labels[m] == c).mean(), 1)
        comp.append(row)
    with open(os.path.join(OUT, "site_composition.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(comp[0].keys())); w.writeheader(); w.writerows(comp)
    fig, ax = plt.subplots(figsize=(10, 0.45 * len(comp) + 1.5))
    left = np.zeros(len(comp))
    for c in range(k):
        v = np.array([r[f"cluster_{c}_pct"] for r in comp])
        ax.barh(range(len(comp)), v, left=left, color=col[c], label=f"cluster {c}"); left += v
    ax.set_yticks(range(len(comp))); ax.set_yticklabels([r["site"] for r in comp]); ax.invert_yaxis()
    ax.set_xlabel("% of the site's tiles"); ax.legend(ncol=min(k, 7), fontsize=7, loc="upper center", bbox_to_anchor=(0.5, -0.1))
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "site_composition.png"), dpi=150); plt.close(fig)

    # maps: every tile's cluster on the orthophoto
    for s in sites:
        idx = [i for i, m in enumerate(meta) if m["site"] == s["name"]]
        if not idx:
            continue
        fig, ax = plt.subplots(figsize=(8, 8 * s["rgb"].shape[0] / s["rgb"].shape[1]))
        ax.imshow(s["rgb"])
        for i in idx:
            r, c = meta[i]["row"], meta[i]["col"]
            ax.add_patch(plt.Rectangle((c, r), TILE_PX, TILE_PX, facecolor=col[labels[i]], alpha=0.35,
                                       edgecolor=col[labels[i]], hatch="///" if between[i] else None, linewidth=0.6))
            ax.text(c + TILE_PX / 2, r + TILE_PX / 2, str(labels[i]), ha="center", va="center", fontsize=6, color="white")
        ax.set_title(f"{s['name']}: cluster per {TILE_PX * 0.25:.0f} m tile (hatched = in-between)", fontsize=9)
        ax.axis("off")
        fig.tight_layout(); fig.savefig(os.path.join(OUT, f"map_{s['name']}.png"), dpi=150); plt.close(fig)


def write_tables(meta, labels, sil, U2, U3, k):
    for i, m in enumerate(meta):
        m.update(cluster=int(labels[i]), silhouette=round(float(sil[i]), 3), in_between=int(sil[i] < IN_BETWEEN),
                 umap_x=round(float(U2[i, 0]), 3), umap_y=round(float(U2[i, 1]), 3),
                 umap3_x=round(float(U3[i, 0]), 3), umap3_y=round(float(U3[i, 1]), 3), umap3_z=round(float(U3[i, 2]), 3))
    fields = []
    for m in meta:
        fields += [f for f in m if f not in fields]
    with open(os.path.join(OUT, "tiles.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=fields); w.writeheader(); w.writerows(meta)
    if "x_min" in meta[0]:
        try:
            import geopandas as gpd
            from shapely.geometry import box
            g = gpd.GeoDataFrame(meta, geometry=[box(m["x_min"], m["y_min"], m["x_max"], m["y_max"]) for m in meta],
                                 crs="EPSG:25831")
            g.to_file(os.path.join(OUT, "tiles.gpkg"), layer="tiles", driver="GPKG")
        except Exception as e:
            log("  tiles.gpkg skipped:", e)


def versions():
    v = {"python": sys.version.split()[0]}
    for m in ["numpy", "sklearn", "umap", "scipy", "matplotlib", "torch", "torchvision", "transformers"]:
        try:
            v[m] = __import__(m).__version__
        except Exception:
            v[m] = "not installed"
    return v


def run_model(model_name, tiles, meta, sites, root):
    import copy
    global OUT
    OUT = os.path.join(root, model_name)
    os.makedirs(OUT, exist_ok=True)
    meta = copy.deepcopy(meta)
    log(f"\n=== {model_name} ===")
    log("2/5 features")
    X = features_histogram(tiles) if model_name == "histogram" else features_model(tiles, model_name)
    np.savez_compressed(os.path.join(OUT, "features.npz"), X=X)
    log(f"   {X.shape[1]} numbers per tile")
    log("3/5 clustering + silhouette + map")
    k, labels, sil, U2, U3, scan, method, Z, km = analyse(X)
    log(f"   k = {k}; in-between tiles: {(sil < IN_BETWEEN).sum()} of {len(sil)}")
    stab = stability(Z, labels, k)
    log("4/5 figures")
    figures(tiles, meta, k, labels, sil, U2, scan, method, sites)
    import matplotlib.pyplot as plt
    cmap = plt.get_cmap("tab20" if k > 10 else "tab10")
    ari_ward = dendrogram_fig(Z, labels, k, tiles, sil, [cmap(i % cmap.N) for i in range(k)])
    log("5/5 tables")
    write_tables(meta, labels, sil, U2, U3, k)
    summary = {"model": model_name, "tile_px": TILE_PX, "tile_m": TILE_PX * 0.25, "k": int(k),
               "k_range": list(K_RANGE), "silhouette_mean": round(float(sil.mean()), 3),
               "in_between_silhouette": IN_BETWEEN, "in_between_tiles": int((sil < IN_BETWEEN).sum()),
               "stability_ari_new_seed": stab[0], "stability_ari_90pct_tiles": stab[1],
               "kmeans_vs_ward_ari": ari_ward, "projection": method, "n_tiles": len(tiles),
               "sites": sorted({m["site"] for m in meta}), "seed": SEED, "versions": versions()}
    with open(os.path.join(OUT, "settings.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    return labels, summary


def main():
    t0 = time.time()
    root = OUT
    os.makedirs(root, exist_ok=True)
    log("1/5 reading sites")
    sites = load_sites()
    if not sites:
        sys.exit("No sites found in " + TRAIN_DIR)
    tiles, meta = cut_tiles(sites)
    log(f"   {len(tiles)} tiles of {TILE_PX} px from {len(sites)} sites")
    results = {}
    for m in MODELS:
        results[m] = run_model(m, tiles, meta, sites, root)
    if len(results) > 1:
        from sklearn.metrics import adjusted_rand_score
        names = list(results)
        rows = []
        for i, a in enumerate(names):
            s = results[a][1]
            row = {"model": a, "k": s["k"], "silhouette_mean": s["silhouette_mean"],
                   "in_between_tiles": s["in_between_tiles"], "stability_new_seed": s["stability_ari_new_seed"],
                   "stability_90pct": s["stability_ari_90pct_tiles"], "kmeans_vs_ward": s["kmeans_vs_ward_ari"]}
            for b in names:
                row[f"ari_vs_{b}"] = round(float(adjusted_rand_score(results[a][0], results[b][0])), 3)
            rows.append(row)
        with open(os.path.join(root, "model_comparison.csv"), "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
        log("\nModel comparison (higher stability = more trustworthy clusters; ari_vs = how alike two models group the tiles):")
        for r in rows:
            log("  ", r)
    log(f"Done in {time.time() - t0:.0f} s. Results: {root}")


if __name__ == "__main__":
    main()
