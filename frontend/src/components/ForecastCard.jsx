import { useState, useEffect } from 'react';
import { api } from '../services/api.js';

/* ForecastCard: how many flood claims a storm will produce, and where.
   Active Atlantic storms are forecast live. Past storms (2019-2025) replay a
   model trained only on 1997-2018, next to what actually happened. */

const n0 = (v) => (v == null ? '—' : Math.round(v).toLocaleString());
const usd = (v) => (v >= 1e9 ? `$${(v / 1e9).toFixed(1)}B` : v >= 1e6 ? `$${(v / 1e6).toFixed(0)}M` : `$${n0(v)}`);
const pct = (v) => `${Math.round(v * 100)}%`;
const RAMP = ['#12405f', '#1f6a94', '#3d97c4', '#7cc4e4', '#d3eefa'];   // one hue, dark to bright on the dark globe
export const FORECAST_STOPS = [1, 10, 100, 1000, 5000];

export default function ForecastCard({ portfolioId, onMap }) {
  const [idx, setIdx] = useState(null);
  const [sel, setSel] = useState(null);          // { kind, id, name }
  const [data, setData] = useState(null);
  const [stage, setStage] = useState('after');
  const [book, setBook] = useState(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    let alive = true;
    api.getForecastIndex().then(d => alive && setIdx(d)).catch(e => alive && setErr(e?.detail || 'Forecast unavailable.'));
    return () => { alive = false; onMap?.(null); };
  }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setData(null); setErr(''); setStage('after'); onMap?.(null);
    if (!sel) return undefined;
    let alive = true;
    api.getForecast(sel.kind, sel.id).then(d => alive && setData(d)).catch(e => alive && setErr(e?.detail || 'Forecast could not run.'));
    return () => { alive = false; };
  }, [sel]);  // eslint-disable-line react-hooks/exhaustive-deps

  const live = sel?.kind === 'live';
  const ready = !!data && (!live || data.available);
  useEffect(() => {
    if (!ready) return undefined;
    let alive = true;
    api.getForecastMap(sel.kind, sel.id, stage).then(g => alive && onMap?.(g)).catch(() => alive && onMap?.(null));
    return () => { alive = false; };
  }, [ready, stage]);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setBook(null);
    if (!ready || !portfolioId) return undefined;
    let alive = true;
    api.getForecastPortfolio(sel.kind, sel.id, portfolioId).then(b => alive && setBook(b?.available ? b : null)).catch(() => {});
    return () => { alive = false; };
  }, [ready, portfolioId]);  // eslint-disable-line react-hooks/exhaustive-deps

  const t = idx?.tested;
  const rows = !ready ? [] : live
    ? data.counties.slice(0, 8).map(c => ({ k: c.fips, name: c.name, a: c.claims }))
    : [...data.counties].sort((x, y) => (y[col(stage)] || 0) - (x[col(stage)] || 0)).slice(0, 8)
        .map(c => ({ k: c[0], name: c[1], a: stage === 'before' ? c[4] : c[2], b: c[3] }));

  return (
    <div style={card} data-testid="forecast-card">
      <div style={hdr}>Claims forecast</div>
      <div style={muted}>How many flood claims a storm will produce, by county. Counts are for the National Flood Insurance Program (NFIP).</div>

      {idx && idx.active.length === 0 && <div style={{ ...muted, marginTop: 6 }}>{idx.error || 'No active Atlantic storm to forecast right now.'}</div>}
      {idx?.active.map(s => (
        <button key={s.storm_id} style={btn(sel?.id === s.storm_id)} onClick={() => setSel({ kind: 'live', id: s.storm_id, name: s.name })}>
          Forecast {s.classification} {s.name}
        </button>
      ))}
      {idx?.replays.length > 0 && (
        <select aria-label="Replay a past storm" style={input} value={live ? '' : sel?.id || ''}
                onChange={e => setSel(e.target.value ? { kind: 'replay', id: e.target.value } : null)}>
          <option value="">Replay a past storm…</option>
          {idx.replays.map(s => <option key={s.storm_id} value={s.storm_id}>{s.name} {s.year}</option>)}
        </select>
      )}
      {err && <div role="alert" style={{ fontSize: '0.68rem', color: '#FFB347', marginTop: 6 }}>{err}</div>}
      {sel && !data && !err && <div style={{ ...muted, marginTop: 8 }}>{live ? 'Running on the latest NOAA forecast. The first run takes up to a minute…' : 'Loading…'}</div>}
      {data && live && !data.available && <div style={{ ...muted, marginTop: 8 }}>{data.reason}</div>}

      {ready && live && (
        <div style={{ marginTop: 10 }}>
          <Big value={n0(data.total)} label={`claims expected (range ${n0(data.low)} to ${n0(data.high)})`} />
          {data.without_surge != null && <Line label="From rain and wind alone" value={n0(data.without_surge)} />}
          <div style={muted}>
            NOAA rain run {data.weather_run}.{SURGE[data.surge_source] ? ` ${SURGE[data.surge_source]}` : ''}{' '}
            {data.note || 'On past storms the surge number was closer for the largest storms but too high for many moderate ones. Plan for the range, not the middle number.'}
          </div>
        </div>
      )}

      {ready && !live && (
        <div style={{ marginTop: 10 }}>
          <Line label="Actual claims" value={n0(data.actual)} strong />
          {data.before != null
            ? <Line label={`Forecast before landfall (${data.before_issued})`} value={n0(data.before)}
                    sub={data.before_no_surge != null ? `${n0(data.before_no_surge)} from rain and wind alone` : undefined} />
            : <Line label="Forecast before landfall" value="not available" />}
          <Line label="Forecast after the storm" value={n0(data.after)} sub={`range ${n0(data.after_low)} to ${n0(data.after_high)}`} />
          <Line label="After 3 days of opened claims" value={n0(data.updated['3'][0])} sub={`range ${n0(data.updated['3'][1])} to ${n0(data.updated['3'][2])}`} />
          <Line label="Paid: actual, and forecast after the storm" value={`${usd(data.paid)}, ${usd(data.after_usd)}`} sub={`range ${usd(data.after_usd_low)} to ${usd(data.after_usd_high)}`} />
          <div style={{ display: 'flex', gap: 4, marginTop: 8 }} role="group" aria-label="Map shows">
            {[['before', 'Before'], ['after', 'After'], ['actual', 'Actual']].filter(([k]) => k !== 'before' || data.before != null).map(([k, l]) => (
              <button key={k} aria-pressed={stage === k} onClick={() => setStage(k)} style={{ ...btn(stage === k), marginTop: 0, flex: 1 }}>{l}</button>
            ))}
          </div>
        </div>
      )}

      {rows.length > 0 && (
        <>
          <Legend />
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.68rem', fontVariantNumeric: 'tabular-nums' }}>
            <thead><tr>
              <th style={{ ...th, textAlign: 'left' }}>County</th><th style={th}>Forecast</th>{!live && <th style={th}>Actual</th>}
            </tr></thead>
            <tbody>{rows.map(r => (
              <tr key={r.k}><td style={{ ...td, textAlign: 'left' }}>{r.name}</td><td style={td}>{n0(r.a)}</td>{!live && <td style={td}>{n0(r.b)}</td>}</tr>
            ))}</tbody>
          </table>
        </>
      )}

      {book && (
        <div style={{ marginTop: 10 }}>
          <Big value={book.expected_claims < 10 ? book.expected_claims : n0(book.expected_claims)}
               label={`claims expected in your portfolio (range ${n0(book.low)} to ${n0(book.high)})`} />
          <div style={muted}>{n0(book.in_affected_counties)} of {n0(book.properties)} properties are in affected counties. {book.assumption}</div>
        </div>
      )}

      {ready && <EarlyClaims key={`${sel.id}-${!!book}`} live={live}
                             base={book?.expected_claims > 0 ? book.expected_claims : (live ? data.total : data.after)} isBook={book?.expected_claims > 0} />}

      {t && (
        <div style={{ ...muted, marginTop: 10, paddingTop: 8, borderTop: '1px solid var(--wa-06)' }}>
          Tested once on {t.after_storm.n} storms from {t.years[0]} to {t.years[1]} the model had never seen. After the storm, {pct(t.after_storm.within_2x)} of
          forecasts were within 2x of the real count ({pct(t.lookup_table.within_2x)} for a rain and wind table). For hurricanes and tropical storms
          alone it was {pct(t.tropical.within_2x)}. With 3 days of claims, the typical miss was {Math.round((t.day3.typical_factor - 1) * 100)}%.
          Before landfall, {pct(t.before_landfall.within_3x)} of {t.before_landfall.n} storms were within 3x, and Ian and Helene
          were still badly under-forecast. For {t.no_forecast_available} of {t.storms_total} storms there was no usable forecast a day ahead.
          {t.season_2026 && ` On the 2026 season, never used in building it, ${pct(t.season_2026.within_2x)} of ${t.season_2026.n} storms were within 2x once the weather was known (${pct(t.season_2026.lookup_within_2x)} for the table).`}
        </div>
      )}
    </div>
  );
}

const SURGE = { nhc: "Storm surge is from the Hurricane Center's own forecast.", physics: 'Storm surge is from our physics model, because the Hurricane Center has not published one yet.' };
const col = (stage) => ({ after: 2, actual: 3, before: 4 }[stage]);

function EarlyClaims({ base, isBook, live }) {
  const [opened, setOpened] = useState('');
  const [day, setDay] = useState(3);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState('');
  const run = () => {
    setErr(''); setRes(null);
    api.updateForecast({ forecast: base, opened: Number(opened), day, before_landfall: live })
      .then(setRes).catch(e => setErr(e?.detail || 'Could not update.'));
  };
  if (!(base > 0)) return null;
  return (
    <div style={{ marginTop: 12 }}>
      <div style={{ fontSize: '0.7rem', color: 'var(--text-primary)', fontWeight: 700 }}>Update with claims opened so far</div>
      <div style={muted}>{isBook ? 'Enter claims opened in your portfolio.' : 'Enter claims opened across the NFIP.'}</div>
      <div style={{ display: 'flex', gap: 6, marginTop: 5 }}>
        <input aria-label="Claims opened" type="number" min="0" value={opened} onChange={e => setOpened(e.target.value)} placeholder="Claims opened" style={{ ...input, marginTop: 0, flex: 1, minWidth: 0 }} />
        <select aria-label="Days since the storm" value={day} onChange={e => setDay(+e.target.value)} style={{ ...input, marginTop: 0, width: 82 }}>
          {[3, 7, 14].map(d => <option key={d} value={d}>day {d}</option>)}
        </select>
        <button disabled={opened === ''} onClick={run} style={{ ...btn(true), marginTop: 0, width: 'auto', padding: '6px 12px', opacity: opened === '' ? 0.5 : 1 }}>Update</button>
      </div>
      {err && <div role="alert" style={{ fontSize: '0.68rem', color: '#FFB347', marginTop: 5 }}>{err}</div>}
      {res && (
        <div style={{ marginTop: 6 }}>
          <Big value={n0(res.final)} label={`final claims expected (range ${n0(res.low)} to ${n0(res.high)})`} />
          <div style={muted}>In past storms about {pct(res.typically_reported_by_now)} of claims were open by day {day}. This uses NFIP reporting speed; yours may differ.</div>
        </div>
      )}
    </div>
  );
}

function Legend() {
  return (
    <div style={{ margin: '10px 0 6px' }}>
      <div style={{ display: 'flex', gap: 2 }}>{RAMP.map(c => <span key={c} style={{ flex: 1, height: 6, background: c }} />)}</div>
      <div style={{ display: 'flex', fontSize: '0.62rem', color: 'var(--text-secondary)' }}>
        {FORECAST_STOPS.map(s => <span key={s} style={{ flex: 1 }}>{s.toLocaleString()}+</span>)}
      </div>
      <div style={muted}>Claims per county on the map</div>
    </div>
  );
}
const Big = ({ value, label }) => (
  <div style={{ display: 'flex', alignItems: 'baseline', gap: 7, flexWrap: 'wrap' }}>
    <span style={{ fontSize: '1.15rem', fontWeight: 800, color: 'var(--text-primary)' }}>{value}</span>
    <span style={{ fontSize: '0.68rem', color: 'var(--text-secondary)' }}>{label}</span>
  </div>
);
const Line = ({ label, value, sub, strong }) => (
  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, padding: '3px 0', fontSize: '0.7rem' }}>
    <span style={{ color: 'var(--text-secondary)' }}>{label}</span>
    <span style={{ textAlign: 'right', color: 'var(--text-primary)', fontWeight: strong ? 800 : 600, fontVariantNumeric: 'tabular-nums' }}>
      {value}{sub && <span style={{ display: 'block', fontSize: '0.64rem', fontWeight: 400, color: 'var(--text-secondary)' }}>{sub}</span>}
    </span>
  </div>
);
const card = { marginTop: 12, padding: '10px 12px', borderRadius: 'var(--r-md)', background: 'var(--wa-02)', border: '1px solid var(--wa-06)' };
const hdr = { fontSize: '0.62rem', fontWeight: 700, letterSpacing: '0.1em', color: 'var(--teal)', textTransform: 'uppercase', marginBottom: 6 };
const muted = { fontSize: '0.64rem', color: 'var(--text-muted)', lineHeight: 1.45 };
const th = { textAlign: 'right', fontWeight: 600, color: 'var(--text-muted)', padding: '3px 0', borderBottom: '1px solid var(--wa-06)' };
const td = { textAlign: 'right', padding: '3px 0', color: 'var(--text-secondary)' };
const input = { width: '100%', marginTop: 8, padding: '6px 8px', borderRadius: 'var(--r-sm)', background: 'var(--wa-03)', border: '1px solid var(--wa-06)', color: 'var(--text-primary)', fontSize: '0.7rem', fontFamily: 'var(--font)', boxSizing: 'border-box' };
const btn = (on) => ({
  width: '100%', marginTop: 8, padding: '6px 8px', borderRadius: 'var(--r-sm)', cursor: 'pointer', fontFamily: 'var(--font)', fontSize: '0.7rem', fontWeight: 700,
  background: on ? 'rgba(168,212,230,0.14)' : 'var(--wa-03)', border: `1px solid ${on ? 'rgba(168,212,230,0.35)' : 'var(--wa-06)'}`, color: on ? 'var(--teal)' : 'var(--text-secondary)',
});
