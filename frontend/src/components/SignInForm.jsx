import { useState } from 'react';
import { api, setSession } from '../services/api.js';

/* SignInForm: sign in, start a company, join with an invite, or use a reset code. */

const MODES = {
  login:   { title: 'Sign in',            fields: ['email', 'password'],                              go: 'Sign in' },
  company: { title: 'New company',        fields: ['company', 'name', 'email', 'password'],           go: 'Create company', path: 'signup' },
  invite:  { title: 'Join with an invite', fields: ['invite', 'name', 'email', 'password'],           go: 'Join company',   path: 'signup' },
  reset:   { title: 'Use a reset code',   fields: ['code', 'password'],                               go: 'Set new password' },
};
const LABEL = { email: 'Work email', password: 'Password', company: 'Company name', name: 'Your name', invite: 'Invite code', code: 'Reset code', access_code: 'Site access code' };

export default function SignInForm({ needsCode = false, onDone }) {
  const [mode, setMode] = useState('login');
  const [v, setV] = useState({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const m = MODES[mode];
  const fields = mode === 'company' && needsCode ? ['access_code', ...m.fields] : m.fields;
  const fresh = mode !== 'login';

  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('');
    try {
      const { token } = await api.account(m.path || mode, Object.fromEntries(fields.map(f => [f, v[f] || ''])));
      setSession(token); onDone?.();
    } catch (x) { setErr(x.message); } finally { setBusy(false); }
  };

  return (
    <form onSubmit={submit} style={{ textAlign: 'left' }} data-testid="sign-in">
      {fields.map(f => (
        <label key={f} style={label}>
          {LABEL[f]}{f === 'password' && fresh ? ' (10 characters or more)' : ''}
          <input required={f !== 'name'} value={v[f] || ''} onChange={e => setV({ ...v, [f]: e.target.value })} disabled={busy}
                 type={f === 'password' || f === 'access_code' ? 'password' : f === 'email' ? 'email' : 'text'} minLength={f === 'password' && fresh ? 10 : undefined}
                 autoComplete={{ email: 'username', password: fresh ? 'new-password' : 'current-password', name: 'name', company: 'organization' }[f] || 'off'} style={input} />
        </label>
      ))}
      {err && <div role="alert" style={{ color: '#FFB347', fontSize: '0.7rem', margin: '4px 0 8px', lineHeight: 1.45 }}>{err}</div>}
      <button type="submit" disabled={busy} style={{ ...button, width: '100%' }}>{busy ? 'Working…' : m.go}</button>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 12px', marginTop: 10 }}>
        {Object.entries(MODES).filter(([k]) => k !== mode).map(([k, x]) => (
          <button key={k} type="button" onClick={() => { setMode(k); setErr(''); }} style={link}>{x.title}</button>
        ))}
      </div>
    </form>
  );
}

const label = { display: 'block', fontSize: '0.66rem', color: 'var(--text-secondary)', marginBottom: 8 };
const input = {
  display: 'block', width: '100%', boxSizing: 'border-box', marginTop: 3, padding: '8px 10px', fontSize: '0.76rem', fontFamily: 'var(--font)',
  background: 'var(--input-bg)', color: 'var(--text-primary)', border: '1px solid var(--wa-10)', borderRadius: 'var(--r-sm)',
};
const button = {
  padding: '8px 12px', fontSize: '0.72rem', fontWeight: 700, fontFamily: 'var(--font)', borderRadius: 'var(--r-sm)', cursor: 'pointer',
  background: 'rgba(168,212,230,0.12)', border: '1px solid rgba(168,212,230,0.3)', color: 'var(--teal)',
};
const link = { background: 'none', border: 'none', padding: 0, color: 'var(--teal)', fontSize: '0.68rem', cursor: 'pointer', fontFamily: 'var(--font)' };
