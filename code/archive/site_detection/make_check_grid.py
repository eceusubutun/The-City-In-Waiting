# ==============================================================
# make_check_grid.py  -  500 m check squares over Barcelona, for complete labelling
# v0.1, 22 Nov 2026
#
# Run once (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_detection\make_check_grid.py"
#
# Creates C:\gis\inputs\check_squares.gpkg, layer "squares": a 500 m grid over the Barcelona boundary.
# How to use it in QGIS:
#   pick 4-6 squares of different kinds (industrial, residential, hillside, coast, rail ...),
#   draw EVERY vacant site inside them in my_sites (and look-alikes), then set the square's status to "done".
# Inside "done" squares, everything you did not draw counts as "not vacant". The model learns
# what is NOT vacant from them, and its accuracy is measured on them.
# ==============================================================
import os, sys, json, sqlite3
import numpy as np

OUT = r"C:\gis\inputs\check_squares.gpkg"
BOUNDARY_JSON = r"C:\gis\auto\_cache_vacant\boundary_R347950.json"   # saved by known_vacant_sites.py
SIZE = 500                                                             # metres
LAYER = "squares"

QML = ('<!DOCTYPE qgis PUBLIC \'http://mrcc.com/qgis.dtd\' \'SYSTEM\'><qgis version="3.34" styleCategories="Symbology|Fields|Forms|Labeling">'
       '<renderer-v2 type="categorizedSymbol" attr="status" symbollevels="0" enableorderby="0" forceraster="0">'
       '<categories><category symbol="0" value="not_started" label="not started" render="true"/>'
       '<category symbol="1" value="done" label="done" render="true"/></categories><symbols>'
       '<symbol type="fill" name="0" alpha="1" clip_to_extent="1" force_rhr="0"><layer class="SimpleFill" enabled="1" locked="0" pass="0">'
       '<Option type="Map"><Option name="color" value="0,0,0,0" type="QString"/><Option name="style" value="no" type="QString"/>'
       '<Option name="outline_color" value="255,221,0,180" type="QString"/><Option name="outline_width" value="0.3" type="QString"/>'
       '<Option name="outline_style" value="solid" type="QString"/></Option></layer></symbol>'
       '<symbol type="fill" name="1" alpha="1" clip_to_extent="1" force_rhr="0"><layer class="SimpleFill" enabled="1" locked="0" pass="0">'
       '<Option type="Map"><Option name="color" value="0,200,120,40" type="QString"/><Option name="style" value="solid" type="QString"/>'
       '<Option name="outline_color" value="0,200,120,255" type="QString"/><Option name="outline_width" value="0.8" type="QString"/>'
       '<Option name="outline_style" value="solid" type="QString"/></Option></layer></symbol>'
       '</symbols></renderer-v2>'
       '<fieldConfiguration><field name="status" configurationFlags="NoFlag"><editWidget type="ValueMap"><config>'
       '<Option type="Map"><Option name="map" type="List">'
       '<Option type="Map"><Option name="not started" value="not_started" type="QString"/></Option>'
       '<Option type="Map"><Option name="done (every vacant site inside is drawn)" value="done" type="QString"/></Option>'
       '</Option></Option></config></editWidget></field></fieldConfiguration>'
       '<aliases><alias field="status" name="Status"/><alias field="square_id" name="Square"/></aliases>'
       '</qgis>')


def main():
    import geopandas as gpd
    from shapely.geometry import box
    if os.path.exists(OUT):
        sys.exit(f"{OUT} already exists - not overwritten.")
    if not os.path.exists(BOUNDARY_JSON):
        sys.exit("Boundary not found; run known_vacant_sites.py once first (it saves the Barcelona boundary).")
    with open(BOUNDARY_JSON, encoding="utf-8") as fh:
        b = gpd.GeoDataFrame.from_features(json.load(fh)["features"], crs="EPSG:4326").to_crs("EPSG:25831")
    city = b.geometry.union_all() if hasattr(b.geometry, "union_all") else b.unary_union
    x0, y0, x1, y1 = city.bounds
    x0, y0 = np.floor(x0 / SIZE) * SIZE, np.floor(y0 / SIZE) * SIZE
    rows = []
    for i, x in enumerate(np.arange(x0, x1, SIZE)):
        for j, y in enumerate(np.arange(y0, y1, SIZE)):
            g = box(x, y, x + SIZE, y + SIZE)
            if g.intersection(city).area > 0.5 * SIZE * SIZE:      # keep squares mostly inside the city
                rows.append({"square_id": f"Q{i:02d}_{j:02d}", "status": "not_started", "note": "", "geometry": g})
    grid = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:25831")
    grid.to_file(OUT, layer=LAYER, driver="GPKG")
    con = sqlite3.connect(OUT)
    geom_col = con.execute("SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?", (LAYER,)).fetchone()[0]
    con.execute("""CREATE TABLE IF NOT EXISTS layer_styles (
        id INTEGER PRIMARY KEY AUTOINCREMENT, f_table_catalog TEXT, f_table_schema TEXT, f_table_name TEXT,
        f_geometry_column TEXT, styleName TEXT, styleQML TEXT, styleSLD TEXT, useAsDefault BOOLEAN,
        description TEXT, owner TEXT, ui TEXT, update_time DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("INSERT INTO layer_styles (f_table_catalog, f_table_schema, f_table_name, f_geometry_column, styleName, "
                "styleQML, styleSLD, useAsDefault, description, owner) VALUES ('', '', ?, ?, 'grid', ?, '', 1, "
                "'check squares: yellow outline = not started, green = done', 'thesis')", (LAYER, geom_col, QML))
    con.execute("INSERT OR IGNORE INTO gpkg_contents (table_name, data_type, identifier) VALUES "
                "('layer_styles', 'attributes', 'layer_styles')")
    con.commit(); con.close()
    print(f"Created: {OUT}  ({len(grid)} squares of {SIZE} m)")


if __name__ == "__main__":
    main()
