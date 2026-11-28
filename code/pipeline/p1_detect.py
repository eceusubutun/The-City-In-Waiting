# p1_detect.py - place name -> vacant-land polygons
# Uses site_detection/uvl_bcn.py (fine-tuned SegFormer on the ICGC 2025 orthophoto + OSM active-use filter).
# Re-uses the newest C:\gis\auto\detect_<place>_* folder unless run.py got --fresh.
import os, sys, glob, subprocess
from common import AUTO_DIR, SCRIPT_DIR, log


def newest(slug):
    found = glob.glob(os.path.join(AUTO_DIR, f"detect_{slug}_*", "detected_sites.gpkg"))
    return max(found, key=os.path.getmtime) if found else None


def run(ctx):
    path = None if ctx["fresh"] else newest(ctx["slug"])
    if path:
        log("   re-using detection:", path)
    else:
        log("   running the detection (takes a few minutes the first time) ...")
        script = os.path.join(SCRIPT_DIR, "site_detection", "uvl_bcn.py")
        r = subprocess.run([sys.executable, script, "tespit", ctx["place"]])
        if r.returncode != 0:
            raise RuntimeError("uvl_bcn.py tespit failed")
        path = newest(ctx["slug"])
        if not path:
            raise RuntimeError("detection finished but no detected_sites.gpkg found")
    ctx["detected"] = path
    ctx["detect_dir"] = os.path.dirname(path)
