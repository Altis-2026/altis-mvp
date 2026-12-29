import { useState, useEffect } from 'react';
import { api, setSession } from '../services/api.js';
import SignInForm from './SignInForm.jsx';

/* AccountCard: who is signed in, and the company's people. Signing in or out
   reloads the page so nothing from the other workspace stays on screen. */

const reload = () => window.location.reload();

export default function AccountCard() {
  const [me, setMe] = useState(null);
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState(null);
  const [msg, setMsg] = useState('');
  const load = () => api.getAccount().then(setMe).catch(() => setMe(null));
  useEffect(() => { load(); }, []);
  if (!me) return null;

  const act = (f) => async () => { setMsg(''); setCode(null); try { await f(); } catch (e) { setMsg(e.message); } };
  const signOut = act(async () => { await api.account('logout'); setSession(null); reload(); });

  if (!me.signed_in) return (
    <div style={card} data-testid="account-card">
      <div style={hdr}>Company account</div>
      <div style={muted}>You are in the shared demo workspace. Anyone with the demo link can see portfolios uploaded here. Sign in to keep your company&apos;s data private.</div>
      {open ? <div style={{ marginTop: 10 }}><SignInForm needsCode={me.access_code_required} onDone={reload} /></div>
            : <button style={btn} onClick={() => setOpen(true)}>Sign in or create an account</button>}
    </div>
  );

  const admin = me.user.role === 'admin';
  return (
    <div style={card} data-testid="account-card">
      <div style={hdr}>{me.company}</div>
      <div style={muted}>Signed in as {me.user.email}. Only people in {me.company} can see its portfolios, results and alerts.</div>
      <ul style={{ listStyle: 'none', padding: 0, margin: '8px 0 0' }}>
        {me.members.map(m => (
          <li key={m.id} style={{ display: 'flex', gap: 8, alignItems: 'baseline', fontSize: '0.68rem', padding: '3px 0', color: 'var(--text-secondary)' }}>
            <span style={{ flex: 1, overflowWrap: 'anywhere' }}>{m.name || m.email}{m.role === 'admin' ? ' (admin)' : ''}</span>
            {admin && m.id !== me.user.id && <>
              <button style={link} onClick={act(async () => { const r = await api.memberResetCode(m.id); setCode({ text: r.code, note: `Password reset code for ${m.email}. Works once, for ${r.expires_in_hours} hours.` }); })}>Reset code</button>
              <button style={link} onClick={act(async () => { if (window.confirm(`Remove ${m.email} from ${me.company}?`)) { await api.removeMember(m.id); load(); } })}>Remove</button>
            </>}
          </li>
        ))}
      </ul>
      {code && (
        <div role="status" style={{ ...muted, marginTop: 8 }}>
          <code style={{ display: 'block', color: 'var(--text-primary)', fontSize: '0.74rem', overflowWrap: 'anywhere', userSelect: 'all' }}>{code.text}</code>
          {code.note} It is not shown again.
        </div>
      )}
      {msg && <div role="alert" style={{ ...muted, color: '#FFB347', marginTop: 6 }}>{msg}</div>}
      <div style={{ display: 'flex', gap: 6 }}>
        {admin && <button style={{ ...btn, flex: 1 }} onClick={act(async () => { const r = await api.account('invites', {}); setCode({ text: r.code, note: `Invite code for one colleague. Works once, for ${r.expires_in_days} days.` }); })}>Invite someone</button>}
        <button style={{ ...btn, flex: 1 }} onClick={signOut}>Sign out</button>
      </div>
    </div>
  );
}

const card = { marginTop: 12, padding: '12px', borderRadius: 'var(--r-md)', background: 'var(--wa-02)', border: '1px solid var(--wa-06)' };
const hdr = { fontSize: '0.78rem', fontWeight: 700, color: 'var(--text-primary)', marginBottom: 4 };
const muted = { fontSize: '0.66rem', color: 'var(--text-muted)', lineHeight: 1.5 };
const btn = {
  width: '100%', marginTop: 8, padding: '7px 10px', fontSize: '0.7rem', fontWeight: 700, fontFamily: 'var(--font)', borderRadius: 'var(--r-sm)',
  cursor: 'pointer', background: 'rgba(168,212,230,0.08)', border: '1px solid rgba(168,212,230,0.25)', color: 'var(--teal)',
};
const link = { background: 'none', border: 'none', padding: 0, color: 'var(--teal)', fontSize: '0.66rem', cursor: 'pointer', fontFamily: 'var(--font)' };
