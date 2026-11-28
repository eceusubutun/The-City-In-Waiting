# Ece's 100 labelled sites: how many would the 8 m width filter trim away?
# Run: python "C:\gis\script\pipeline\check_slivers.py"
import geopandas as gpd

V = r"C:\gis\inputs\validation_barcelona.gpkg"
v = gpd.read_file(V, layer="sample")
v = v[v["truth"].isin(["vacant", "not_vacant"])].copy()

for w in [6, 8, 10, 12]:
    kept = v.geometry.buffer(-w / 2).buffer(w / 2).intersection(v.geometry).area
    v[f"kept_{w}m"] = (kept / v.geometry.area).round(2)

v["area_m2"] = v.geometry.area.round()
v["compactness"] = (4 * 3.1416 * v.geometry.area / v.geometry.length ** 2).round(2)

print("\nShare of each site that is left after removing strips narrower than W (median):")
print(v.groupby("truth")[[c for c in v.columns if c.startswith("kept_")] + ["compactness", "area_m2"]].median())

print("\nSites that would almost disappear (< 50 % left) per width:")
for w in [6, 8, 10, 12]:
    gone = v[v[f"kept_{w}m"] < 0.5]
    print(f"  {w} m: {len(gone)} sites -> vacant {int((gone.truth == 'vacant').sum())}, not_vacant {int((gone.truth == 'not_vacant').sum())}")

out = r"C:\gis\inputs\validation_barcelona_sliver_check.csv"
v.drop(columns="geometry").to_csv(out, index=False, encoding="utf-8-sig")
print("\nper site:", out)
