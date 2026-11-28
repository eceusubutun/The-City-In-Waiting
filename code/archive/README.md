# Archive

Code that was used on the way and is no longer run by the pipeline. Kept so the thesis can show what was tried before.

| file | what it was | replaced by / why |
|---|---|---|
| `pipeline/p4b_groups_v1.py` | K-Means clusters (k by silhouette), one level, then two levels | UMAP + HDBSCAN in `pipeline/p4b_groups.py` (27 Nov 2026): K-Means cut the data into a few large regions and missed the dense groups seen in the UMAP view |
| `pipeline/p5_design.py`, `pipeline/functions.json` | rule-based function fit scores per site | not run since 26 Nov 2026: no invented scores; design step to come from similar cases |
| `pipeline/check_slivers.py` | one-off test of the width filter on the 100 hand-labelled sites | its result set `MIN_WIDTH_M = 10` in `pipeline/p2_layers.py` (27 Nov 2026) |
| `site_categorization/umap_3d.py` | 3D UMAP of the image-type mix | the cluster view written by `pipeline/p4b_groups.py` |
| `site_detection/make_check_grid.py`, `known_vacant_sites.py` | grid of check squares around known vacant sites, for labelling | labelling done; validation now with `pipeline/make_validation_sample.py` |
| `site_detection/make_site_template.py` | empty GeoPackage for drawing sites by hand | hand-drawn sites replaced by the AI detection |
