# p4d_landcover.py - land cover of each site with Ece's fine-tuned SegFormer (mat6, 6 material classes) + NDVI
# Same model, classes and NDVI as visual_reading/apply/ai_arazi.py (Can Batllo, validated 74.5 %, kappa 0.64),
# but image only: the height fusion needs DSM / DTM tiles that are not downloaded for the whole city yet.
# Fills core_template.json -> current_conditions.land_cover_pct and vegetation.ndvi_mean.
# Only sites of at least MIN_AREA_M2 are read (the website's default filter, chosen from the validation, 27 Nov).
# One small JSON per site in p4d_landcover\sites\ (a stopped run continues where it was).
import os, io, time
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from common import GIS_DIR, CRS, log, save_json, load_json

WMS = "https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms"
YEAR = 2025                     # the model was trained on ICGC 2025 imagery
RES = 0.25                      # m per pixel, as in training
MAX_PX = 5000                   # a site whose box is wider than this (1.25 km) is read at 0.5 m
MIN_AREA_M2 = 1000
NAMES = {1: "trees_shrubs", 2: "grass_herbaceous", 3: "bare_earth", 4: "water", 5: "impervious_surface", 6: "buildings"}
TILE, STRIDE = 512, 384
MEAN = np.array([0.485, 0.456, 0.406], "float32")[:, None, None]
STD = np.array([0.229, 0.224, 0.225], "float32")[:, None, None]


def getmap(layer, bbox, w, h, time_=None):
    import requests
    from PIL import Image
    p = {"SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "LAYERS": layer, "STYLES": "",
         "CRS": CRS, "BBOX": "%.2f,%.2f,%.2f,%.2f" % bbox, "WIDTH": w, "HEIGHT": h, "FORMAT": "image/jpeg"}
    if time_:
        p["TIME"] = str(time_)
    for k in range(4):
        try:
            r = requests.get(WMS, params=p, timeout=120)
            if "image" in r.headers.get("Content-Type", ""):
                return np.array(Image.open(io.BytesIO(r.content)).convert("RGB"))
            err = r.text[:200]
        except Exception as e:
            err = str(e)
        time.sleep(3 * (k + 1))
    raise RuntimeError(f"ICGC WMS failed ({layer}): {err}")


def download(job):
    """RGB + IRC of one site box, as H x W x 3 arrays."""
    minx, miny, maxx, maxy, res = job["box"]
    W, H = int(round((maxx - minx) / res)), int(round((maxy - miny) / res))
    out = {}
    for name, layer, t in (("rgb", "ortofoto_color_serie_anual", YEAR), ("irc", f"ortofoto_25cm_infraroig_{YEAR}", None)):
        img = np.zeros((H, W, 3), np.uint8)
        for r0 in range(0, H, 1000):
            for c0 in range(0, W, 1000):
                h, w = min(1000, H - r0), min(1000, W - c0)
                x0, y1 = minx + c0 * res, maxy - r0 * res
                img[r0:r0 + h, c0:c0 + w] = getmap(layer, (x0, y1 - h * res, x0 + w * res, y1), w, h, t)
        out[name] = img
    job.update(out)
    return job


def starts(n):
    s = list(range(0, max(n - TILE, 0) + 1, STRIDE))
    if s[-1] + TILE < n:
        s.append(n - TILE)
    return s


def run(ctx):
    import geopandas as gpd, torch, torch.nn.functional as F
    from rasterio import features
    from rasterio.transform import from_origin
    from transformers import SegformerForSemanticSegmentation
    out = os.path.join(ctx["out"], "p4d_landcover")
    os.makedirs(os.path.join(out, "sites"), exist_ok=True)
    model_dir = open(os.path.join(GIS_DIR, "models", "mat6_son.txt")).read().strip()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = SegformerForSemanticSegmentation.from_pretrained(model_dir, use_safetensors=True).eval().to(dev)
    log(f"   model {model_dir} on {dev}")
    s = gpd.read_file(ctx["sites_json_gpkg"], layer="sites").to_crs(CRS)
    s = s[s.geometry.area >= MIN_AREA_M2]
    jobs = []
    for _, r in s.iterrows():
        sid = r["site_key"]
        if os.path.exists(os.path.join(out, "sites", sid + ".json")):
            continue
        x0, y0, x1, y1 = r.geometry.bounds
        x0, y0, x1, y1 = np.floor(x0 / 2) * 2, np.floor(y0 / 2) * 2, np.ceil(x1 / 2) * 2, np.ceil(y1 / 2) * 2
        res = RES if max(x1 - x0, y1 - y0) / RES <= MAX_PX else RES * 2
        jobs.append({"sid": sid, "geom": r.geometry, "box": (x0, y0, x1, y1, res)})
    log(f"   {len(s)} sites >= {MIN_AREA_M2} m2, {len(s) - len(jobs)} already done, {len(jobs)} to read")
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:                       # downloads run while the model works
        for i, job in enumerate(ex.map(download, jobs)):
            x0, y0, x1, y1, res = job["box"]
            rgb, irc = job.pop("rgb"), job.pop("irc")
            H, W = rgb.shape[:2]
            T = from_origin(x0, y1, res, res)
            inside = features.geometry_mask([job["geom"]], out_shape=(H, W), transform=T, invert=True)
            x = ((rgb.transpose(2, 0, 1).astype("float32") / 255.0) - MEAN) / STD
            acc = np.zeros((6, H, W), np.float32)
            wsum = np.zeros((H, W), np.float32)
            wy = np.hanning(TILE + 2)[1:-1].astype("float32")
            with torch.inference_mode():
                for r0 in starts(H):
                    for c0 in starts(W):
                        t = torch.from_numpy(x[:, r0:r0 + TILE, c0:c0 + TILE].copy())[None].to(dev)
                        h, w = t.shape[2:]
                        p = F.interpolate(model(pixel_values=t).logits, size=(h, w), mode="bilinear",
                                          align_corners=False).softmax(1)[0].cpu().numpy()
                        win = np.outer(wy[:h] if h == TILE else np.ones(h, "float32"),
                                       wy[:w] if w == TILE else np.ones(w, "float32")) + 1e-3
                        acc[:, r0:r0 + h, c0:c0 + w] += p * win
                        wsum[r0:r0 + h, c0:c0 + w] += win
            cls = (acc / wsum).argmax(0) + 1
            nir, red = irc[..., 0].astype("float32"), irc[..., 1].astype("float32")
            ndvi = np.where(nir + red > 0, (nir - red) / np.maximum(nir + red, 1), np.nan)
            n_in = max(int(inside.sum()), 1)
            doc = {"land_cover_pct": {NAMES[k]: round(float((cls[inside] == k).sum()) / n_in * 100, 1) for k in NAMES},
                   "ndvi_mean": round(float(np.nanmean(ndvi[inside])), 3) if inside.any() else None,
                   "vegetated_pct": round(float((ndvi[inside] > 0).mean()) * 100, 1) if inside.any() else None,
                   "image": f"ICGC orthophoto {YEAR} RGB + infrared, {res} m", "model": os.path.basename(model_dir),
                   "fusion": "none (image only; height tiles not downloaded for the city)",
                   "provenance": "ai_detected",
                   "validation": "model validated at Can Batllo 2025: 74.5 %, kappa 0.64 (Ece, 20 Nov 2026); not validated per site"}
            save_json(doc, os.path.join(out, "sites", job["sid"] + ".json"))
            if (i + 1) % 25 == 0 or i + 1 == len(jobs):
                el = time.time() - t0
                log(f"   {i + 1} / {len(jobs)} sites · {el / 60:.0f} min · about {el / (i + 1) * (len(jobs) - i - 1) / 60:.0f} min left")
    ctx["landcover_dir"] = os.path.join(out, "sites")
