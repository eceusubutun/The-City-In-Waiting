# ==============================================================
# uvl_bcn.py  -  pipeline step 1 (detection): vacant / not vacant, fine-tuned for Barcelona
# v0.3, 22 Nov 2026 (OSM filter: + beach_resort, marina, buffered main roads and railways)
#
# Starts from the model trained on Hu & Zhuang (2024) (uvl_segformer.py) and fine-tunes it with
# Ece's hand-drawn Barcelona sites. Two classes only: 0 not vacant, 1 vacant (all five Hu classes merged).
# Categorising vacant land is step 2, not done here.
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_detection\uvl_bcn.py" veri                 -> downloads 1 m orthophoto tiles, builds masks
#   python "C:\gis\script\site_detection\uvl_bcn.py" egit                 -> fine-tunes (~10-15 min), prints before/after accuracy
#   python "C:\gis\script\site_detection\uvl_bcn.py" tespit "Sant Martí"   -> finds vacant sites in a place (district,
#                                                                           neighbourhood or city name)
#
# Labels (from C:\gis\inputs\my_sites.gpkg and check_squares.gpkg):
#   vacant polygons -> 1   (except condition = intact: an intact roof cannot be told from a used one -> ignored)
#   look-alike polygons -> 0
#   inside check squares marked "done": everything not drawn -> 0
#   everywhere else -> ignored (not drawn does not mean not vacant)
# Test set (never trained on): the done check squares + every 5th vacant site.
#
# Outputs:
#   C:\gis\egitim_uvl\tiles\*.npz                      Barcelona training / test tiles (512 m, 1 m per pixel)
#   C:\gis\models\uvl_bcn_<date>\  + uvl_bcn_son.txt   fine-tuned model, egitim_log.json (before/after scores)
#   C:\gis\auto\detect_<place>_<date>\                 detected_sites.gpkg (hand-over format), preview.png, summary.json
# ==============================================================
import os, sys, io, json, glob, time, random, unicodedata
from datetime import datetime
import numpy as np
from PIL import Image

GIS_DIR = r"C:\gis"
SITES = os.path.join(GIS_DIR, "inputs", "my_sites.gpkg")
SQUARES = os.path.join(GIS_DIR, "inputs", "check_squares.gpkg")
HU_PATCHES = os.path.join(GIS_DIR, "inputs", "uvl_hu2024", "patches")
WORK = os.path.join(GIS_DIR, "egitim_uvl")
TILES = os.path.join(WORK, "tiles")
CACHE = os.path.join(WORK, "wms_cache")
WMS = "https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms"
WMS_LAYER = "ortofoto_color_serie_anual"
YEAR = "2025"
RES, TILE = 1.0, 512                      # 1 m per pixel (the Hu dataset's resolution), 512 m tiles
IGNORE = 255
EPOCHS, BATCH, LR_ENC, LR_HEAD, SEED = 6, 4, 2e-5, 2e-4, 42
HU_PER_EPOCH, BCN_REPEAT = 500, 8         # each epoch: 500 random Hu patches + every Barcelona tile 8 times
MIN_AREA_M2 = 1000                        # detection: smallest site kept (0.1 ha)
THRESHOLD = 0.5                           # detection: vacant probability
MEAN = np.array([0.485, 0.456, 0.406], "float32")[:, None, None]
STD = np.array([0.229, 0.224, 0.225], "float32")[:, None, None]
USER_AGENT = "IAAC-MAA02-thesis-script (research)"
OVERPASS_SERVERS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
# land in active, open-air use: looks vacant from the air but is not (OSM context filter)
ACTIVE_USE = [
    'wr["leisure"~"^(park|garden|pitch|playground|sports_centre|stadium|golf_course|dog_park|track|recreation_ground|nature_reserve|beach_resort|marina)$"]',
    'wr["landuse"~"^(grass|recreation_ground|cemetery|railway|village_green|flowerbed)$"]',
    'wr["natural"~"^(beach|sand|water)$"]', 'wr["amenity"~"^(parking|school|grave_yard)$"]', 'wr["aeroway"]',
    'wr["highway"]["area"="yes"]', 'wr["place"="square"]',
    'wr["boundary"="protected_area"]',          # natural parks (Collserola) when a whole city is run
]
ROAD_RAIL_WIDTH = {"motorway": 12, "trunk": 12, "motorway_link": 7, "trunk_link": 7, "primary": 9, "primary_link": 6,
                   "secondary": 7, "tertiary": 6, "rail": 5, "light_rail": 4, "tram": 4}   # half-width (m) of the buffer
MAX_ACTIVE_SHARE = 0.5                    # a detected site that is more than half active-use land is removed


def log(*a):
    print(*a, flush=True)


def slug(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return "".join(c if c.isalnum() else "_" for c in t.lower()).strip("_")


def wms_tile(x0, y0):
    """RGB tile of TILE x TILE metres with lower-left corner (x0, y0), at RES m/px; cached."""
    import requests
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{int(x0)}_{int(y0)}.png")
    if os.path.exists(path):
        return np.array(Image.open(path).convert("RGB"))
    n = int(TILE / RES)
    for attempt in range(3):
        try:
            r = requests.get(WMS, params={
                "SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "LAYERS": WMS_LAYER, "STYLES": "",
                "CRS": "EPSG:25831", "BBOX": f"{x0},{y0},{x0 + TILE},{y0 + TILE}", "WIDTH": n, "HEIGHT": n,
                "FORMAT": "image/jpeg", "TIME": YEAR}, timeout=120, headers={"User-Agent": USER_AGENT})
            if "image" in r.headers.get("Content-Type", ""):
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
                img.save(path)
                return np.array(img)
            log("   ICGC answered:", r.text[:200])
        except Exception as e:
            log("   download failed, retrying:", e)
        time.sleep(3)
    raise SystemExit(f"Could not download tile {x0},{y0}")


def tile_transform(x0, y0):
    from rasterio.transform import from_origin
    return from_origin(x0, y0 + TILE, RES, RES)


def grid_keys(geom):
    x0, y0, x1, y1 = geom.bounds
    return {(int(np.floor(x / TILE) * TILE), int(np.floor(y / TILE) * TILE))
            for x in np.arange(np.floor(x0 / TILE) * TILE, x1, TILE)
            for y in np.arange(np.floor(y0 / TILE) * TILE, y1, TILE)}


# =============================================================
# 1. VERİ: Barcelona tiles + masks from the hand-drawn sites
# =============================================================
def step_veri():
    log("\n=== 1. VERİ ===")
    import geopandas as gpd
    from rasterio import features
    from shapely.geometry import box
    os.makedirs(TILES, exist_ok=True)
    sites = gpd.read_file(SITES, layer="sites").to_crs("EPSG:25831")
    sites = sites[sites.geometry.notna() & ~sites.geometry.is_empty].reset_index(drop=True)
    cond = sites.get("condition").fillna("") if "condition" in sites else ""
    vac = sites[(sites["label"].fillna("vacant") == "vacant") & (cond != "intact")]
    look = sites[sites["label"] == "not_vacant_lookalike"]
    ign = sites[(sites["label"].fillna("vacant") == "vacant") & (cond == "intact")]
    sq = gpd.read_file(SQUARES, layer="squares").to_crs("EPSG:25831") if os.path.exists(SQUARES) else None
    done = sq[sq["status"] == "done"] if sq is not None else gpd.GeoDataFrame(geometry=[], crs="EPSG:25831")
    log(f"  vacant {len(vac)} | look-alike {len(look)} | intact buildings ignored {len(ign)} | done squares {len(done)}")
    test_sites = vac.iloc[::5]                                     # every 5th site is kept for testing
    test_geoms = list(test_sites.geometry) + list(done.geometry)
    keys = set()
    for g in list(vac.geometry) + list(look.geometry) + list(done.geometry):
        keys |= grid_keys(g)
    log(f"  {len(keys)} tiles of {TILE} m to download (cached after the first time)")
    n_train = n_test = 0
    for i, (x0, y0) in enumerate(sorted(keys)):
        rgb = wms_tile(x0, y0)
        T = tile_transform(x0, y0)
        shape = rgb.shape[:2]
        lab = np.full(shape, IGNORE, np.uint8)
        tb = box(x0, y0, x0 + TILE, y0 + TILE)
        def burn(geoms, value):
            gs = [g for g in geoms if g.intersects(tb)]
            if gs:
                m = features.rasterize([(g, 1) for g in gs], out_shape=shape, transform=T, fill=0).astype(bool)
                lab[m] = value
        burn(done.geometry, 0)
        burn(look.geometry, 0)
        burn(vac.geometry, 1)
        burn(ign.geometry, IGNORE)
        if (lab != IGNORE).sum() < 500:
            continue
        is_test = any(g.intersects(tb) for g in test_geoms)
        n_test += is_test; n_train += not is_test
        np.savez_compressed(os.path.join(TILES, f"{'test' if is_test else 'train'}__{x0}_{y0}.npz"),
                            rgb=np.moveaxis(rgb, 2, 0), lab=lab)
        if (i + 1) % 20 == 0:
            log(f"   {i + 1}/{len(keys)}")
    log(f"  tiles: train {n_train} | test {n_test}  -> {TILES}")


# =============================================================
# 2. EĞİT: fine-tune to vacant / not vacant
# =============================================================
def to_binary_model(path6):
    import torch
    from transformers import SegformerForSemanticSegmentation
    model = SegformerForSemanticSegmentation.from_pretrained(path6, use_safetensors=True)
    old = model.decode_head.classifier
    if old.out_channels == 2:
        return model
    new = torch.nn.Conv2d(old.in_channels, 2, 1)
    with torch.no_grad():
        new.weight[0] = old.weight[0]; new.bias[0] = old.bias[0]                       # not vacant
        new.weight[1] = old.weight[1:].mean(0); new.bias[1] = old.bias[1:].max()      # the five vacant classes
    model.decode_head.classifier = new
    model.config.num_labels = 2
    model.config.id2label = {0: "not_vacant", 1: "vacant"}
    model.config.label2id = {"not_vacant": 0, "vacant": 1}
    return model


def predict_logits(model, rgb_chw, dev):
    import torch, torch.nn.functional as F
    mt, sd = torch.tensor(MEAN, device=dev), torch.tensor(STD, device=dev)
    x = (torch.from_numpy(rgb_chw.astype("float32") / 255.0).to(dev) - mt) / sd
    lg = model(pixel_values=x[None]).logits
    return F.interpolate(lg, size=rgb_chw.shape[1:], mode="bilinear", align_corners=False)[0]


def evaluate(model, files, dev, six_classes=False):
    import torch
    model.eval(); tp = fp = fn = tn = 0
    with torch.inference_mode():
        for f in files:
            d = np.load(f); lab = d["lab"]
            p = predict_logits(model, d["rgb"], dev).argmax(0).cpu().numpy()
            p = (p > 0) if six_classes else (p == 1)
            m = lab != IGNORE; t = lab[m] == 1; q = p[m]
            tp += int((t & q).sum()); fp += int((~t & q).sum()); fn += int((t & ~q).sum()); tn += int((~t & ~q).sum())
    prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    return {"vacant_iou": round(100 * tp / max(tp + fp + fn, 1), 1), "precision": round(100 * prec, 1),
            "recall": round(100 * rec, 1), "accuracy": round(100 * (tp + tn) / max(tp + fp + fn + tn, 1), 1),
            "labelled_pixels": tp + fp + fn + tn}


def augment(rgb, lab, rng):
    k = rng.integers(4)
    rgb, lab = np.rot90(rgb, k, (1, 2)), np.rot90(lab, k)
    if rng.random() < 0.5:
        rgb, lab = rgb[:, :, ::-1], lab[:, ::-1]
    x = rgb.astype("float32") / 255.0
    x = (x - x.mean()) * rng.uniform(0.85, 1.15) + x.mean() * rng.uniform(0.85, 1.15)
    return np.clip(x, 0, 1), lab.copy()


def step_egit():
    log("\n=== 2. EĞİT ===")
    import torch, torch.nn.functional as F
    from transformers import SegformerForSemanticSegmentation
    torch.manual_seed(SEED); rng = np.random.default_rng(SEED)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tr_bcn = sorted(glob.glob(os.path.join(TILES, "train__*.npz")))
    te_bcn = sorted(glob.glob(os.path.join(TILES, "test__*.npz")))
    hu = sorted(glob.glob(os.path.join(HU_PATCHES, "*.npz")))
    if not tr_bcn:
        sys.exit("No Barcelona tiles: run 'veri' first.")
    log(f"  Barcelona tiles: train {len(tr_bcn)} | test {len(te_bcn)} | Hu patches {len(hu)} | device {dev}")
    base = open(os.path.join(GIS_DIR, "models", "uvl_son.txt")).read().strip()
    m6 = SegformerForSemanticSegmentation.from_pretrained(base, use_safetensors=True).to(dev)
    before = evaluate(m6, te_bcn, dev, six_classes=True) if te_bcn else {}
    log("  BEFORE (Hu model, no Barcelona data):", before)
    del m6
    model = to_binary_model(base).to(dev)
    head = [p for n, p in model.named_parameters() if n.startswith("decode_head")]
    enc = [p for n, p in model.named_parameters() if not n.startswith("decode_head")]
    opt = torch.optim.AdamW([{"params": enc, "lr": LR_ENC}, {"params": head, "lr": LR_HEAD}], weight_decay=0.01)
    crit = torch.nn.CrossEntropyLoss(weight=torch.tensor([0.6, 1.4], device=dev), ignore_index=IGNORE)
    use_amp = dev == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    mt, sd = torch.tensor(MEAN, device=dev), torch.tensor(STD, device=dev)
    out = os.path.join(GIS_DIR, "models", "uvl_bcn_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    log_rows, best, t0 = [], -1, time.time()
    for ep in range(1, EPOCHS + 1):
        items = [(f, True) for f in rng.choice(hu, size=min(HU_PER_EPOCH, len(hu)), replace=False)] + \
                [(f, False) for f in tr_bcn] * BCN_REPEAT
        order = rng.permutation(len(items)); model.train(); losses = []
        for i in range(0, len(order), BATCH):
            xs, ys = [], []
            for j in order[i:i + BATCH]:
                f, is_hu = items[j]; d = np.load(f); lab = d["lab"]
                if is_hu:
                    lab = (lab > 0).astype(np.uint8)
                x, y = augment(d["rgb"], lab, rng); xs.append(x); ys.append(y)
            x = (torch.from_numpy(np.stack(xs)).to(dev) - mt) / sd
            y = torch.from_numpy(np.stack(ys).astype(np.int64)).to(dev)
            with torch.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                lg = F.interpolate(model(pixel_values=x).logits, size=y.shape[1:], mode="bilinear", align_corners=False)
                loss = crit(lg.float(), y)
            opt.zero_grad(); scaler.scale(loss).backward(); scaler.step(opt); scaler.update()
            losses.append(loss.item())
        row = {"epoch": ep, "loss": round(float(np.mean(losses)), 4)}
        if te_bcn:
            row.update(evaluate(model, te_bcn, dev))
        score = row.get("vacant_iou", -row["loss"])
        if score > best:
            best = score; model.save_pretrained(out); row["saved"] = 1
        log_rows.append(row)
        log(f"  epoch {ep}/{EPOCHS} {row}  ({time.time() - t0:.0f} s)")
    with open(os.path.join(out, "egitim_log.json"), "w", encoding="utf-8") as fh:
        json.dump({"base_model": base, "classes": ["not_vacant", "vacant"], "before": before, "log": log_rows,
                   "train_tiles": len(tr_bcn), "test_tiles": len(te_bcn), "hu_per_epoch": HU_PER_EPOCH,
                   "bcn_repeat": BCN_REPEAT}, fh, indent=2)
    with open(os.path.join(GIS_DIR, "models", "uvl_bcn_son.txt"), "w") as fh:
        fh.write(out)
    best_row = max(log_rows, key=lambda r: r.get("vacant_iou", -1))
    log(f"\n  BEFORE: {before}\n  AFTER (best epoch {best_row['epoch']}): "
        f"{ {k: best_row[k] for k in ('vacant_iou', 'precision', 'recall', 'accuracy') if k in best_row} }")
    log("  model saved:", out)


# =============================================================
# 3. TESPİT: find vacant sites in a named place
# =============================================================
def place_boundary(name):
    import requests, geopandas as gpd
    q = name if "barcelona" in name.lower() else f"{name}, Barcelona"
    r = requests.get("https://nominatim.openstreetmap.org/search",
                     params={"q": q, "format": "geojson", "polygon_geojson": 1, "limit": 5},
                     headers={"User-Agent": USER_AGENT}, timeout=60).json()
    feats = [f for f in r.get("features", []) if f["geometry"]["type"] in ("Polygon", "MultiPolygon")]
    if not feats:
        sys.exit(f"No area found for '{q}'. Try another spelling (e.g. 'Sant Martí', 'el Poblenou', 'Sants-Montjuïc').")
    g = gpd.GeoDataFrame.from_features(feats[:1], crs="EPSG:4326").to_crs("EPSG:25831")
    log(f"  area: {feats[0]['properties'].get('display_name', q)[:90]}  ({g.area.iloc[0] / 1e6:.2f} km2)")
    return g


def osm_active_use(area_gdf):
    """OSM polygons of open-air land in active use, for the area (EPSG:25831)."""
    import requests, geopandas as gpd
    from shapely.geometry import Polygon, LineString
    from shapely.ops import polygonize, unary_union
    b = area_gdf.to_crs("EPSG:4326").total_bounds
    bbox = f"{b[1]:.5f},{b[0]:.5f},{b[3]:.5f},{b[2]:.5f}"
    q = "[out:json][timeout:120];(" + "".join(f"{p}({bbox});" for p in ACTIVE_USE) + ");out tags geom;"
    data = None
    for attempt in range(2):
        for url in OVERPASS_SERVERS:
            try:
                data = requests.post(url, data={"data": q}, headers={"User-Agent": USER_AGENT}, timeout=180).json()
                break
            except Exception as e:
                log("   Overpass failed:", url, e); time.sleep(10)
        if data:
            break
    if not data:
        log("   OSM context filter skipped (Overpass not reachable)")
        return None
    polys = []
    for el in data.get("elements", []):
        if el["type"] == "way" and el.get("geometry"):
            pts = [(p["lon"], p["lat"]) for p in el["geometry"]]
            if len(pts) >= 4 and pts[0] == pts[-1]:
                polys.append(Polygon(pts).buffer(0))
        elif el["type"] == "relation":
            lines = [LineString([(p["lon"], p["lat"]) for p in m["geometry"]]) for m in el.get("members", [])
                     if m.get("role", "outer") == "outer" and len(m.get("geometry") or []) >= 2]
            polys += list(polygonize(unary_union(lines))) if lines else []
    g = gpd.GeoDataFrame(geometry=polys, crs="EPSG:4326").to_crs("EPSG:25831") if polys else None
    # roads and railways (lines): buffered to their width, so they split merged detections
    ql = ("[out:json][timeout:120];(" +
          f'way["highway"~"^({"|".join(k for k in ROAD_RAIL_WIDTH if k not in ("rail", "light_rail", "tram"))})$"]["tunnel"!="yes"]({bbox});' +
          f'way["railway"~"^(rail|light_rail|tram)$"]["tunnel"!="yes"]({bbox});' + ");out tags geom;")
    lines = []
    for url in OVERPASS_SERVERS:
        try:
            dl = requests.post(url, data={"data": ql}, headers={"User-Agent": USER_AGENT}, timeout=180).json()
            for el in dl.get("elements", []):
                t = el.get("tags", {}); kind = t.get("highway") or t.get("railway")
                if el.get("geometry") and kind in ROAD_RAIL_WIDTH:
                    lines.append((LineString([(p["lon"], p["lat"]) for p in el["geometry"]]), ROAD_RAIL_WIDTH[kind]))
            break
        except Exception as e:
            log("   Overpass (roads) failed:", url, e); time.sleep(10)
    if lines:
        lg = gpd.GeoDataFrame({"w": [w for _, w in lines]}, geometry=[l for l, _ in lines], crs="EPSG:4326").to_crs("EPSG:25831")
        lg["geometry"] = lg.geometry.buffer(lg["w"], cap_style=2)
        g = pd_concat(g, lg[["geometry"]])
    if g is None or g.empty:
        return None
    log(f"   OSM active-use areas: {len(polys)} polygons + {len(lines)} roads/railways")
    return g


def pd_concat(a, b):
    import pandas as pd, geopandas as gpd
    if a is None:
        return b
    return gpd.GeoDataFrame(pd.concat([a[["geometry"]], b[["geometry"]]], ignore_index=True), geometry="geometry", crs=a.crs)


def step_tespit(name):
    log(f"\n=== 3. TESPİT: {name} ===")
    import torch, geopandas as gpd
    from rasterio import features
    from rasterio.transform import from_origin
    from scipy import ndimage
    from shapely.ops import unary_union
    from transformers import SegformerForSemanticSegmentation
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    mp = open(os.path.join(GIS_DIR, "models", "uvl_bcn_son.txt")).read().strip()
    model = SegformerForSemanticSegmentation.from_pretrained(mp, use_safetensors=True).eval().to(dev)
    area = place_boundary(name)
    geom = area.geometry.iloc[0]
    x0, y0, x1, y1 = geom.bounds
    gx0, gy0 = np.floor(x0 / TILE) * TILE, np.floor(y0 / TILE) * TILE
    nx, ny = int(np.ceil((x1 - gx0) / TILE)), int(np.ceil((y1 - gy0) / TILE))
    n = int(TILE / RES)
    prob = np.zeros((ny * n, nx * n), np.float32)
    rgb_all = np.zeros((ny * n, nx * n, 3), np.uint8)
    log(f"  {nx * ny} tiles of {TILE} m")
    with torch.inference_mode():
        for i in range(nx):
            for j in range(ny):
                tx, ty = gx0 + i * TILE, gy0 + j * TILE
                rgb = wms_tile(tx, ty)
                p = torch.softmax(predict_logits(model, np.moveaxis(rgb, 2, 0), dev), 0)[1].cpu().numpy()
                r0 = (ny - 1 - j) * n
                prob[r0:r0 + n, i * n:(i + 1) * n] = p
                rgb_all[r0:r0 + n, i * n:(i + 1) * n] = rgb
    T = from_origin(gx0, gy0 + ny * TILE, RES, RES)
    inside = features.rasterize([(geom, 1)], out_shape=prob.shape, transform=T, fill=0).astype(bool)
    mask = (prob >= THRESHOLD) & inside
    mask = ndimage.binary_opening(mask, iterations=2)
    mask = ndimage.binary_closing(mask, iterations=2)
    lab, _ = ndimage.label(mask)
    rows = []
    for g, v in features.shapes(lab.astype(np.int32), mask=mask, transform=T):
        from shapely.geometry import shape
        poly = shape(g)
        if poly.area < MIN_AREA_M2:
            continue
        pm = features.rasterize([(poly, 1)], out_shape=prob.shape, transform=T, fill=0).astype(bool)
        rows.append({"geometry": poly.simplify(1.5), "score": round(float(prob[pm].mean()), 3)})
    out = os.path.join(GIS_DIR, "auto", f"detect_{slug(name)}_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    import rasterio                                                    # vacant-probability raster (0-250 = 0-1), for per-site values later
    with rasterio.open(os.path.join(out, "prob.tif"), "w", driver="GTiff", height=prob.shape[0], width=prob.shape[1], count=1,
                       dtype="uint8", crs="EPSG:25831", transform=T, compress="deflate", nodata=255) as ds:
        ds.write(np.where(inside, np.round(prob * 250), 255).astype(np.uint8), 1)
    today = datetime.now().strftime("%Y-%m-%d")
    det = gpd.GeoDataFrame([{
        "site_id": f"D_{k + 1:03d}", "name": "", "label": "vacant", "type_v5": None, "sub_type": None, "status": None,
        "condition": None, "confidence": "model", "notes": f"vacant probability {r['score']}", "source": "model",
        "drawn_by": os.path.basename(mp), "image_year": int(YEAR), "date": today,
        "area_m2": round(r["geometry"].area, 0), "score": r["score"], "geometry": r["geometry"]}
        for k, r in enumerate(sorted(rows, key=lambda r: -r["geometry"].area))],
        geometry="geometry", crs="EPSG:25831") if rows else gpd.GeoDataFrame(geometry=[], crs="EPSG:25831")
    raw = det.copy()
    removed = 0
    if len(det):
        active = osm_active_use(area)
        if active is not None:
            act = active.geometry.union_all() if hasattr(active.geometry, "union_all") else active.unary_union
            keep, geoms, notes = [], [], []
            for k, r in det.iterrows():
                share = r.geometry.intersection(act).area / r.geometry.area
                rest = r.geometry.difference(act)
                parts = [p for p in getattr(rest, "geoms", [rest]) if p.area >= MIN_AREA_M2] if not rest.is_empty else []
                if share > MAX_ACTIVE_SHARE or not parts:
                    removed += 1
                    continue
                keep.append(k)
                geoms.append(unary_union(parts) if len(parts) > 1 else parts[0])
                notes.append(f"{r['notes']}; OSM active-use overlap {round(100 * share)}%")
            det = det.loc[keep].copy()
            det["notes"] = notes
            det["geometry"] = gpd.GeoSeries(geoms, index=det.index, crs="EPSG:25831")
            det = det.explode(index_parts=False).reset_index(drop=True)          # split pieces become separate sites
            det = det[det.area >= MIN_AREA_M2].sort_values("area_m2", ascending=False).reset_index(drop=True)
            det["site_id"] = [f"D_{k + 1:03d}" for k in range(len(det))]
            det["area_m2"] = det.area.round(0)
            log(f"  OSM filter: {removed} of {len(raw)} detections removed (parks, beaches, pitches, rail ...)")
        if len(det):
            det.to_file(os.path.join(out, "detected_sites.gpkg"), layer="sites", driver="GPKG")
        raw.to_file(os.path.join(out, "detected_sites.gpkg"), layer="sites_before_filter", driver="GPKG")
    area.to_file(os.path.join(out, "detected_sites.gpkg"), layer="area", driver="GPKG")
    prev = rgb_all.copy()
    if len(det):
        kept = features.rasterize([(g, 1) for g in det.geometry], out_shape=prob.shape, transform=T, fill=0).astype(bool)
    else:
        kept = np.zeros_like(mask)
    gone = mask & ~kept
    prev[gone] = (0.6 * prev[gone] + 0.4 * np.array([90, 90, 255])).astype(np.uint8)       # blue = removed by OSM filter
    prev[kept] = (0.45 * prev[kept] + 0.55 * np.array([255, 60, 140])).astype(np.uint8)    # pink = kept
    prev[~inside] = (prev[~inside] * 0.35).astype(np.uint8)
    im = Image.fromarray(prev)
    if max(im.size) > 4000:
        im.thumbnail((4000, 4000))
    im.save(os.path.join(out, "preview.png"))
    summary = {"place": name, "model": mp, "threshold": THRESHOLD, "min_area_m2": MIN_AREA_M2,
               "area_km2": round(geom.area / 1e6, 2), "n_detections_before_filter": len(raw),
               "removed_by_osm_filter": removed, "n_sites": len(det),
               "vacant_ha": round(float(det.area.sum()) / 1e4, 1) if len(det) else 0, "date": today}
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, ensure_ascii=False)
    log(f"  {summary}\n  results: {out}")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "veri":
        step_veri()
    elif step == "egit":
        step_egit()
    elif step == "tespit" and len(sys.argv) > 2:
        step_tespit(" ".join(sys.argv[2:]))
    else:
        print('Usage: python uvl_bcn.py veri | egit | tespit "<place name>"')
