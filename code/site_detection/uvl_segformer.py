# ==============================================================
# uvl_segformer.py  -  site detection: vacant-land segmentation, starting from a published dataset
# v0.1, 20 Nov 2026
#
# Dataset: Hu & Zhuang (2024) "Large-Scale Spatial-Temporal Identification of Urban Vacant Land and
#          Informal Green Spaces Using Semantic Segmentation", Remote Sensing 16(2), 216.
#          86 images of Hangzhou, 2048 x 2048 px at 1 m, LabelMe polygons, 5 vacant-land classes:
#          BL bare land | VW vegetated wasteland (informal green space) | LUD land under construction |
#          LWG derelict land with garbage | AM abandoned mining land.   Everything else = not vacant.
#          Images from Bigemap; used here for academic research only, with citation.
#
# Run (Anaconda Prompt, one step at a time):
#   conda activate thesis-ai
#   python "C:\gis\script\site_detection\uvl_segformer.py" veri      -> polygons to masks, 512 px patches  (~1 min)
#   python "C:\gis\script\site_detection\uvl_segformer.py" egit      -> fine-tunes SegFormer-B2           (~20-40 min, GPU)
#   python "C:\gis\script\site_detection\uvl_segformer.py" uygula    -> runs the model on Barcelona sites  (~1 min)
#
# The model starts from the OpenEarthMap SegFormer-B2 we already use (aerial images), not from scratch.
# Barcelona orthophotos are 25 cm; they are averaged to 1 m before prediction, the dataset's resolution.
#
# Outputs:
#   C:\gis\inputs\uvl_hu2024\patches\*.npz            training patches
#   C:\gis\models\uvl_<date_time>\                    model + egitim_log.json (IoU per class every 2 epochs)
#   C:\gis\models\uvl_son.txt                         path of the newest model
#   C:\gis\auto\uvl_bcn_<date_time>\                  per site: <site>_uvl.png (photo | prediction), <site>_uvl.tif,
#                                                     uvl_summary.csv (% of each class per site)
# ==============================================================
import os, sys, glob, json, time, random
from datetime import datetime
import numpy as np
from PIL import Image, ImageDraw

Image.MAX_IMAGE_PIXELS = None

# --- settings ---
GIS_DIR = r"C:\gis"
DATA = os.path.join(GIS_DIR, "inputs", "uvl_hu2024")
PATCHES = os.path.join(DATA, "patches")
BASE_MODEL = os.path.join(GIS_DIR, "models", "oem_segformer_b2")
CLASSES = ["not_vacant", "bare_land", "vegetated_wasteland", "under_construction", "derelict_garbage", "abandoned_mining"]
CODES = {"BL": 1, "VW": 2, "LUD": 3, "LWG": 4, "AM": 5}
COLORS = {1: (230, 180, 60), 2: (60, 200, 60), 3: (60, 120, 230), 4: (220, 40, 40), 5: (160, 60, 200)}
PATCH = 512
VAL_SHARE = 0.12          # share of the 86 images kept aside for checking (whole images, not patches)
EPOCHS, BATCH, LR_ENC, LR_HEAD, SEED = 20, 4, 3e-5, 3e-4, 42
MEAN = np.array([0.485, 0.456, 0.406], "float32")[:, None, None]
STD = np.array([0.229, 0.224, 0.225], "float32")[:, None, None]
# Barcelona sites to test (25 cm RGB, averaged to 1 m)
BCN_SITES = {os.path.basename(os.path.dirname(p)): p for p in sorted(glob.glob(os.path.join(GIS_DIR, "egitim", "*", "rgb_2025.tif")))}
BCN_SITES["can_batllo"] = os.path.join(GIS_DIR, "inputs", "can_batllo_RGB_2025.tif")
SRC_RES, DST_RES = 0.25, 1.0


# =============================================================
# 1. VERİ: LabelMe polygons -> masks -> 512 px patches
# =============================================================
def step_veri():
    print("\n=== 1. VERİ ===")
    os.makedirs(PATCHES, exist_ok=True)
    files = sorted(glob.glob(os.path.join(DATA, "annotations", "*.json")))
    if not files:
        sys.exit("No annotations in " + DATA)
    counts, n = np.zeros(6, np.int64), 0
    for f in files:
        j = json.load(open(f, encoding="utf-8"))
        img = np.array(Image.open(os.path.join(DATA, "images", j["imagePath"])).convert("RGB"))
        mask = Image.new("L", (img.shape[1], img.shape[0]), 0)
        draw = ImageDraw.Draw(mask)
        for s in j["shapes"]:                                   # draw in a fixed order so overlaps are stable
            if s["label"] in CODES and len(s["points"]) > 2:
                draw.polygon([tuple(p) for p in s["points"]], fill=CODES[s["label"]])
        mask = np.array(mask)
        counts += np.bincount(mask.ravel(), minlength=6)
        name = os.path.splitext(j["imagePath"])[0]
        for r in range(0, img.shape[0] - PATCH + 1, PATCH):
            for c in range(0, img.shape[1] - PATCH + 1, PATCH):
                np.savez_compressed(os.path.join(PATCHES, f"{name}__{r}_{c}.npz"),
                                    rgb=np.moveaxis(img[r:r + PATCH, c:c + PATCH], 2, 0), lab=mask[r:r + PATCH, c:c + PATCH])
                n += 1
    share = counts / counts.sum()
    print(f"  {len(files)} images -> {n} patches of {PATCH} px")
    print("  pixel share (%):", {c: round(100 * s, 2) for c, s in zip(CLASSES, share)})


# =============================================================
# 2. EĞİT: fine-tune SegFormer-B2 (OpenEarthMap start)
# =============================================================
def augment(rgb, lab, rng):
    k = rng.integers(4)
    rgb, lab = np.rot90(rgb, k, (1, 2)), np.rot90(lab, k)
    if rng.random() < 0.5:
        rgb, lab = rgb[:, :, ::-1], lab[:, ::-1]
    x = rgb.astype("float32") / 255.0
    x = (x - x.mean()) * rng.uniform(0.85, 1.15) + x.mean() * rng.uniform(0.85, 1.15)   # contrast + brightness
    return np.clip(x, 0, 1), lab.copy()


def step_egit():
    print("\n=== 2. EĞİT ===")
    import torch, torch.nn.functional as F
    from transformers import SegformerForSemanticSegmentation
    torch.manual_seed(SEED); rng = np.random.default_rng(SEED); random.seed(SEED)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    files = sorted(glob.glob(os.path.join(PATCHES, "*.npz")))
    if not files:
        sys.exit("No patches: run the 'veri' step first.")
    images = sorted({os.path.basename(f).split("__")[0] for f in files})
    val_imgs = set(random.Random(SEED).sample(images, max(1, round(VAL_SHARE * len(images)))))
    tr = [f for f in files if os.path.basename(f).split("__")[0] not in val_imgs]
    va = [f for f in files if os.path.basename(f).split("__")[0] in val_imgs]
    print(f"  train patches {len(tr)} | check patches {len(va)} from {len(val_imgs)} images | device {dev}")
    load = lambda f: (np.load(f)["rgb"], np.load(f)["lab"])

    model = SegformerForSemanticSegmentation.from_pretrained(
        BASE_MODEL, num_labels=len(CLASSES), id2label={i: c for i, c in enumerate(CLASSES)},
        label2id={c: i for i, c in enumerate(CLASSES)}, ignore_mismatched_sizes=True).to(dev)

    cnt = np.zeros(len(CLASSES))
    for f in tr:
        cnt += np.bincount(np.load(f)["lab"].ravel(), minlength=len(CLASSES))
    freq = cnt / cnt.sum()
    wts = np.clip(np.sqrt(np.median(freq) / np.maximum(freq, 1e-9)), 0.5, 4.0)
    print("  class weights:", {c: round(float(w), 2) for c, w in zip(CLASSES, wts)})
    crit = torch.nn.CrossEntropyLoss(weight=torch.tensor(wts, dtype=torch.float32, device=dev))
    head = [p for n, p in model.named_parameters() if n.startswith("decode_head")]
    enc = [p for n, p in model.named_parameters() if not n.startswith("decode_head")]
    opt = torch.optim.AdamW([{"params": enc, "lr": LR_ENC}, {"params": head, "lr": LR_HEAD}], weight_decay=0.01)
    steps = EPOCHS * ((len(tr) + BATCH - 1) // BATCH)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: (1 - s / steps) ** 0.9)
    use_amp = dev == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    mt, sd = torch.tensor(MEAN, device=dev), torch.tensor(STD, device=dev)
    K = len(CLASSES)

    def evaluate():
        model.eval(); conf = np.zeros((K, K), np.int64)
        with torch.inference_mode():
            for f in va:
                rgb, lab = load(f)
                x = (torch.from_numpy(rgb.astype("float32") / 255.0).to(dev) - mt) / sd
                lg = model(pixel_values=x[None]).logits
                p = F.interpolate(lg, size=lab.shape, mode="bilinear", align_corners=False).argmax(1)[0].cpu().numpy()
                conf += np.bincount(lab.ravel().astype(int) * K + p.ravel(), minlength=K * K).reshape(K, K)
        iou = [conf[i, i] / (conf[i].sum() + conf[:, i].sum() - conf[i, i]) if conf[i].sum() else np.nan for i in range(K)]
        vac_true, vac_pred = conf[1:].sum(), conf[:, 1:].sum()             # all vacant classes merged
        vac_tp = conf[1:, 1:].sum()
        return iou, float(vac_tp / (vac_true + vac_pred - vac_tp)), float(vac_tp / max(vac_pred, 1)), float(vac_tp / max(vac_true, 1))

    out = os.path.join(GIS_DIR, "models", "uvl_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    best, log, t0 = -1, [], time.time()
    for ep in range(1, EPOCHS + 1):
        model.train(); order = rng.permutation(len(tr)); losses = []
        for i in range(0, len(order), BATCH):
            xs, ys = zip(*[augment(*load(tr[j]), rng) for j in order[i:i + BATCH]])
            x = (torch.from_numpy(np.stack(xs)).to(dev) - mt) / sd
            y = torch.from_numpy(np.stack(ys).astype(np.int64)).to(dev)
            with torch.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                lg = F.interpolate(model(pixel_values=x).logits, size=y.shape[1:], mode="bilinear", align_corners=False)
                loss = crit(lg.float(), y)
            opt.zero_grad(); scaler.scale(loss).backward(); scaler.step(opt); scaler.update(); sched.step()
            losses.append(loss.item())
        row = {"epoch": ep, "loss": round(float(np.mean(losses)), 4)}
        if ep % 2 == 0 or ep == EPOCHS:
            iou, vac_iou, vac_prec, vac_rec = evaluate()
            miou = float(np.nanmean(iou))
            row.update({"miou": round(100 * miou, 1), "vacant_iou": round(100 * vac_iou, 1),
                        "vacant_precision": round(100 * vac_prec, 1), "vacant_recall": round(100 * vac_rec, 1),
                        **{f"iou_{c}": (round(100 * v, 1) if v == v else None) for c, v in zip(CLASSES, iou)}})
            if miou > best:
                best = miou; model.save_pretrained(out); row["saved"] = 1
        log.append(row)
        print(f"  epoch {ep:2d}/{EPOCHS}  loss {row['loss']:.3f}" +
              (f"  | mIoU {row['miou']}%  vacant IoU {row['vacant_iou']}% (precision {row['vacant_precision']}, recall {row['vacant_recall']})"
               if "miou" in row else "") + ("  * best" if row.get("saved") else "") + f"  ({time.time() - t0:.0f} s)", flush=True)
    with open(os.path.join(out, "egitim_log.json"), "w", encoding="utf-8") as f:
        json.dump({"dataset": "Hu & Zhuang 2024, Remote Sensing 16(2) 216", "base_model": BASE_MODEL, "classes": CLASSES,
                   "val_images": sorted(val_imgs), "epochs": EPOCHS, "batch": BATCH, "lr_encoder": LR_ENC,
                   "lr_head": LR_HEAD, "class_weights": [round(float(w), 3) for w in wts], "log": log}, f, indent=2)
    with open(os.path.join(GIS_DIR, "models", "uvl_son.txt"), "w") as f:
        f.write(out)
    print("  model saved:", out)


# =============================================================
# 3. UYGULA: Barcelona sites (25 cm -> 1 m)
# =============================================================
def step_uygula():
    print("\n=== 3. UYGULA (Barcelona) ===")
    import torch, torch.nn.functional as F
    from transformers import SegformerForSemanticSegmentation
    import rasterio
    from rasterio.transform import Affine
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    mp = open(os.path.join(GIS_DIR, "models", "uvl_son.txt")).read().strip()
    model = SegformerForSemanticSegmentation.from_pretrained(mp, use_safetensors=True).eval().to(dev)
    print("  model:", mp)
    out = os.path.join(GIS_DIR, "auto", "uvl_bcn_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    mt, sd = torch.tensor(MEAN, device=dev), torch.tensor(STD, device=dev)
    f = int(DST_RES / SRC_RES)
    rows = []
    for name, path in BCN_SITES.items():
        if not os.path.exists(path):
            continue
        with rasterio.open(path) as src:
            rgb = src.read([1, 2, 3]); T, crs = src.transform, src.crs
        H, W = rgb.shape[1] // f * f, rgb.shape[2] // f * f
        small = rgb[:, :H, :W].reshape(3, H // f, f, W // f, f).mean(axis=(2, 4)).astype("float32") / 255.0
        x = (torch.from_numpy(small).to(dev) - mt) / sd
        h, w = x.shape[1:]
        ph, pw = (-h) % 32, (-w) % 32                                       # pad to a multiple of 32
        x = F.pad(x[None], (0, pw, 0, ph), mode="reflect")
        with torch.inference_mode():
            lg = model(pixel_values=x).logits
            pred = F.interpolate(lg, size=x.shape[2:], mode="bilinear", align_corners=False).argmax(1)[0, :h, :w].cpu().numpy().astype("uint8")
        share = np.bincount(pred.ravel(), minlength=len(CLASSES)) / pred.size
        rows.append({"site": name, **{c: round(100 * s, 1) for c, s in zip(CLASSES, share)},
                     "vacant_total": round(100 * (1 - share[0]), 1)})
        with rasterio.open(os.path.join(out, f"{name}_uvl.tif"), "w", driver="GTiff", height=h, width=w, count=1,
                           dtype="uint8", crs=crs, transform=T * Affine.scale(f)) as dst:
            dst.write(pred, 1)
        photo = Image.fromarray((np.moveaxis(small, 0, 2) * 255).astype("uint8"))
        ov = photo.copy(); arr = np.array(ov)
        for k, col in COLORS.items():
            m = pred == k
            arr[m] = (0.45 * arr[m] + 0.55 * np.array(col)).astype("uint8")
        both = Image.new("RGB", (w * 2 + 10, h), "white")
        both.paste(photo, (0, 0)); both.paste(Image.fromarray(arr), (w + 10, 0))
        both.save(os.path.join(out, f"{name}_uvl.png"))
        print(f"  {name:18s} vacant {rows[-1]['vacant_total']:5.1f} %  " +
              "  ".join(f"{c} {rows[-1][c]}" for c in CLASSES[1:]))
    import csv
    with open(os.path.join(out, "uvl_summary.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); wr.writeheader(); wr.writerows(rows)
    print("  results:", out)
    print("  colours: bare land = yellow, vegetated wasteland = green, under construction = blue,",
          "derelict/garbage = red, abandoned mining = purple")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    {"veri": step_veri, "egit": step_egit, "uygula": step_uygula}.get(
        step, lambda: print("Usage: python uvl_segformer.py veri | egit | uygula"))()
