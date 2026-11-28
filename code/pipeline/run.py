# ==============================================================
# run.py - the whole pipeline: place name -> vacant sites -> groups -> site JSONs -> design -> website
# v0.1, 26 Nov 2026
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\pipeline\run.py" "Sant Martí"
#       -> all steps. Step 1 re-uses the newest detection of that place if there is one.
#   python "C:\gis\script\pipeline\run.py" "Sant Martí" --fresh      -> run the detection again
#   python "C:\gis\script\pipeline\run.py" "Sant Martí" --from p4    -> start at a later step (earlier results are read)
#   python "C:\gis\script\pipeline\run.py" "Sant Martí" --only p6    -> one step only
#
# Steps (one file each, same idea as spatial_reading/main.py):
#   p1_detect    place name -> vacant-land polygons (site_detection/uvl_bcn.py, fine-tuned SegFormer + OSM filter)
#   p2_layers    evidence layers for ALL detections (OSM, Catastro buildings, Urban Atlas; heat + activity planned), no filter, no score
#   p2b_heat     surface temperature per site (Landsat 8/9, Planetary Computer, no account)
#   p3_classify  unsupervised site groups (site_categorization/categorize_sites.py, DINOv2 patch mix + K-Means)
#   p4_json      one JSON per site: detection evidence, visual reading, context, zoning, assigned template
#   p4d_landcover land cover of each site >= 1,000 m2 (Ece's SegFormer mat6, 6 classes) + NDVI, ICGC 25 cm
#   p4c_core     core JSON of every site (core_template.json: case + site + objects + current_conditions)
#   p4b_groups   clusters from the core JSON fields (v0.2) - was: combined groups: image + evidence + context + geometry, each group described by its defining fields
#   p6_web       website: every layer on the map + filters set by the user + site cards
#
# Output: C:\gis\auto\pipeline_<place>\  (p1 ... p6 subfolders, log.txt, run.json)
# ==============================================================
import os, sys, time, importlib, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import AUTO_DIR, slug, log, save_json, load_json, now

STEPS = ["p1_detect", "p2_layers", "p2b_heat", "p3_classify", "p4_json", "p4d_landcover", "p4c_core", "p4b_groups", "p6_web"]
# archive/pipeline/p5_design.py (rule-based function scores) is kept but not run: no invented scores (Ece, 26 Nov)


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        sys.exit('Give a place name, e.g.:  python run.py "Sant Martí"')
    place = args[0]
    fresh = "--fresh" in args
    start, stop = STEPS[0], STEPS[-1]
    if "--from" in args:
        key = args[args.index("--from") + 1]
        start = next(s for s in STEPS if s.split("_")[0] == key or s.startswith(key))
    if "--only" in args:
        key = args[args.index("--only") + 1]
        start = stop = next(s for s in STEPS if s.split("_")[0] == key or s.startswith(key))
    out = os.path.join(AUTO_DIR, "pipeline_" + slug(place))
    os.makedirs(out, exist_ok=True)
    ctx = load_json(os.path.join(out, "run.json"), {}) or {}
    ctx.update({"place": place, "slug": slug(place), "out": out, "fresh": fresh})
    todo = STEPS[STEPS.index(start):STEPS.index(stop) + 1]
    log(f"Pipeline for {place} | steps: {', '.join(todo)} | output: {out}")
    t0 = time.time()
    for name in todo:
        log(f"\n========== {name} ==========")
        t = time.time()
        try:
            mod = importlib.import_module(name)
            mod.run(ctx)
        except Exception:
            traceback.print_exc()
            save_json(ctx, os.path.join(out, "run.json"))
            sys.exit(f"\nStopped in {name}. Fix the error, then continue with:  python run.py \"{place}\" --from {name[:2]}")
        ctx.setdefault("done", {})[name] = now()
        save_json(ctx, os.path.join(out, "run.json"))
        log(f"   {name} done in {time.time() - t:.0f} s")
    log(f"\nAll done in {time.time() - t0:.0f} s. Website: {os.path.join(out, 'p6_web', 'index.html')}")


if __name__ == "__main__":
    main()
