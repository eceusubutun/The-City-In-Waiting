# ==============================================================
# umap_3d.py  -  3D UMAP view of the step 2 result (sites by their mix of patch types)
# v0.1, 23 Nov 2026
#
# Run (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_categorization\umap_3d.py"
#       -> uses the newest C:\gis\auto\step2_*\sites_step2.gpkg
#   python "C:\gis\script\site_categorization\umap_3d.py" "C:\gis\auto\step2_catalonia_...\sites_step2.gpkg"
#
# Output: umap_3d.html in the same step2 folder. Open it in a browser: drag to rotate, scroll to zoom,
# hover a point to see the site, its group and Ece's type. Colour = site group (from step 2, unsupervised);
# symbol = type_v5 (only for comparison).
# If plotly is not installed:  pip install plotly   (otherwise a rotatable matplotlib window opens instead)
#
# Method: the same input as step 2 level 2 - each site's patch-type mix (pt_A ... pt_H), square root
# (Hellinger), UMAP with 3 components instead of 2 (n_neighbors=15, min_dist=0.1, as in AI Methods Day 3).
# ==============================================================
import os, sys, glob
import numpy as np

GIS_DIR = r"C:\gis"
SEED = 42


def main():
    import geopandas as gpd
    import umap
    if len(sys.argv) > 1:
        path = sys.argv[1]
    else:
        found = glob.glob(os.path.join(GIS_DIR, "auto", "step2_*", "sites_step2.gpkg"))
        if not found:
            sys.exit("No step 2 result found. Run categorize_sites.py first.")
        path = max(found, key=os.path.getmtime)
    print("input:", path)
    s = gpd.read_file(path, layer="sites")
    pt = sorted(c for c in s.columns if c.startswith("pt_"))
    s = s[s["n_tiles"] > 0].reset_index(drop=True)
    H = np.sqrt(s[pt].fillna(0).values)
    U = umap.UMAP(n_components=3, n_neighbors=min(15, len(s) - 1), min_dist=0.1,
                  random_state=SEED).fit_transform(H)
    s["x"], s["y"], s["z"] = U[:, 0], U[:, 1], U[:, 2]
    s["type_v5"] = s.get("type_v5", None)
    s["type_v5"] = s["type_v5"].fillna("no type").astype(str)
    s["label_txt"] = [str(n) if n not in (None, "") and str(n) != "nan" else u
                      for n, u in zip(s.get("name", [None] * len(s)), s["uid"])]
    s["mix"] = [", ".join(f"{c[3:]} {v:.0%}" for c, v in zip(pt, row) if v > 0.05) for row in s[pt].values]
    out = os.path.join(os.path.dirname(path), "umap_3d.html")
    try:
        import plotly.express as px
        fig = px.scatter_3d(s, x="x", y="y", z="z", color="site_group", symbol="type_v5",
                            hover_name="label_txt",
                            hover_data={"site_group": True, "type_v5": True, "mix": True,
                                        "in_between": True, "x": False, "y": False, "z": False},
                            title="Vacant sites by their mix of patch types - 3D UMAP "
                                  "(colour = site group, symbol = type_v5)")
        fig.update_traces(marker=dict(size=6, line=dict(width=0.5, color="black")))
        fig.update_layout(scene=dict(xaxis_title="UMAP 1", yaxis_title="UMAP 2", zaxis_title="UMAP 3"),
                          legend_title_text="group, type")
        fig.write_html(out, include_plotlyjs=True)
        print("saved:", out, "- open it in a browser")
        import webbrowser
        webbrowser.open("file:///" + out.replace("\\", "/"))
    except ImportError:
        print("plotly not installed (pip install plotly) - opening a matplotlib window instead")
        import matplotlib.pyplot as plt
        fig = plt.figure(figsize=(9, 8)); ax = fig.add_subplot(projection="3d")
        groups = sorted(s["site_group"].unique())
        cmap = plt.get_cmap("tab10")
        for i, g in enumerate(groups):
            m = s["site_group"] == g
            ax.scatter(s.loc[m, "x"], s.loc[m, "y"], s.loc[m, "z"], s=40, color=cmap(i), label=g, edgecolor="k")
        for _, r in s.iterrows():
            ax.text(r["x"], r["y"], r["z"], r["type_v5"] if r["type_v5"] != "no type" else "", fontsize=6)
        ax.set_xlabel("UMAP 1"); ax.set_ylabel("UMAP 2"); ax.set_zlabel("UMAP 3")
        ax.set_title("Sites by patch-type mix - 3D UMAP (labels = type_v5)"); ax.legend()
        plt.savefig(out.replace(".html", ".png"), dpi=160)
        plt.show()


if __name__ == "__main__":
    main()
