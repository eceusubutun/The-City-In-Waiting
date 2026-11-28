# p2b_heat.py - surface temperature per site (Landsat 8/9 Collection 2 Level-2, band ST_B10, 30 m)
# Source: Microsoft Planetary Computer STAC (open, no account). The clearest summer scene (June-August) of the
# last two years over the area is used. Value per site: mean land surface temperature (deg C) and the difference
# to the median of the whole area. It is a layer to look at and filter by on the website, not a score.
# Needs once:  pip install pystac-client planetary-computer
import os
import numpy as np
from common import INPUTS, CRS, log, save_json

STAC = "https://planetarycomputer.microsoft.com/api/stac/v1"
YEARS = "2024-06-01/2026-08-31"
MAX_CLOUD = 10
RES = 30
RING_M = 300                 # surroundings: a 300 m ring around the site (30 m gap so edge pixels are not shared)


def fetch_lst(area, path):
    import pystac_client, planetary_computer, rasterio
    from rasterio.warp import reproject, Resampling, transform_bounds
    from rasterio.transform import from_origin
    bbox = area.to_crs("EPSG:4326").total_bounds.tolist()
    cat = pystac_client.Client.open(STAC, modifier=planetary_computer.sign_inplace)
    items = [i for i in cat.search(collections=["landsat-c2-l2"], bbox=bbox, datetime=YEARS,
                                   query={"eo:cloud_cover": {"lt": MAX_CLOUD}}).items()
             if i.datetime.month in (6, 7, 8) and i.properties.get("platform") in ("landsat-8", "landsat-9")]
    if not items:
        raise RuntimeError("no clear summer Landsat scene found")
    item = min(items, key=lambda i: i.properties["eo:cloud_cover"])
    log(f"   Landsat scene: {item.id} ({item.datetime:%Y-%m-%d}, cloud {item.properties['eo:cloud_cover']:.1f} %)")
    x0, y0, x1, y1 = area.to_crs(CRS).total_bounds
    w, h = int(np.ceil((x1 - x0) / RES)), int(np.ceil((y1 - y0) / RES))
    dst_t = from_origin(x0, y1, RES, RES)
    dst = np.full((h, w), np.nan, "float32")
    with rasterio.open(item.assets["lwir11"].href) as src:
        sb = transform_bounds(CRS, src.crs, x0, y0, x1, y1)
        win = src.window(*sb).round_offsets().round_lengths()
        arr = src.read(1, window=win).astype("float32")
        arr[arr == 0] = np.nan
        reproject(arr, dst, src_transform=src.window_transform(win), src_crs=src.crs,
                  dst_transform=dst_t, dst_crs=CRS, resampling=Resampling.bilinear, src_nodata=np.nan, dst_nodata=np.nan)
    lst = dst * 0.00341802 + 149.0 - 273.15                 # Landsat C2 L2 scale + offset, Kelvin -> deg C
    prof = {"driver": "GTiff", "height": h, "width": w, "count": 1, "dtype": "float32", "crs": CRS,
            "transform": dst_t, "nodata": np.nan, "compress": "deflate"}
    with rasterio.open(path, "w", **prof) as ds:
        ds.write(lst, 1)
        ds.update_tags(scene=item.id, date=f"{item.datetime:%Y-%m-%d}")
    return item.id, f"{item.datetime:%Y-%m-%d}"


def overlay_png(tif, png):
    """Raster as a coloured PNG in EPSG:4326 for the website, with its bounds and value range."""
    import rasterio
    from rasterio.warp import calculate_default_transform, reproject, Resampling
    import matplotlib
    matplotlib.use("Agg")
    from PIL import Image
    with rasterio.open(tif) as src:
        t, w, h = calculate_default_transform(src.crs, "EPSG:4326", src.width, src.height, *src.bounds)
        out = np.full((h, w), np.nan, "float32")
        reproject(src.read(1), out, src_transform=src.transform, src_crs=src.crs, dst_transform=t, dst_crs="EPSG:4326",
                  resampling=Resampling.bilinear, src_nodata=np.nan, dst_nodata=np.nan)
    lo, hi = np.nanpercentile(out, 2), np.nanpercentile(out, 98)
    rgba = (matplotlib.colormaps["inferno"](np.clip((out - lo) / (hi - lo), 0, 1)) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(np.isnan(out), 0, 170)
    Image.fromarray(rgba).save(png)
    west, north = t * (0, 0); east, south = t * (w, h)
    return {"bounds": [[south, west], [north, east]], "min": round(float(lo), 1), "max": round(float(hi), 1)}


def run(ctx):
    import geopandas as gpd, rasterio
    from rasterio.mask import mask
    out = os.path.join(ctx["out"], "p2b_heat")
    os.makedirs(out, exist_ok=True)
    area = gpd.read_file(ctx["detected"], layer="area")
    tif = os.path.join(INPUTS, "cache", f"lst_{ctx['slug']}.tif")
    os.makedirs(os.path.dirname(tif), exist_ok=True)
    if not os.path.exists(tif):
        try:
            fetch_lst(area, tif)
        except ImportError:
            log("   pystac-client / planetary-computer not installed: run  pip install pystac-client planetary-computer"
                "  and then  run.py ... --from p2b  (heat layer skipped for now)")
            return
    with rasterio.open(tif) as ds:
        tags = ds.tags()
        full = ds.read(1)
        city_median = float(np.nanmedian(full))
        sites = gpd.read_file(ctx["layers"], layer="sites")
        vals = []
        for g in sites.geometry:
            try:
                a, _ = mask(ds, [g], crop=True, all_touched=True, nodata=np.nan, filled=True)
                v = float(np.nanmean(a)) if np.isfinite(a).any() else np.nan
            except ValueError:
                v = np.nan
            vals.append(v)
    ring_vals = []
    with rasterio.open(tif) as ds:
        for g in sites.geometry:
            ring = g.buffer(RING_M).difference(g.buffer(30))
            try:
                a, _ = mask(ds, [ring], crop=True, all_touched=False, nodata=np.nan, filled=True)
                ring_vals.append(float(np.nanmean(a)) if np.isfinite(a).any() else np.nan)
            except ValueError:
                ring_vals.append(np.nan)
    sites["ev_surface_temperature_ring"] = np.round(ring_vals, 1)
    sites["ev_surface_temperature_local"] = np.round(np.array(vals) - np.array(ring_vals), 1)
    sites["ev_surface_temperature"] = np.round(vals, 1)
    sites["ev_surface_temperature_anomaly"] = np.round(np.array(vals) - city_median, 1)
    sites.to_file(ctx["layers"], layer="sites", driver="GPKG")
    info = overlay_png(tif, os.path.join(out, "lst.png"))
    info.update({"scene": tags.get("scene"), "date": tags.get("date"), "city_median_c": round(city_median, 1),
                 "source": "Landsat 8/9 C2 L2 ST_B10 via Microsoft Planetary Computer"})
    save_json(info, os.path.join(out, "heat.json"))
    ctx["heat"] = os.path.join(out, "heat.json")
    ctx["heat_png"] = os.path.join(out, "lst.png")
    log(f"   surface temperature: area median {city_median:.1f} °C, sites {np.nanmin(vals):.1f}–{np.nanmax(vals):.1f} °C "
        f"(scene {tags.get('date')})")
