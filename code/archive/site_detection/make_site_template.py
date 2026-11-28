# ==============================================================
# make_site_template.py  -  creates the empty layer for drawing known vacant sites by hand
# v0.1, 21 Nov 2026
#
# Run once (Anaconda Prompt):
#   conda activate thesis-ai
#   python "C:\gis\script\site_detection\make_site_template.py"
#
# Creates C:\gis\inputs\my_sites.gpkg, layer "sites" (polygons, EPSG:25831), with drop-down lists in QGIS.
# The fields are the "hand-over format" of pipeline step 1 (detection): the detection model will later
# write its sites in the same format (source = "model"), so step 2 does not care where a site came from.
#
# label = vacant               -> a vacant site (your typology v5)
# label = not_vacant_lookalike -> looks vacant from the air but is in use (airport grass, sports field, yard ...)
#                                 these teach the model what NOT to find
# ==============================================================
import os, sys, sqlite3
from datetime import datetime

OUT = r"C:\gis\inputs\my_sites.gpkg"
if len(sys.argv) > 1:          # optional: another file name, e.g. C:\gis\inputs\catalonia_sites.gpkg
    OUT = sys.argv[1]
LAYER = "sites"

LABELS = {"vacant": "vacant", "not_vacant_lookalike": "not vacant, but looks vacant"}
TYPES = {
    "1.1": "1.1 Former industrial & service estates",
    "1.2": "1.2 Transport & infrastructure sites",
    "1.3": "1.3 Derelict & underused buildings",
    "1.4": "1.4 Open plots",
    "2.1": "2.1 Natural sites",
    "2.2": "2.2 Unattended vegetated sites",
}
SUB_TYPES = {   # typology v5, 3 Nov 2026 (analysis/vacant-land-typology-v5.md)
    "1.1.a": "industrial", "1.1.b": "logistics & storage", "1.1.c": "energy & utility",
    "1.1.d": "extraction & disposal", "1.1.e": "military", "1.1.f": "institutional",
    "1.1.g": "commercial & leisure", "1.1.h": "agricultural",
    "1.2.a": "disused rail lines & corridors", "1.2.b": "disused stations & terminals",
    "1.2.c": "disused yards, depots & maintenance", "1.2.d": "former airports & airfields",
    "1.2.e": "disused ports, harbours & canals", "1.2.f": "abandoned road sections & ramps",
    "1.2.g": "residual infrastructure land",
    "1.3.a": "residential buildings", "1.3.b": "commercial & office buildings",
    "1.3.c": "public & institutional buildings", "1.3.d": "industrial, workshop & agricultural buildings",
    "1.3.e": "mixed-use buildings", "1.3.f": "unfinished buildings",
    "1.4.a": "cleared plots", "1.4.b": "serviced plots", "1.4.c": "planning leftover plots",
    "1.4.d": "abandoned earthworks & excavations",
    "2.1.a": "riverbanks, floodplains & drainage corridors", "2.1.b": "wetlands & marshes",
    "2.1.c": "hillsides & steep slopes", "2.1.d": "rock outcrops & unstable ground", "2.1.e": "coastal edges",
    "2.2.a": "never-cultivated parcels", "2.2.b": "abandoned gardens & allotments",
    "2.2.c": "abandoned agricultural land",
}
STATUS = {"unused": "unused", "underused": "underused", "transitional": "transitional (e.g. under construction)"}
CONDITION = {"intact": "intact", "deteriorated": "deteriorated", "ruin": "ruin", "cleared": "cleared",
             "never_completed": "never completed", "not_applicable": "not applicable (no buildings)"}
CONFIDENCE = {"sure": "sure", "probable": "probable", "unsure": "unsure"}


def value_map(name, items):
    opts = "".join(f'<Option type="Map"><Option name="{label.replace("&", "&amp;")}" value="{code}" type="QString"/></Option>'
                   for code, label in items.items())
    return (f'<field name="{name}" configurationFlags="NoFlag"><editWidget type="ValueMap"><config>'
            f'<Option type="Map"><Option name="map" type="List">{opts}</Option></Option></config></editWidget></field>')


def text_field(name, multiline=False):
    ml = "true" if multiline else "false"
    return (f'<field name="{name}" configurationFlags="NoFlag"><editWidget type="TextEdit"><config><Option type="Map">'
            f'<Option name="IsMultiline" value="{ml}" type="bool"/><Option name="UseHtml" value="false" type="bool"/>'
            f'</Option></config></editWidget></field>')


QML = ('<!DOCTYPE qgis PUBLIC \'http://mrcc.com/qgis.dtd\' \'SYSTEM\'><qgis version="3.34" styleCategories="Fields|Forms">'
       '<fieldConfiguration>'
       + text_field("site_id") + text_field("name")
       + value_map("label", LABELS) + value_map("type_v5", TYPES)
       + value_map("sub_type", {k: f"{k} {v}" for k, v in SUB_TYPES.items()})
       + value_map("status", STATUS) + value_map("condition", CONDITION) + value_map("confidence", CONFIDENCE)
       + text_field("notes", multiline=True) + text_field("source") + text_field("drawn_by") + text_field("date")
       + '</fieldConfiguration>'
       '<aliases>'
       '<alias field="label" name="Vacant or look-alike?"/><alias field="type_v5" name="Type (v5)"/>'
       '<alias field="sub_type" name="Sub-type (v5)"/><alias field="status" name="Status"/>'
       '<alias field="condition" name="Physical condition"/><alias field="confidence" name="How sure are you?"/>'
       '<alias field="image_year" name="Orthophoto year"/><alias field="area_m2" name="Area (m2, automatic)"/>'
       '</aliases>'
       '<defaults>'
       '<default field="site_id" expression="\'M_\' || lpad(to_string(coalesce(maximum(&quot;fid&quot;), 0) + 1), 3, \'0\')" applyOnUpdate="0"/>'
       '<default field="label" expression="\'vacant\'" applyOnUpdate="0"/>'
       '<default field="confidence" expression="\'sure\'" applyOnUpdate="0"/>'
       '<default field="source" expression="\'manual\'" applyOnUpdate="0"/>'
       '<default field="drawn_by" expression="\'Ece\'" applyOnUpdate="0"/>'
       '<default field="image_year" expression="2025" applyOnUpdate="0"/>'
       '<default field="date" expression="format_date(now(), \'yyyy-MM-dd\')" applyOnUpdate="0"/>'
       '<default field="area_m2" expression="round($area, 0)" applyOnUpdate="1"/>'
       '</defaults>'
       '</qgis>')


def main():
    import geopandas as gpd
    from shapely.geometry import Polygon
    if os.path.exists(OUT):
        sys.exit(f"{OUT} already exists - not overwritten (rename or delete it first if you really want a new one).")
    dummy = gpd.GeoDataFrame({
        "site_id": ["x"], "name": ["x"], "label": ["x"], "type_v5": ["x"], "sub_type": ["x"], "status": ["x"],
        "condition": ["x"], "confidence": ["x"], "notes": ["x"], "source": ["x"], "drawn_by": ["x"],
        "image_year": [0], "date": ["x"], "area_m2": [0.0]},
        geometry=[Polygon([(0, 0), (1, 0), (1, 1)])], crs="EPSG:25831")
    dummy.to_file(OUT, layer=LAYER, driver="GPKG")
    con = sqlite3.connect(OUT)
    con.execute(f'DELETE FROM "{LAYER}"')                                    # keep the fields, drop the dummy row
    geom_col = con.execute("SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?", (LAYER,)).fetchone()[0]
    con.execute("""CREATE TABLE IF NOT EXISTS layer_styles (
        id INTEGER PRIMARY KEY AUTOINCREMENT, f_table_catalog TEXT, f_table_schema TEXT, f_table_name TEXT,
        f_geometry_column TEXT, styleName TEXT, styleQML TEXT, styleSLD TEXT, useAsDefault BOOLEAN,
        description TEXT, owner TEXT, ui TEXT, update_time DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("INSERT INTO layer_styles (f_table_catalog, f_table_schema, f_table_name, f_geometry_column, styleName, "
                "styleQML, styleSLD, useAsDefault, description, owner) VALUES ('', '', ?, ?, 'form', ?, '', 1, "
                "'drop-down lists for hand-drawn vacant sites', 'thesis')", (LAYER, geom_col, QML))
    con.execute("INSERT OR IGNORE INTO gpkg_contents (table_name, data_type, identifier) VALUES "
                "('layer_styles', 'attributes', 'layer_styles')")
    con.commit(); con.close()
    print("Created:", OUT)
    print("Open it in QGIS: Layer > Add Layer > Add Vector Layer > " + os.path.basename(OUT) + ". The drop-downs load automatically.")


if __name__ == "__main__":
    main()
