# p4b_groups.py - combined site groups: image + evidence layers + context + geometry (unsupervised)
# Step 3 groups the sites only by what they look like (patch-type mix). Here every site is described by four
# blocks of its JSON, each block given the same total weight, and the sites are grouped again with K-Means
# (k chosen by silhouette, as in AI Methods I Day 3). Each group is then described by the fields that set it
# apart from the rest (mean z-score), which is the first step towards one JSON schema per group.
import os
import numpy as np
from common import log, save_json, load_json

K_RANGE = range(3, 11)
IN_BETWEEN = 0.1
BLOCK_WEIGHTS = {"visual": 1.0, "evidence": 1.0, "context": 1.0, "geometry": 1.0}
CONTEXT_KINDS = ["metro", "bus_stop", "school", "park", "food_shop", "health", "community"]
LABELS = {  # readable text for the website: (when higher than average, when lower)
    "ev_building_share": ("more buildings on site", "fewer buildings on site"),
    "ev_urban_atlas_unused": ("marked unused in Urban Atlas", "not marked unused in Urban Atlas"),
    "ev_osm_active": ("partly in OSM active use", "outside OSM active uses"),
    "ev_model_probability": ("model very sure it is vacant", "model less sure it is vacant"),
    "geo_log_area": ("larger sites", "smaller sites"),
    "geo_compactness": ("compact shape", "irregular / long shape"),
}


def features(docs):
    letters = sorted({k for d in docs for k in d["visual"]["patch_mix"]})
    cols, blocks, rows = [], [], []
    cols += [f"vis_{l}" for l in letters]; blocks += ["visual"] * len(letters)
    cols += ["ev_building_share", "ev_urban_atlas_unused", "ev_osm_active", "ev_model_probability"]; blocks += ["evidence"] * 4
    cols += [f"ctx_{k}" for k in CONTEXT_KINDS]; blocks += ["context"] * len(CONTEXT_KINDS)
    cols += ["geo_log_area", "geo_compactness"]; blocks += ["geometry"] * 2
    for d in docs:
        mix = d["visual"]["patch_mix"]; de = d["detection"]
        r = [np.sqrt(mix.get(l, 0.0)) for l in letters]                              # Hellinger, as in step 3
        r += [de.get("building_share_catastro"), de.get("urban_atlas_unused_share"),
              de.get("osm_active_share"), de.get("model_probability")]
        r += [np.log1p(d["context"].get(k, {}).get("nearest_m")) if d["context"].get(k, {}).get("nearest_m") is not None
              else None for k in CONTEXT_KINDS]                                          # log distance (m)
        r += [np.log(d["geometry"]["area_m2"]), d["geometry"]["compactness"]]
        rows.append([np.nan if v is None else float(v) for v in r])
    return np.array(rows), cols, np.array(blocks)


def run(ctx):
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score, silhouette_samples
    out = os.path.join(ctx["out"], "p4b_groups")
    os.makedirs(out, exist_ok=True)
    docs = load_json(ctx["site_docs"])
    X, cols, blocks = features(docs)
    med = np.nanmedian(X, axis=0)
    X = np.where(np.isnan(X), med, X)
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = (X - mu) / sd                                                                   # z-scores per field
    W = Z.copy()
    for b, w in BLOCK_WEIGHTS.items():                                                  # each block same total weight
        m = blocks == b
        W[:, m] *= w / np.sqrt(m.sum())
    scan = []
    for k in K_RANGE:
        if k >= len(W):
            break
        lab = KMeans(n_clusters=k, n_init=10, random_state=42).fit_predict(W)
        scan.append((k, float(silhouette_score(W, lab))))
    k_best = max(scan, key=lambda t: t[1])[0]
    lab = KMeans(n_clusters=k_best, n_init=10, random_state=42).fit_predict(W)
    sil = silhouette_samples(W, lab)
    log(f"   combined groups: {k_best} (silhouette scan {[(k, round(s, 3)) for k, s in scan]})")

    groups = {}
    for g in range(k_best):
        m = lab == g
        diff = Z[m].mean(0)
        order = np.argsort(-np.abs(diff))[:5]
        defined = []
        for i in order:
            c = cols[i]
            if c.startswith("ctx_"):                       # small distance = near
                name = ("far from " if diff[i] > 0 else "close to ") + c[4:].replace("_", " ")
            elif c.startswith("vis_"):
                name = ("more " if diff[i] > 0 else "less ") + "patch type " + c[4:]
            else:
                name = LABELS[c][0 if diff[i] > 0 else 1]
            defined.append({"field": c, "z": round(float(diff[i]), 2), "text": name})
        groups[f"C{g + 1}"] = {"n_sites": int(m.sum()), "defined_by": defined,
                               "mean_area_m2": int(np.exp(X[m, cols.index('geo_log_area')].mean()))}
    for d, g, s in zip(docs, lab, sil):
        d["groups"] = {"combined": f"C{g + 1}", "combined_silhouette": round(float(s), 3),
                       "combined_in_between": bool(s < IN_BETWEEN),
                       "visual": d["visual"]["site_group"],
                       "source": "p4b K-Means on visual + evidence + context + geometry blocks (z-scores, equal block weights)"}
        save_json(d, os.path.join(ctx["out"], "p4_json", "sites", d["site_id"] + ".json"))
    save_json(docs, ctx["site_docs"])
    summary = {"k": k_best, "scan": scan, "block_weights": BLOCK_WEIGHTS, "fields": cols,
               "in_between_sites": int((sil < IN_BETWEEN).sum()), "groups": groups}
    save_json(summary, os.path.join(out, "summary.json"))
    ctx["combined"] = os.path.join(out, "summary.json")
    for g, v in groups.items():
        log(f"   {g} ({v['n_sites']} sites): " + ", ".join(x["text"] for x in v["defined_by"][:3]))
