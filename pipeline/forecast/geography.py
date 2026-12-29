"""Static county terrain from Earth Engine: low-lying share, slope, built-up share, distance to the ocean."""
import json
import os
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from .sources import ROOT, counties

OUT = ROOT / "outputs" / "forecast_county_geography.csv"


def _init():
    import ee
    k = json.loads(os.environ["GEE_SERVICE_ACCOUNT_KEY_JSON"])
    ee.Initialize(ee.ServiceAccountCredentials(k["client_email"], key_data=json.dumps(k)), project=os.environ["GEE_PROJECT"])
    return ee


def build():
    if OUT.exists():
        return pd.read_csv(OUT, dtype={"fips": str})
    ee = _init()
    dem = ee.Image("NASA/NASADEM_HGT/001").select("elevation")
    land = ee.Image("JRC/GSW1_4/GlobalSurfaceWater").select("occurrence").unmask(0).lt(50)
    d = dem.updateMask(land)
    ocean = ee.FeatureCollection("USDOS/LSIB_SIMPLE/2017").filter(ee.Filter.inList("country_na", ["United States", "Canada", "Mexico"]))
    landmask = ee.Image(0).paint(ocean, 1).reproject("EPSG:5070", None, 2000)
    dist = landmask.eq(0).fastDistanceTransform(500).sqrt().multiply(0.5).min(300).rename("coast_km")   # evaluated on 500 m pixels; capped
    built = ee.ImageCollection("ESA/WorldCover/v200").first().eq(50).rename("built")
    img = (ee.Image.cat([d.lt(2).rename("lt2"), d.lt(4).rename("lt4"), d.lt(8).rename("lt8"),
                         d.rename("elev"), ee.Terrain.slope(dem).rename("slope"), built]).float().addBands(dist.float()))
    fc = ee.FeatureCollection("TIGER/2018/Counties")
    keep = set(counties().fips)

    def run(st):
        r = img.reduceRegions(collection=fc.filter(ee.Filter.eq("STATEFP", st)).select(["GEOID"]),
                              reducer=ee.Reducer.mean(), scale=500, tileScale=4)
        return [f["properties"] for f in r.select([".*"], None, False).getInfo()["features"]]

    states = sorted({f[:2] for f in keep})
    with ThreadPoolExecutor(12) as ex:
        rows = [x for part in ex.map(run, states) for x in part]
    g = pd.DataFrame(rows).rename(columns={"GEOID": "fips"})
    g = g[g.fips.isin(keep)].round(4).sort_values("fips")
    g.to_csv(OUT, index=False)
    return g


if __name__ == "__main__":
    g = build()
    print(len(g), g.isna().mean().to_dict())
    print(g[g.fips.isin(["48201", "48167", "12071", "22071", "08031", "12087"])].to_string())
