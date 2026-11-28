# ==============================================================
# make_validation_sample.py - a random sample of sites for Ece to check by eye (v0.1, 27 Nov 2026)
#
# Run (Anaconda Prompt):
#   python "C:\gis\script\pipeline\make_validation_sample.py" "Barcelona"
#       -> C:\gis\inputs\validation_barcelona.gpkg, layer "sample": 100 sites picked at random from all pieces
#          of step 2 (same chance for every site), with an empty field "truth".
# In QGIS: add the layer, open the attribute table, toggle editing, and for each row choose truth =
#   vacant / not_vacant / unsure  (drop-down). Save. The website then shows, for any filter setting,
#   how many of the checked sites that remain are really vacant (precision) and how many vacant ones are kept (recall).
# The file is never overwritten: delete or rename it to draw a new sample.
# ==============================================================
import os, sys, sqlite3
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import AUTO_DIR, INPUTS, CRS, slug

N = 100
SEED = 27
LAYER = "sample"
TRUTH = {"vacant": "vacant (open, unused or underused land)", "not_vacant": "not vacant (in use, built, park ...)",
         "unsure": "unsure"}

QML = ('<!DOCTYPE qgis PUBLIC \'http://mrcc.com/qgis.dtd\' \'SYSTEM\'><qgis version="3.34" styleCategories="Fields|Forms">'
       '<fieldConfiguration><field name="truth" configurationFlags="NoFlag"><editWidget type="ValueMap"><config>'
       '<Option type="Map"><Option name="map" type="List">'
       + "".join(f'<Option type="Map"><Option name="{v}" value="{k}" type="QString"/></Option>' for k, v in TRUTH.items())
       + '</Option></Option></config></editWidget></field></fieldConfiguration>'
       '<aliases><alias field="truth" name="Is this site vacant?"/><alias field="n" name="No."/></aliases>'
       '</qgis>')


def main():
    import geopandas as gpd
    place = " ".join(sys.argv[1:]) or "Barcelona"
    src = os.path.join(AUTO_DIR, "pipeline_" + slug(place), "p2_layers", "sites_layers.gpkg")
    out = os.path.join(INPUTS, f"validation_{slug(place)}.gpkg")
    if os.path.exists(out):
        sys.exit(f"{out} already exists - not overwritten.")
    s = gpd.read_file(src, layer="sites").to_crs(CRS)
    pick = s.sample(n=min(N, len(s)), random_state=SEED).reset_index(drop=True)
    g = gpd.GeoDataFrame({"n": range(1, len(pick) + 1), "site_id": pick["site_id"], "area_m2": pick.geometry.area.round(),
                          "truth": [""] * len(pick), "notes": [""] * len(pick)}, geometry=pick.geometry.values, crs=CRS)
    g.to_file(out, layer=LAYER, driver="GPKG")
    con = sqlite3.connect(out)
    geom_col = con.execute("SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?", (LAYER,)).fetchone()[0]
    con.execute("""CREATE TABLE IF NOT EXISTS layer_styles (
        id INTEGER PRIMARY KEY AUTOINCREMENT, f_table_catalog TEXT, f_table_schema TEXT, f_table_name TEXT,
        f_geometry_column TEXT, styleName TEXT, styleQML TEXT, styleSLD TEXT, useAsDefault BOOLEAN,
        description TEXT, owner TEXT, ui TEXT, update_time DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("INSERT INTO layer_styles (f_table_catalog, f_table_schema, f_table_name, f_geometry_column, styleName, "
                "styleQML, styleSLD, useAsDefault, description, owner) VALUES ('', '', ?, ?, 'form', ?, '', 1, "
                "'drop-down for the validation sample', 'thesis')", (LAYER, geom_col, QML))
    con.execute("INSERT OR IGNORE INTO gpkg_contents (table_name, data_type, identifier) VALUES "
                "('layer_styles', 'attributes', 'layer_styles')")
    con.commit(); con.close()
    print(f"Created: {out}  ({len(g)} sites, random from {len(s)})")
    print("QGIS: Layer > Add Layer > Add Vector Layer > this file. Attribute table > toggle editing > fill 'Is this site vacant?'.")


if __name__ == "__main__":
    main()
