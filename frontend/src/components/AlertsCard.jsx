import { useState, useEffect, useCallback } from 'react';
import { api } from '../services/api.js';

/* AlertsCard: storm alerts for this workspace's portfolios, and where to send them. */

const when = (t) => new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

export default function AlertsCard() {
  const [d, setD] = useState(null);
  const [set, setSet] = useState(null);          // null when not signed in
  const [hook, setHook] = useState('');
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.getAlerts().then(setD).catch(() => setD(null)), []);
  useEffect(() => { load(); api.getAlertSettings().then(setSet).catch(() => setSet(null)); }, [load]);
  if (!d) return null;

  const run = (f) => async () => { setBusy(true); setMsg(''); try { setMsg(await f() || ''); } catch (e) { setMsg(e.message); } finally { setBusy(false); } };
  const check = run(async () => {
    const r = await api.checkAlerts(); await load();
    if (!r.ran) return r.reason;
    return r.storms === 0 ? 'No active Atlantic storm right now.' : `Checked ${r.storms} storm${r.storms === 1 ? '' : 's'}. ${r.new_alerts} new alert${r.new_alerts === 1 ? '' : 's'}.`;
  });
  const save = (b, text) => run(async () => { setSet(await api.putAlertSettings(b)); setHook(''); return text; });
  const test = run(async () => {
    const r = Object.entries((await api.testAlert()).result);
    return r.length ? r.map(([k, x]) => `${k === 'webhook' ? 'Chat' : 'Email'}: ${x}.`).join(' ') : 'Nothing to send to yet. Add a chat link first.';
  });

  return (
    <div style={card} data-testid="alerts-card">
      <div style={hdr}>Storm alerts{d.unseen > 0 && <span style={badge}>{d.unseen} new</span>}</div>
      <div style={muted}>
        {d.every_minutes > 0 ? `Checked every ${d.every_minutes} minutes. ` : 'Automatic checks are off on this server. '}
        You get an alert when a storm&apos;s forecast cone reaches your properties, and again each time expected claims double.
      </div>
      {d.alerts.slice(0, 5).map(a => (
        <div key={a.id} style={{ marginTop: 8, paddingLeft: 8, borderLeft: `2px solid ${a.seen ? 'var(--wa-12)' : '#FFB347'}` }}>
          <div style={{ fontSize: '0.7rem', fontWeight: 700, color: 'var(--text-primary)' }}>{a.title}</div>
          <div style={muted}>{when(a.created)}. {a.detail}</div>
        </div>
      ))}
      {d.alerts.length === 0 && <div style={{ ...muted, marginTop: 6 }}>No alerts yet.</div>}
      <div style={{ display: 'flex', gap: 6 }}>
        <button style={btn} disabled={busy} onClick={check}>{busy ? 'Working…' : 'Check now'}</button>
        {d.unseen > 0 && <button style={btn} disabled={busy} onClick={run(async () => { await api.alertsSeen(); await load(); })}>Mark as read</button>}
      </div>
      {set ? (
        <div style={{ marginTop: 10 }}>
          <label style={muted}>
            {set.webhook_host ? `Chat alerts go to ${set.webhook_host}. Replace the link:` : 'Send alerts to Slack, Teams, Discord or Zapier (paste a webhook link):'}
            <input style={input} type="url" value={hook} placeholder="https://hooks.slack.com/services/…" onChange={e => setHook(e.target.value)} />
          </label>
          <div style={{ display: 'flex', gap: 6 }}>
            <button style={btn} disabled={busy || !hook} onClick={save({ webhook: hook }, 'Chat link saved.')}>Save link</button>
            {set.webhook_host && <button style={btn} disabled={busy} onClick={save({ webhook: null }, 'Chat link removed.')}>Remove</button>}
            <button style={btn} disabled={busy} onClick={test}>Send a test</button>
          </div>
          <label style={{ ...muted, display: 'flex', gap: 6, alignItems: 'center', marginTop: 8 }}>
            <input type="checkbox" checked={set.email_alerts} disabled={busy || !set.email_available} onChange={e => save({ email_alerts: e.target.checked }, 'Saved.')()} />
            {set.email_available ? 'Email me storm alerts' : 'Email alerts are not set up on this server yet'}
          </label>
        </div>
      ) : <div style={{ ...muted, marginTop: 8 }}>Sign in with a company account to send alerts to chat or email.</div>}
      {msg && <div role="status" style={{ ...muted, color: 'var(--text-primary)', marginTop: 6 }}>{msg}</div>}
    </div>
  );
}

const card = { marginTop: 12, padding: '12px', borderRadius: 'var(--r-md)', background: 'var(--wa-02)', border: '1px solid var(--wa-06)' };
const hdr = { fontSize: '0.78rem', fontWeight: 700, color: 'var(--text-primary)', marginBottom: 4 };
const badge = { marginLeft: 8, fontSize: '0.62rem', fontWeight: 700, color: '#FFB347' };
const muted = { fontSize: '0.66rem', color: 'var(--text-muted)', lineHeight: 1.5 };
const btn = {
  flex: 1, marginTop: 8, padding: '7px 10px', fontSize: '0.7rem', fontWeight: 700, fontFamily: 'var(--font)', borderRadius: 'var(--r-sm)',
  cursor: 'pointer', background: 'rgba(168,212,230,0.08)', border: '1px solid rgba(168,212,230,0.25)', color: 'var(--teal)',
};
const input = {
  display: 'block', width: '100%', boxSizing: 'border-box', marginTop: 4, padding: '7px 9px', fontSize: '0.7rem', fontFamily: 'var(--font)',
  background: 'var(--input-bg)', color: 'var(--text-primary)', border: '1px solid var(--wa-10)', borderRadius: 'var(--r-sm)',
};
