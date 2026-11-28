# The City in Waiting – code

Pipeline that finds vacant land from aerial images, describes every site with a core JSON and groups the sites without labels.
Runs on Windows in the `thesis-ai` conda environment; data and model weights live in `C:\gis` and are not in this repository.

```
conda activate thesis-ai
python "C:\gis\script\pipeline\run.py" "Barcelona"            # whole pipeline
python "C:\gis\script\pipeline\run.py" "Barcelona" --from p4c # start at a later step
```

| step | file | what it does |
|---|---|---|
| p1 | `pipeline/p1_detect.py` → `site_detection/uvl_bcn.py` | fine-tuned SegFormer-B2 finds vacant land on ICGC 1 m orthophotos |
| p2 | `pipeline/p2_layers.py` | split along OSM active uses (both sides kept), 10 m width cleaning, Catastro and OSM evidence |
| p2b | `pipeline/p2b_heat.py` | Landsat 8/9 surface temperature per site (shown, not used to filter) |
| p3 | `pipeline/p3_classify.py` → `site_categorization/categorize_sites.py` | DINOv2 image types of 32 m tiles |
| p4 | `pipeline/p4_json.py` | site JSON with evidence and context |
| p4d | `pipeline/p4d_landcover.py` | land cover of every site ≥ 1,000 m² with the fine-tuned mat6 SegFormer (6 classes) + NDVI |
| p4c | `pipeline/p4c_core.py` | core JSON (`pipeline/core_template.json`): case + site + objects + current conditions |
| p4b | `pipeline/p4b_groups.py` | UMAP (10 D) + HDBSCAN clusters, two readings: with zoning (U) and physical only (P); stability checks |
| p6 | `pipeline/p6_web.py` + `web_template.html` | website: filters, site cards, clusters, 3D cluster view |

Other folders: `spatial_reading/` (Can Batlló case automation in QGIS), `visual_reading/` (model training and land-cover reading), `document_reading/` (LLM document extraction).
