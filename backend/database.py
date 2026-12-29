"""
database.py — In-memory event data + SQLite for carrier portfolios.

Event data (Harvey / Ian) loads from outputs/*.csv at startup.
Portfolio data lives in SQLite so it persists across server restarts.
"""
import json
import os
import sqlite3
import uuid
from contextvars import ContextVar
from datetime import datetime
import pandas as pd
import numpy as np
from pipeline.config import ASSUMED_COST_PER_FIELD_VISIT_USD
from pathlib import Path

BASE_DIR    = Path(__file__).parent.parent
OUTPUT_DIR  = BASE_DIR / 'outputs'   # pre-baked event CSVs ship with the code

# Writable state (the SQLite DB + cached thumbnails) lives under DATA_DIR,
# which defaults to the repo directory for local dev (unchanged behavior) but
# can be pointed at a mounted persistent volume in production — e.g. Railway
# volume at /data — so portfolios and cached imagery survive a redeploy
# instead of vanishing with the container's ephemeral filesystem.
DATA_DIR    = Path(os.getenv('DATA_DIR', str(BASE_DIR)))
DB_PATH     = DATA_DIR / 'altis.db'
CACHE_DIR   = DATA_DIR / 'cache' / 'sar'

DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ── In-memory event data (loaded once at startup) ────────────────────────────

_event_cache: dict = {}

def load_event_data(event_id: str) -> pd.DataFrame | None:
    """
    Load and merge final triage + lat/lon for an event.
    Cached in memory after first load.
    """
    if event_id in _event_cache:
        return _event_cache[event_id]

    final_path = OUTPUT_DIR / f"{event_id}_final.csv"
    props_path = OUTPUT_DIR / f"{event_id}_properties.csv"

    if not final_path.exists():
        return None

    df = pd.read_csv(final_path)

    # Merge lat/lon from properties CSV if available and not already in final
    if props_path.exists() and 'latitude' not in df.columns:
        props = pd.read_csv(props_path)[['property_id', 'latitude', 'longitude']]
        df = df.merge(props, on='property_id', how='left')

    # Assign pin colors
    COLOR_MAP = {
        'Dispatch':       '#FF4444',
        'Remote-Approve': '#4CAF82',
        'Remote-Deny':    '#6B8FA3',
        'Review':         '#FFB347',
    }
    df['color'] = df['impact_class'].map(COLOR_MAP).fillna('#6B8FA3')

    # Drop rows without coordinates
    df = df.dropna(subset=['latitude', 'longitude'])

    df = attach_gauge_depth(df, event_id)

    _event_cache[event_id] = df
    return df


GAUGE_CONFLICT_MIN_FT = 1.0   # river crest implies >= this much water...
RADAR_DRY_MAX_PCT = 5.0       # ...where radar saw (almost) none


def attach_gauge_depth(df: pd.DataFrame, event_id: str) -> pd.DataFrame:
    """Merge the river-gauge depth (pipeline/05_gauge_depth.py) when present,
    and flag gauge-radar conflicts: properties the river crest says were under
    >= 1 ft of water but the radar called dry. These are the likeliest missed
    claims, so they are surfaced for review; the triage class is not changed
    automatically."""
    path = OUTPUT_DIR / f"{event_id}_gauge_depth.csv"
    if not path.exists() or 'property_id' not in df.columns:
        return df
    g = pd.read_csv(path)
    keep = ['property_id', 'gauge_depth_ft', 'gauge_wse_ft', 'gauge_dist_m', 'gauge_river']
    df = df.drop(columns=[c for c in keep[1:] if c in df.columns]).merge(
        g[[c for c in keep if c in g.columns]], on='property_id', how='left')
    radar_dry = pd.to_numeric(df.get('pct_flooded'), errors='coerce').fillna(0) <= RADAR_DRY_MAX_PCT
    gauge_wet = pd.to_numeric(df['gauge_depth_ft'], errors='coerce').fillna(0) >= GAUGE_CONFLICT_MIN_FT
    df['gauge_conflict'] = (radar_dry & gauge_wet).astype(int)
    return df


def get_event_stats(df: pd.DataFrame) -> dict:
    total         = len(df)
    dispatch      = int((df['impact_class'] == 'Dispatch').sum())
    remote_approve = int((df['impact_class'] == 'Remote-Approve').sum())
    remote_deny   = int((df['impact_class'] == 'Remote-Deny').sum())
    review        = int((df['impact_class'] == 'Review').sum())
    remote_total  = remote_approve + remote_deny
    return {
        'total':            total,
        'dispatch':         dispatch,
        'remote_approve':   remote_approve,
        'remote_deny':      remote_deny,
        'review':           review,
        'remote_total':     remote_total,
        'estimated_savings': remote_total * ASSUMED_COST_PER_FIELD_VISIT_USD,
        'pct_remote':       round(remote_total / total * 100, 1) if total > 0 else 0,
        'gauge_conflicts':  int(df['gauge_conflict'].sum()) if 'gauge_conflict' in df.columns else None,
    }


# ── Company isolation ─────────────────────────────────────────────────────────
# The company whose data this request may see. None = the shared demo workspace.
# Set once per request by backend/accounts.py. Every query below on company data
# filters on it, so an unset value can only ever show demo data.
current_org: ContextVar = ContextVar('current_org', default=None)


def _mine(conn, portfolio_id: str) -> bool:
    """Does this portfolio belong to the current company?"""
    row = conn.execute("SELECT org_id FROM portfolios WHERE id = ?", (portfolio_id,)).fetchone()
    return (row[0] if row else None) == current_org.get()


def _must_be_mine(conn, portfolio_id: str):
    if not _mine(conn, portfolio_id):
        conn.close()
        raise PermissionError("That portfolio belongs to another company.")


# ── SQLite: portfolios ────────────────────────────────────────────────────────

def init_db():
    """Create tables if they don't exist."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolios (
            id TEXT PRIMARY KEY,
            created_at TEXT DEFAULT (datetime('now')),
            total_count INTEGER,
            geocoded_count INTEGER,
            center_lat REAL,
            center_lon REAL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_properties (
            portfolio_id TEXT,
            property_id TEXT,
            policy_number TEXT,
            address TEXT,
            coverage_amount REAL,
            latitude REAL,
            longitude REAL,
            matched_address TEXT,
            PRIMARY KEY (portfolio_id, property_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_results (
            portfolio_id TEXT,
            event_id TEXT,
            property_id TEXT,
            impact_class TEXT,
            max_depth_ft REAL,
            pct_flooded REAL,
            confidence_score INTEGER,
            adjuster_note TEXT,
            PRIMARY KEY (portfolio_id, event_id, property_id)
        )
    """)
    # Round-7 fields (severity $, rainfall, FEMA zone, duration, cross-checks…)
    # ride in one JSON column so reloading a saved analysis keeps everything.
    try:
        conn.execute("ALTER TABLE analysis_results ADD COLUMN extra_json TEXT")
    except sqlite3.OperationalError:
        pass  # column already exists
    # Round-9: city/state/zip persisted for the zone-summary state breakdown.
    for col in ('city', 'state', 'zip'):
        try:
            conn.execute(f"ALTER TABLE portfolio_properties ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    # Policy terms (deductible, replacement cost, valuation basis, contents) ride
    # in one JSON column so older databases migrate without a table rebuild.
    try:
        conn.execute("ALTER TABLE portfolio_properties ADD COLUMN terms_json TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute("""
        CREATE TABLE IF NOT EXISTS analysis_meta (
            portfolio_id TEXT,
            event_id TEXT,
            meta_json TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (portfolio_id, event_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pending_uploads (
            id TEXT PRIMARY KEY,
            created_at TEXT DEFAULT (datetime('now')),
            filename TEXT,
            raw_json TEXT,
            suggested_mapping_json TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS adjuster_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT DEFAULT (datetime('now')),
            property_id TEXT,
            event_id TEXT,
            portfolio_id TEXT,
            agree INTEGER,
            original_class TEXT,
            corrected_class TEXT,
            note TEXT,
            address TEXT
        )
    """)
    # Structure observations an adjuster reads off street-level imagery. Added
    # after the fact so existing databases migrate in place.
    for col in ('first_floor_type', 'storeys_observed', 'has_basement'):
        try:
            conn.execute(f"ALTER TABLE adjuster_feedback ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass  # column already exists
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            id TEXT PRIMARY KEY,
            created_at TEXT DEFAULT (datetime('now')),
            detected_at TEXT,
            event_id TEXT,
            title TEXT,
            source TEXT,
            status TEXT,
            bbox_json TEXT,
            note TEXT
        )
    """)
    for table in ('portfolios', 'pending_uploads', 'adjuster_feedback', 'pipeline_runs'):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN org_id TEXT")
        except sqlite3.OperationalError:
            pass  # column already exists
    from backend import accounts, alerts
    accounts.init(conn)
    alerts.init(conn)
    conn.commit()
    conn.close()


def save_portfolio(portfolio_id: str, properties: list, center: dict,
                   geocoded_count: int):
    conn = sqlite3.connect(str(DB_PATH))
    if conn.execute("SELECT 1 FROM portfolios WHERE id = ?", (portfolio_id,)).fetchone():
        _must_be_mine(conn, portfolio_id)
    conn.execute("""
        INSERT OR REPLACE INTO portfolios
        (id, total_count, geocoded_count, center_lat, center_lon, org_id)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (portfolio_id, len(properties), geocoded_count,
          center['lat'], center['lon'], current_org.get()))

    conn.executemany("""
        INSERT OR REPLACE INTO portfolio_properties
        (portfolio_id, property_id, policy_number, address,
         coverage_amount, latitude, longitude, matched_address,
         city, state, zip, terms_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [(portfolio_id, p['property_id'], p.get('policy_number', ''),
           p['address'], p.get('coverage_amount', 0),
           p['latitude'], p['longitude'], p.get('matched_address', ''),
           p.get('city', ''), p.get('state', ''), p.get('zip', ''),
           json.dumps(p['terms']) if p.get('terms') else None)
          for p in properties])

    conn.commit()
    conn.close()


def list_portfolios() -> list:
    """Summary metadata for the current company's portfolios, newest first."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT id, created_at, total_count, geocoded_count, center_lat, center_lon
        FROM portfolios
        WHERE org_id IS ?
        ORDER BY created_at DESC
    """, (current_org.get(),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_portfolio(portfolio_id: str) -> list | None:
    conn = sqlite3.connect(str(DB_PATH))
    if not _mine(conn, portfolio_id):
        conn.close()
        return None
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM portfolio_properties WHERE portfolio_id = ?",
        (portfolio_id,)
    ).fetchall()
    conn.close()
    if not rows:
        return None
    out = []
    for r in rows:
        d = dict(r)
        raw = d.pop('terms_json', None)
        if raw:
            try:
                d['terms'] = json.loads(raw)
            except ValueError:
                pass
        out.append(d)
    return out


# Columns stored natively in analysis_results; everything else in a result row
# is preserved via extra_json so richer live-analysis fields survive reloads.
_NATIVE_RESULT_KEYS = {
    'portfolio_id', 'event_id', 'property_id', 'impact_class', 'max_depth_ft',
    'pct_flooded', 'confidence_score', 'adjuster_note',
    # portfolio_properties columns (re-joined on read, don't duplicate):
    'policy_number', 'address', 'coverage_amount', 'latitude', 'longitude',
    'matched_address', 'terms', 'terms_json',
}


def save_analysis_results(portfolio_id: str, event_id: str, results: list):
    import json as _json
    conn = sqlite3.connect(str(DB_PATH))
    _must_be_mine(conn, portfolio_id)
    conn.executemany("""
        INSERT OR REPLACE INTO analysis_results
        (portfolio_id, event_id, property_id, impact_class,
         max_depth_ft, pct_flooded, confidence_score, adjuster_note, extra_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [(portfolio_id, event_id,
           r['property_id'], r['impact_class'], r['max_depth_ft'],
           r['pct_flooded'], r['confidence_score'], r['adjuster_note'],
           _json.dumps({k: v for k, v in r.items()
                        if k not in _NATIVE_RESULT_KEYS}))
          for r in results])
    conn.commit()
    conn.close()


def get_analysis_results(portfolio_id: str, event_id: str) -> list | None:
    import json as _json
    conn = sqlite3.connect(str(DB_PATH))
    if not _mine(conn, portfolio_id):
        conn.close()
        return None
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT pp.*, ar.impact_class, ar.max_depth_ft, ar.pct_flooded,
               ar.confidence_score, ar.adjuster_note, ar.extra_json
        FROM portfolio_properties pp
        LEFT JOIN analysis_results ar
          ON ar.portfolio_id = pp.portfolio_id
          AND ar.event_id = ?
          AND ar.property_id = pp.property_id
        WHERE pp.portfolio_id = ?
    """, (event_id, portfolio_id)).fetchall()
    conn.close()
    if not rows:
        return None
    out = []
    for r in rows:
        d = dict(r)
        raw_terms = d.pop('terms_json', None)
        if raw_terms:
            try:
                d['terms'] = _json.loads(raw_terms)
            except (ValueError, TypeError):
                pass
        extra = d.pop('extra_json', None)
        if extra:
            try:
                d.update(_json.loads(extra))
            except (ValueError, TypeError):
                pass
        out.append(d)
    return out


def save_analysis_meta(portfolio_id: str, event_id: str, meta: dict):
    import json as _json
    conn = sqlite3.connect(str(DB_PATH))
    _must_be_mine(conn, portfolio_id)
    conn.execute("""
        INSERT OR REPLACE INTO analysis_meta (portfolio_id, event_id, meta_json)
        VALUES (?, ?, ?)
    """, (portfolio_id, event_id, _json.dumps(meta)))
    conn.commit()
    conn.close()


def get_analysis_meta(portfolio_id: str, event_id: str) -> dict | None:
    import json as _json
    conn = sqlite3.connect(str(DB_PATH))
    if not _mine(conn, portfolio_id):
        conn.close()
        return None
    row = conn.execute(
        "SELECT meta_json FROM analysis_meta WHERE portfolio_id = ? AND event_id = ?",
        (portfolio_id, event_id)).fetchone()
    conn.close()
    if not row or not row[0]:
        return None
    try:
        return _json.loads(row[0])
    except (ValueError, TypeError):
        return None


def get_analyzed_depth(property_id: str) -> float | None:
    """
    Largest flood depth recorded for a property across the current company's
    saved analyses. Lets the SAR thumbnail endpoint render the flood signature for
    an *uploaded* property once it has been analyzed against an event — event
    data alone doesn't know about portfolio property ids.
    """
    conn = sqlite3.connect(str(DB_PATH))
    row = conn.execute(
        """SELECT MAX(r.max_depth_ft) FROM analysis_results r
           LEFT JOIN portfolios p ON p.id = r.portfolio_id
           WHERE r.property_id = ? AND p.org_id IS ?""",
        (property_id, current_org.get()),
    ).fetchone()
    conn.close()
    return float(row[0]) if row and row[0] is not None else None


# ── SAR thumbnail helpers ─────────────────────────────────────────────────────

def get_cached_thumbnail(property_id: str, is_post: bool) -> str | None:
    """Return cached GEE thumbnail base64 if it exists."""
    label = 'post' if is_post else 'pre'
    path  = CACHE_DIR / f"{property_id}_{label}.b64"
    if path.exists():
        return path.read_text()
    return None


def save_thumbnail_cache(property_id: str, is_post: bool, data_url: str):
    label = 'post' if is_post else 'pre'
    path  = CACHE_DIR / f"{property_id}_{label}.b64"
    path.write_text(data_url)


# ── SQLite: pending uploads (bridge between upload preview + confirm) ────────

def save_pending_upload(filename: str, raw_rows: list, suggested_mapping: dict) -> str:
    """Persist a parsed-but-unconfirmed upload. Returns the new upload_id."""
    upload_id = uuid.uuid4().hex[:12]
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("""
        INSERT INTO pending_uploads (id, filename, raw_json, suggested_mapping_json, org_id)
        VALUES (?, ?, ?, ?, ?)
    """, (upload_id, filename, json.dumps(raw_rows), json.dumps(suggested_mapping), current_org.get()))
    conn.commit()
    conn.close()
    return upload_id


def get_pending_upload(upload_id: str) -> dict | None:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM pending_uploads WHERE id = ? AND org_id IS ?", (upload_id, current_org.get())
    ).fetchone()
    conn.close()
    if row is None:
        return None
    d = dict(row)
    d['raw_rows'] = json.loads(d.pop('raw_json'))
    d['suggested_mapping'] = json.loads(d.pop('suggested_mapping_json'))
    return d


def delete_pending_upload(upload_id: str):
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("DELETE FROM pending_uploads WHERE id = ? AND org_id IS ?", (upload_id, current_org.get()))
    conn.commit()
    conn.close()


# ── SQLite: adjuster feedback (human-in-the-loop ground truth) ──────────────

FIRST_FLOOR_TYPES = ('slab', 'crawlspace', 'raised', 'piers', 'basement', '')


def save_feedback(property_id: str, event_id: str, agree: bool,
                  original_class: str = '', corrected_class: str = '',
                  note: str = '', address: str = '', portfolio_id: str = '',
                  first_floor_type: str = '', storeys_observed=None,
                  has_basement=None) -> int:
    """
    Persist one adjuster verdict on a property. Returns the new row id.

    The three structure fields are what a human can read off street-level
    imagery that the satellite cannot see: how the first floor sits relative
    to grade, how many storeys there are, and whether there is a basement.
    They matter because severity.py converts depth to dollars through a
    depth-damage curve that assumes depth above the FINISHED FLOOR — and the
    pipeline only measures depth above GROUND. A slab-on-grade house and one
    raised 4ft on piers take very different losses from identical water.

    Unrecognised first_floor_type values are stored as '' rather than
    rejected: this is an observation field, and a typo should not lose the
    rest of an adjuster's verdict.
    """
    ff = str(first_floor_type or '').strip().lower()
    if ff not in FIRST_FLOOR_TYPES:
        ff = ''
    try:
        storeys = str(int(storeys_observed)) if storeys_observed not in (None, '') else ''
    except (TypeError, ValueError):
        storeys = ''
    basement = '' if has_basement is None else ('1' if has_basement else '0')

    conn = sqlite3.connect(str(DB_PATH))
    cur = conn.execute("""
        INSERT INTO adjuster_feedback
        (property_id, event_id, portfolio_id, agree, original_class,
         corrected_class, note, address,
         first_floor_type, storeys_observed, has_basement, org_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (property_id, event_id, portfolio_id, 1 if agree else 0,
          original_class, corrected_class, note, address,
          ff, storeys, basement, current_org.get()))
    conn.commit()
    fid = cur.lastrowid
    conn.close()
    return fid


def get_feedback_for_event(event_id: str) -> list:
    """Most recent verdict per property for an event, newest first."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT * FROM adjuster_feedback
        WHERE event_id = ? AND org_id IS ?
        ORDER BY created_at DESC
    """, (event_id, current_org.get())).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_feedback_summary(event_id: str) -> dict:
    """Counts used by the UI badge: total verdicts, agree, disagree, corrected."""
    conn = sqlite3.connect(str(DB_PATH))
    row = conn.execute("""
        SELECT COUNT(*) AS total,
               COALESCE(SUM(agree), 0) AS agreed,
               COALESCE(SUM(CASE WHEN corrected_class != '' AND corrected_class IS NOT NULL
                                 THEN 1 ELSE 0 END), 0) AS corrected
        FROM adjuster_feedback WHERE event_id = ? AND org_id IS ?
    """, (event_id, current_org.get())).fetchone()
    conn.close()
    total, agreed, corrected = (row[0] or 0), (row[1] or 0), (row[2] or 0)
    return {'total': total, 'agreed': agreed,
            'disagreed': total - agreed, 'corrected': corrected}


# ── SQLite: pipeline runs (monitor → pipeline queue) ────────────────────────

def save_run(title: str, source: str, event_id: str = '', status: str = 'queued',
             bbox: list = None, note: str = '', detected_at: str = '') -> dict:
    """Enqueue (or record) a pipeline run. Returns the stored row as a dict."""
    run_id = uuid.uuid4().hex[:12]
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("""
        INSERT INTO pipeline_runs
        (id, detected_at, event_id, title, source, status, bbox_json, note, org_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (run_id, detected_at or datetime.utcnow().isoformat(), event_id, title,
          source, status, json.dumps(bbox) if bbox else None, note, current_org.get()))
    conn.commit()
    conn.close()
    return get_run(run_id)


def get_run(run_id: str) -> dict | None:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM pipeline_runs WHERE id = ? AND org_id IS ?",
                       (run_id, current_org.get())).fetchone()
    conn.close()
    if row is None:
        return None
    d = dict(row)
    d['bbox'] = json.loads(d.pop('bbox_json')) if d.get('bbox_json') else None
    return d


def list_runs(limit: int = 50) -> list:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    # storms found by the monitor are public news, so every company sees those
    rows = conn.execute(
        """SELECT * FROM pipeline_runs
           WHERE org_id IS ? OR (org_id IS NULL AND source LIKE 'monitor:%')
           ORDER BY created_at DESC LIMIT ?""", (current_org.get(), limit)
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d['bbox'] = json.loads(d.pop('bbox_json')) if d.get('bbox_json') else None
        out.append(d)
    return out


def update_run_status(run_id: str, status: str):
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("UPDATE pipeline_runs SET status = ? WHERE id = ? AND org_id IS ?",
                 (status, run_id, current_org.get()))
    conn.commit()
    conn.close()
