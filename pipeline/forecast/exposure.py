"""Policies in force per county, quarter and risk class, from 75M policy terms."""
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .sources import CACHE

Q = pd.date_range("2009-01-01", "2026-10-01", freq="QS")
COLS = ["censusGeoid", "policyEffectiveDate", "policyTerminationDate", "cancellationDateOfFloodPolicy", "ratedFloodZone",
        "policyCount", "totalBuildingInsuranceCoverage", "totalContentsInsuranceCoverage",
        "postFIRMConstructionIndicator", "elevatedBuildingIndicator"]
KEY = ["fips", "zone", "post", "elev", "q"]


def zone_group(s: pd.Series) -> np.ndarray:
    """V = coastal wave zone, A = 1%-a-year floodplain, X = everything else."""
    z = s.fillna("").str.upper().str.strip().str[:1]
    return np.where(z == "V", "V", np.where(z == "A", "A", "X"))


def _group(rgs):
    import pyarrow.parquet as pq
    f = pq.ParquetFile(CACHE / "policies.parquet")
    parts = []
    for rg in rgs:
        d = f.read_row_group(rg, columns=COLS).to_pandas()
        d = d[d.censusGeoid.notna()]
        day = lambda c: pd.to_datetime(d[c], errors="coerce").dt.tz_localize(None).to_numpy().astype("datetime64[D]")  # noqa: E731
        eff, end, can = day("policyEffectiveDate"), day("policyTerminationDate"), day("cancellationDateOfFloodPolicy")
        end = np.where(np.isnat(end), np.datetime64("1900-01-01", "D"), end)
        end = np.where(~np.isnat(can) & (can < end), can, end)      # cancelled early
        qd = Q.values.astype("datetime64[D]")
        a, b = np.searchsorted(qd, eff), np.searchsorted(qd, end)
        d = pd.DataFrame({"fips": d.censusGeoid.str.zfill(11).str[:5].to_numpy(), "zone": zone_group(d.ratedFloodZone),
                          "post": d.postFIRMConstructionIndicator.fillna(False).astype("int8").to_numpy(),
                          "elev": d.elevatedBuildingIndicator.fillna(False).astype("int8").to_numpy(),
                          "n": 1, "units": d.policyCount.fillna(1).clip(1).to_numpy(float),
                          "bcov": d.totalBuildingInsuranceCoverage.fillna(0).to_numpy(float),
                          "ccov": d.totalContentsInsuranceCoverage.fillna(0).to_numpy(float), "a": a, "b": b})
        d = d[d.b > d.a]
        v = ["n", "units", "bcov", "ccov"]
        s = d.rename(columns={"a": "q"}).groupby(KEY)[v].sum()
        e = d.rename(columns={"b": "q"}).groupby(KEY)[v].sum()
        parts.append(s.sub(e, fill_value=0))
    return pd.concat(parts).groupby(level=KEY).sum()


def build():
    out = CACHE / "exposure.parquet"
    if out.exists():
        return pd.read_parquet(out)
    import pyarrow.parquet as pq
    n = pq.ParquetFile(CACHE / "policies.parquet").metadata.num_row_groups
    chunks = [list(range(i, min(n, i + 12))) for i in range(0, n, 12)]
    with ProcessPoolExecutor(4) as ex:
        d = pd.concat(ex.map(_group, chunks)).groupby(level=KEY).sum().reset_index()
    parts = []
    for v in ["n", "units", "bcov", "ccov"]:
        w = d.pivot_table(index=KEY[:4], columns="q", values=v, fill_value=0).reindex(columns=range(len(Q)), fill_value=0)
        parts.append(w.cumsum(axis=1).clip(lower=0).stack().rename(v))
    e = pd.concat(parts, axis=1).reset_index()
    e["date"] = Q[e.q.to_numpy()]
    e = e[e.n > 0].drop(columns="q")
    e.to_parquet(out)
    return e


if __name__ == "__main__":
    e = build()
    print(e.groupby("date").n.sum().iloc[::4].map("{:,.0f}".format).to_string())
