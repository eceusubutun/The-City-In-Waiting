# p5_design.py - first design step: which functions fit each site, and the strategy behind them
# Rule-based first version (functions.json): hard checks (area, existing buildings, same service too close)
# then a soft score from the vacancy score and how close the useful services are.
# Later: similar reuse cases from the case matrix replace / refine these rules.
import os, math
from common import PIPE_DIR, log, save_json, load_json

W_AREA, W_NEAR, W_VACANT = 0.3, 0.5, 0.2


def fit(f, d):
    area = d["geometry"]["area_m2"]
    ctx = d["context"]
    bshare = d["detection"].get("building_share_catastro")
    reasons = []
    lo, hi = f["area"]
    if area < lo:
        return 0, [f"too small ({area} m2 < {lo})"]
    if area > hi:
        return 0, [f"too large ({area} m2 > {hi})"]
    if f.get("needs_building") and not (bshare and bshare >= 0.2):
        return 0, ["needs existing buildings (Catastro share < 20 %)"]
    if bshare is not None and "max_building_share" in f and bshare > f["max_building_share"]:
        return 0, [f"too built ({round(bshare * 100)} % buildings)"]
    av = f.get("avoid_same")
    if av:
        n = ctx.get(av["kind"], {}).get("nearest_m")
        if n is not None and n < av["within_m"]:
            return 0, [f"a {av['kind']} is already {n} m away (< {av['within_m']} m)"]
        reasons.append(f"no {av['kind']} within {av['within_m']} m")
    mid = math.sqrt(lo * hi)
    s_area = max(0.0, 1 - abs(math.log(area / mid)) / max(math.log(hi / mid), 1e-6))
    near = []
    for k in f["near"]:
        n = ctx.get(k, {}).get("nearest_m")
        near.append(math.exp(-n / 400) if n is not None else 0.0)
        if n is not None and n < 300:
            reasons.append(f"{k.replace('_', ' ')} {n} m")
    s_near = sum(near) / len(near) if near else 0.5
    s_vac = d["detection"].get("vacancy_score") or 0.5
    score = round(100 * (W_AREA * s_area + W_NEAR * s_near + W_VACANT * s_vac))
    return score, reasons


def run(ctx):
    out = os.path.join(ctx["out"], "p5_design")
    os.makedirs(out, exist_ok=True)
    cat = load_json(os.path.join(PIPE_DIR, "functions.json"))
    docs = load_json(ctx["site_docs"])
    result = {}
    for d in docs:
        rows = []
        for f in cat["functions"]:
            sc, why = fit(f, d)
            rows.append({"function": f["id"], "name": f["name"], "outcome": f["outcome"], "score": sc, "why": why})
        rows.sort(key=lambda r: -r["score"])
        top = [r for r in rows if r["score"] > 0][:3]
        outcome = top[0]["outcome"] if top else "preservation"
        result[d["site_id"]] = {"all": rows, "top": top, "strategy": {"outcome": outcome,
                                "text": cat["strategies"].get(outcome, "")}}
    save_json(result, os.path.join(out, "design.json"))
    save_json(cat, os.path.join(out, "functions_used.json"))
    best = {}
    for sid, r in result.items():
        for t in r["top"][:1]:
            best[t["name"]] = best.get(t["name"], 0) + 1
    log("   best function per site:", best)
    ctx["design"] = os.path.join(out, "design.json")
