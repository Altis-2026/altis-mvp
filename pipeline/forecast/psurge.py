"""NHC probabilistic storm surge (P-Surge) at coastal census tracts.

Each file gives, for one advisory, the water height above NAVD88 that has a 10, 20,
30, 40 or 50% chance of being exceeded. Archived from 2012, published live for
active storms once a hurricane or storm-surge watch is near.
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

from .sources import CACHE

BASE = "https://www.nhc.noaa.gov/gis"
UA = {"User-Agent": "altis-forecast/1.0"}
LEVELS = (10, 20, 30, 40, 50)
FT = 0.3048


def runs(storm: str) -> list[pd.Timestamp]:
    """Advisory times with surge files for a storm (ALnnyyyy)."""
    r = requests.get(f"{BASE}/archive_psurge_results.php", params={"id": storm[:4].lower(), "year": storm[4:]}, headers=UA, timeout=60)
    r.raise_for_status()
    return sorted({pd.to_datetime(x, format="%Y%m%d%H") for x in re.findall(rf"{storm.lower()}_esurge10_(\d{{10}})\.zip", r.text)})


def _rings(shp: bytes):
    """Polygon shapefile -> list of rings per record."""
    pos, out = 100, []
    while pos + 8 <= len(shp):
        n = struct.unpack(">i", shp[pos + 4:pos + 8])[0] * 2; c = shp[pos + 8:pos + 8 + n]; pos += 8 + n
        if struct.unpack("<i", c[:4])[0] not in (5, 15, 25):
            out.append([]); continue
        np_, nt = struct.unpack("<ii", c[36:44]); parts = list(struct.unpack(f"<{np_}i", c[44:44 + 4 * np_])) + [nt]
        xy = np.frombuffer(c, "<f8", 2 * nt, 44 + 4 * np_).reshape(-1, 2); out.append([xy[a:b] for a, b in zip(parts, parts[1:])])
    return out


def _dbf_values(dbf: bytes) -> np.ndarray:
    """The height column; its name varies by file (SURGE90, TCSRG2080, ...)."""
    nrec, hdr, rec = struct.unpack("<IHH", dbf[4:12]); off, p = 1, 32
    while dbf[p] != 0x0D:
        name = dbf[p:p + 11].split(b"\0")[0].decode(); ln = dbf[p + 16]
        if name.upper() != "POINTID":
            return np.array([float(dbf[hdr + i * rec + off:hdr + i * rec + off + ln]) for i in range(nrec)])
        off += ln; p += 32
    raise ValueError("no surge column")


def cells(zip_bytes: bytes) -> np.ndarray:
    """lon, lat, height (m) sampled along the edges of every surge polygon.

    The files merge about 600 m model cells of equal height into polygons, so their
    vertices trace the cells and are dense enough to use as sample points."""
    z = zipfile.ZipFile(io.BytesIO(zip_bytes)); shp = next((n for n in z.namelist() if n.endswith(".shp")), None)
    if shp is None:                     # a few archived files are empty
        return np.zeros((0, 3))
    v = _dbf_values(z.read(shp[:-3] + "dbf")); R = _rings(z.read(shp))
    parts = [np.c_[r, np.full(len(r), h * FT)] for h, rec in zip(v, R) for r in rec]
    return np.concatenate(parts) if parts else np.zeros((0, 3))


def at_points(c: np.ndarray, lat, lon, km=6.0) -> np.ndarray:
    """Median height of the samples nearest each point; NaN when none is within `km`."""
    from scipy.spatial import cKDTree
    out = np.full(len(lat), np.nan)
    if not len(c):
        return out
    k = np.cos(np.radians(33))
    d, i = cKDTree(np.c_[c[:, 0] * k, c[:, 1]]).query(np.c_[np.asarray(lon) * k, lat], k=9, distance_upper_bound=km / 111)
    h = np.where(np.isfinite(d), c[np.minimum(i, len(c) - 1), 2], np.nan); ok = np.isfinite(d).any(1)
    out[ok] = np.nanmedian(h[ok], axis=1)
    return out


def heights(storm: str, when: pd.Timestamp, lat, lon, levels=LEVELS) -> np.ndarray | None:
    """points x levels heights in m above NAVD88, or None if that run was not published."""
    def one(p):
        f = CACHE / "psurge" / f"{storm}_{p}_{when:%Y%m%d%H}.zip"
        if not f.exists():
            r = requests.get(f"{BASE}/storm_surge/{storm.lower()}_esurge{p}_{when:%Y%m%d%H}.zip", headers=UA, timeout=120)
            if r.status_code != 200 or r.content[:2] != b"PK":
                return None
            f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(r.content)
        return at_points(cells(f.read_bytes()), lat, lon)
    with ThreadPoolExecutor(5) as ex:
        h = list(ex.map(one, levels))
    return None if any(x is None or np.isnan(x).all() for x in h) else np.stack(h, 1)
