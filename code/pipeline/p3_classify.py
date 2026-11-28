# p3_classify.py - unsupervised site groups
# Uses site_categorization/categorize_sites.py: 32 m tiles -> DINOv2 -> patch types A-H (K-Means)
# -> each site = mix of patch types -> site groups G1... (K-Means, k by silhouette) + in-between sites.
# All columns from step 2 are carried through.
import os, sys, subprocess
from common import SCRIPT_DIR, log


def run(ctx):
    out = os.path.join(ctx["out"], "p3_classify")
    os.makedirs(out, exist_ok=True)
    script = os.path.join(SCRIPT_DIR, "site_categorization", "categorize_sites.py")
    env = dict(os.environ, PIPE_STEP2_OUT=out)
    r = subprocess.run([sys.executable, script, ctx["layers"]], env=env)
    if r.returncode != 0:
        raise RuntimeError("categorize_sites.py failed")
    path = os.path.join(out, "sites_step2.gpkg")
    if not os.path.exists(path):
        raise RuntimeError("categorize_sites.py finished but wrote no sites_step2.gpkg in " + out)
    ctx["classified"] = path
    ctx["classify_dir"] = out
    log("   groups written:", path)
