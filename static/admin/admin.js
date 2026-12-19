'use strict';
/* Pressloom admin. No inline handlers or eval: every dynamic string goes through esc(). */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const V = () => $('#view');
let ME = null, CSRF = '', ACT = {}, CUR = 'dashboard', RESET_TOKEN = null, DEMO = null;
const can = p => !!ME && (ME.superuser || ME.permissions.includes(p));
const when = s => s ? new Date(s + (/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? '' : 'Z')).toLocaleString() : '—';
const pill = s => `<span class="pill ${esc(String(s).toLowerCase())}">${esc(s)}</span>`;
let tt;
function toast(m, bad) {
  const t = $('#toast'); t.textContent = m; t.style.background = bad ? '#b3261e' : ''; t.classList.add('s');
  clearTimeout(tt); tt = setTimeout(() => t.classList.remove('s'), bad ? 3500 : 1800);
}

async function api(path, o = {}) {
  const init = { method: o.method || 'GET', headers: {}, credentials: 'same-origin' };
  if (o.body instanceof FormData) init.body = o.body;
  else if (o.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(o.body); }
  if (init.method !== 'GET') init.headers['X-CSRF-Token'] = CSRF;
  const r = await fetch('/api' + path, init);
  let d = null; try { d = await r.json(); } catch (e) { }
  if (r.status === 401 && !o.noAuth) { showLogin(); throw new Error('Please sign in'); }
  if (!r.ok) {
    const det = d && d.detail;
    throw new Error(typeof det === 'string' ? det : Array.isArray(det) ? det.map(x => x.msg).join('; ') : 'Request failed (' + r.status + ')');
  }
  return d;
}
const safe = fn => async (...a) => { try { return await fn(...a); } catch (e) { if (e.message !== 'Please sign in') toast(e.message, true); } };

/* ---------- modal ---------- */
function openModal(html, wide) {
  $('#modal').className = 'modal' + (wide ? ' wide' : '');
  $('#modal').innerHTML = `<button class="ghost" style="position:absolute;top:1rem;right:1.2rem;font-size:1.1rem" data-act="closeModal" aria-label="Close">✕</button>` + html;
  $('#mbg').classList.add('open');
}
function closeModal() { clearInterval(window.__auto); $('#mbg').classList.remove('open'); $('#modal').innerHTML = ''; }

/* ---------- form builder ---------- */
const getp = (o, k) => k.split('.').reduce((a, p) => (a == null ? a : a[p]), o);
function setp(o, k, v) { const ps = k.split('.'); let c = o; ps.slice(0, -1).forEach(p => c = c[p] = c[p] || {}); c[ps.at(-1)] = v; }
function fieldHtml(f, vals) {
  let v = getp(vals || {}, f.k); const id = 'f_' + f.k.replace(/\./g, '_'), full = f.full || f.t === 'textarea' || f.t === 'json' ? ' full' : '';
  if (v === undefined || v === null) v = f.def ?? (f.t === 'bool' ? false : '');
  const help = f.help ? `<div class="help">${esc(f.help)}</div>` : '';
  if (f.t === 'bool') return `<label class="chk${full}"><input type="checkbox" id="${id}" ${v ? 'checked' : ''}> ${esc(f.l)}</label>`;
  let inp;
  if (f.t === 'textarea') inp = `<textarea id="${id}" rows="${f.rows || 5}">${esc(v)}</textarea>`;
  else if (f.t === 'json') inp = `<textarea id="${id}" rows="4" spellcheck="false">${esc(JSON.stringify(v, null, 1))}</textarea>`;
  else if (f.t === 'list') inp = `<input type="text" id="${id}" value="${esc([].concat(v).join(', '))}">`;
  else if (f.t === 'select') inp = `<select id="${id}">${f.opts.map(([a, b]) => `<option value="${esc(a)}" ${String(a) === String(v) ? 'selected' : ''}>${esc(b)}</option>`).join('')}</select>`;
  else inp = `<input type="${f.t === 'password' ? 'password' : f.t === 'number' ? 'number' : f.t === 'datetime' ? 'datetime-local' : 'text'}" id="${id}" value="${esc(f.t === 'datetime' && v ? String(v).slice(0, 16) : v)}" ${f.t === 'password' ? 'autocomplete="new-password"' : ''}>`;
  return `<div class="${full.trim()}"><label for="${id}">${esc(f.l)}</label>${inp}${help}</div>`;
}
function readForm(fields, root = document) {
  const out = {};
  for (const f of fields) {
    const el = $('#f_' + f.k.replace(/\./g, '_'), root); if (!el) continue;
    let v;
    if (f.t === 'bool') v = el.checked;
    else if (f.t === 'number') v = el.value === '' ? null : Number(el.value);
    else if (f.t === 'list') v = el.value.split(',').map(s => s.trim()).filter(Boolean);
    else if (f.t === 'json') { try { v = JSON.parse(el.value || 'null'); } catch (e) { throw new Error(f.l + ' is not valid JSON'); } }
    else if (f.t === 'select' && f.num) v = el.value === '' ? null : Number(el.value);
    else if (f.t === 'datetime') v = el.value ? new Date(el.value).toISOString() : null;
    else v = el.value;
    setp(out, f.k, v);
  }
  return out;
}
function formModal(title, fields, vals, onSave, saveLabel = 'Save') {
  openModal(`<div class="st" style="margin-top:0">${esc(title)}</div><div class="fgrid">${fields.map(f => fieldHtml(f, vals)).join('')}</div>
    <div class="err" id="mErr"></div><div class="btns" style="margin-top:1rem"><button class="btn p" data-act="mSave">${esc(saveLabel)}</button><button class="btn" data-act="closeModal">Cancel</button></div>`);
  ACT.mSave = async () => {
    try { await onSave(readForm(fields, $('#modal'))); closeModal(); } catch (e) { $('#mErr').textContent = e.message; }
  };
}
async function settingsForm(group, fields, title, note) {
  const vals = await api('/settings/' + group);
  const box = document.createElement('div');
  box.innerHTML = `<div class="st">${esc(title)}</div>${note ? `<div class="help" style="margin-bottom:.6rem">${esc(note)}</div>` : ''}<div class="fgrid">${fields.map(f => fieldHtml(f, vals)).join('')}</div>
    <div class="btns" style="margin-top:1rem"><button class="btn p" data-save="${group}">Save ${esc(title.toLowerCase())}</button></div>`;
  box.querySelector('[data-save]').addEventListener('click', safe(async () => {
    await api('/settings/' + group, { method: 'PUT', body: readForm(fields, box) }); toast('Settings saved');
  }));
  return box;
}
const FIELDS = {
  general: [{ k: 'site_name', l: 'Site name', t: 'text' }, { k: 'site_url', l: 'Site URL', t: 'text', help: 'e.g. https://pressloom.pardeeplabs.com (used in sitemap, SEO tags and emails)' },
  { k: 'admin_email', l: 'Admin email', t: 'text' }, { k: 'timezone', l: 'Timezone', t: 'text' }, { k: 'language', l: 'Default language', t: 'text' },
  { k: 'languages', l: 'Enabled languages', t: 'list', help: 'Comma separated codes: en, hi' }, { k: 'maintenance_mode', l: 'Maintenance mode (public site returns 503)', t: 'bool' },
  { k: 'registration_open', l: 'Registration open', t: 'bool' }],
  social: ['twitter', 'facebook', 'instagram', 'linkedin', 'youtube', 'default_share_image'].map(k => ({ k, l: k.replace(/_/g, ' '), t: 'text' }))
    .concat([{ k: 'auto_share', l: 'Auto-share on publish (needs a plugin)', t: 'bool' }, { k: 'share_buttons', l: 'Show share buttons', t: 'bool' }]),
  appearance: [{ k: 'logo', l: 'Logo URL', t: 'text' }, { k: 'favicon', l: 'Favicon URL', t: 'text' }, { k: 'colors.primary', l: 'Primary colour', t: 'text' },
  { k: 'colors.background', l: 'Background colour', t: 'text' }, { k: 'colors.ink', l: 'Text colour', t: 'text' }, { k: 'fonts.heading', l: 'Heading font', t: 'text' },
  { k: 'fonts.body', l: 'Body font', t: 'text' }, { k: 'header_html', l: 'Header text/HTML', t: 'textarea', rows: 3 }, { k: 'footer_html', l: 'Footer text/HTML', t: 'textarea', rows: 3 },
  { k: 'custom_css', l: 'Custom CSS', t: 'textarea', rows: 5 }, { k: 'dark_mode', l: 'Offer dark mode', t: 'bool' }],
  seo: [{ k: 'title_suffix', l: 'Title suffix', t: 'text', help: 'e.g. " | Pressloom"' }, { k: 'og_default_image', l: 'Default Open Graph image', t: 'text' },
  { k: 'twitter_handle', l: 'Twitter handle', t: 'text' }, { k: 'sitemap_auto', l: 'Keep sitemap updated automatically', t: 'bool' }],
  robots: [{ k: 'robots_txt', l: 'robots.txt', t: 'textarea', rows: 8 }],
  comments: [{ k: 'enabled', l: 'Comments enabled', t: 'bool' }, { k: 'require_approval', l: 'Hold comments for approval', t: 'bool' },
  { k: 'email_on_comment', l: 'Email me on new comments', t: 'bool' }, { k: 'max_links', l: 'Max links before marking spam', t: 'number' }, { k: 'blocked_words', l: 'Blocked words', t: 'list' }],
  security: [{ k: 'max_failed', l: 'Failed logins before lock', t: 'number' }, { k: 'lock_minutes', l: 'Lock duration (minutes)', t: 'number' },
  { k: 'session_hours', l: 'Session length (hours)', t: 'number' }, { k: 'require_2fa_admin', l: 'Recommend 2FA for admins', t: 'bool' }],
  backup: [{ k: 'auto_daily', l: 'Automatic daily backup', t: 'bool' }, { k: 'retention', l: 'Keep last N backups', t: 'number' }, { k: 'encrypt', l: 'Encrypt backups', t: 'bool' }],
  privacy: [{ k: 'cookie_banner', l: 'Show cookie banner', t: 'bool' }, { k: 'banner_text', l: 'Banner text', t: 'text' }, { k: 'retention_days', l: 'Keep analytics for (days)', t: 'number' }],
  mail: [{ k: 'smtp_host', l: 'SMTP host', t: 'text' }, { k: 'smtp_port', l: 'SMTP port', t: 'number' }, { k: 'smtp_user', l: 'SMTP user', t: 'text' }, { k: 'smtp_pass', l: 'SMTP password', t: 'password' },
  { k: 'smtp_from', l: 'From address', t: 'text' }, { k: 'smtp_tls', l: 'Use STARTTLS', t: 'bool' }, { k: 'notify_email', l: 'Send notifications to', t: 'text' }],
  welcome: [{ k: 'welcome_subject', l: 'Welcome email subject', t: 'text' }, { k: 'welcome_body', l: 'Welcome email body', t: 'textarea', rows: 4 }],
  performance: [{ k: 'page_cache', l: 'Page cache', t: 'bool' }, { k: 'lazy_images', l: 'Lazy-load images', t: 'bool' }, { k: 'minify', l: 'Minify CSS/JS', t: 'bool' }, { k: 'optimize_images', l: 'Compress images on upload', t: 'bool' }],
};
const grp = k => ({ robots: 'seo', welcome: 'mail', lang: 'general' }[k] || k);
async function settingsPage(title, sub, keys) {
  V().innerHTML = head(title, sub);
  for (const k of keys) V().append(await settingsForm(grp(k), FIELDS[k], { robots: 'robots.txt', welcome: 'Welcome email', lang: 'Languages' }[k] || k[0].toUpperCase() + k.slice(1)));
}

/* ---------- generic building blocks ---------- */
const head = (t, s, btns = '') => `<h1>${esc(t)}</h1><div class="sub">${esc(s)}</div>${btns ? `<div class="btns">${btns}</div>` : ''}`;
const btn = (act, label, cls = '', data = '') => `<button class="btn sm ${cls}" data-act="${act}" ${data}>${esc(label)}</button>`;
function table(cols, rows, empty = 'Nothing here yet.') {
  if (!rows.length) return `<div class="alert">${esc(empty)}</div>`;
  return `<div class="tbl"><table><tr>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</table></div>`;
}
function tabs(names, active) { return `<div class="tabs">${names.map(([k, l]) => `<button data-act="tab" data-k="${k}" class="${k === active ? 'on' : ''}">${esc(l)}</button>`).join('')}</div>`; }
function pager(res, act) {
  const pages = Math.max(1, Math.ceil(res.total / res.per));
  return `<div class="pager">${res.total} item(s) · page ${res.page}/${pages} ${res.page > 1 ? btn(act, '‹ Prev', '', `data-p="${res.page - 1}"`) : ''}${res.page < pages ? btn(act, 'Next ›', '', `data-p="${res.page + 1}"`) : ''}</div>`;
}
const ask = (msg) => window.confirm(msg);

/* generic list+form resource page (categories, tags, content types, redirects, ...) */
async function crudView(c) {
  const draw = safe(async () => {
    const res = await api(c.api + (c.api.includes('?') ? '&' : '?') + 'per=200');
    const items = res.items || res;
    const host = c.host || V();
    host.innerHTML = (c.title ? head(c.title, c.sub, c.noAdd ? '' : btn('add', c.addLabel || 'Add New', 'p')) : (c.noAdd ? '' : `<div class="btns">${btn('add', c.addLabel || 'Add New', 'p')}</div>`)) +
      table(c.cols.map(x => x[1]).concat(['']), items.map(i => c.cols.map(([k, , f]) => f ? f(i) : esc(i[k])).concat([
        (c.edit === false ? '' : btn('edit', 'Edit', '', `data-id="${i.id}"`)) + (c.rowActs ? c.rowActs(i) : '') + (c.del === false ? '' : btn('del', 'Delete', 'danger', `data-id="${i.id}"`))])), c.empty);
    const find = id => items.find(x => String(x.id) === String(id));
    const save = (id) => async (v) => { await api(c.api + (id ? '/' + id : ''), { method: id ? 'PATCH' : 'POST', body: v }); toast('Saved'); draw(); };
    Object.assign(ACT, {
      add: () => formModal(c.addLabel || 'Add New', c.fields, c.defaults || {}, save()),
      edit: d => formModal('Edit', c.fields, find(d.id), save(d.id)),
      del: safe(async d => { if (ask('Delete this item?')) { await api(c.api + '/' + d.id, { method: 'DELETE' }); toast('Deleted'); draw(); } }),
      ...(c.acts ? c.acts(find, draw, items) : {}),
    });
  });
  await draw();
}

/* ---------- auth / shell ---------- */
function showLogin() { ME = null; $('#appShell').hidden = true; $('#loginScreen').hidden = false; $('#mbg').classList.remove('open'); }
function applyTheme(t) { document.documentElement.dataset.theme = t; $('#theme').textContent = t === 'dark' ? '☀ Light' : '☾ Dark'; try { localStorage.setItem('pl_theme', t); } catch (e) { } }
async function enter(me) {
  ME = me; CSRF = me.csrf; $('#loginScreen').hidden = true; $('#appShell').hidden = false;
  $('#meBtn').textContent = me.user.name || me.user.email; $('#meBtn').hidden = ['demo', 'viewer'].includes(me.user.role); $('#demoBar').hidden = !(DEMO && DEMO.demo);
  if (DEMO && DEMO.readonly) $('#demoBar').textContent = 'Read-only demo: you can browse every section, but changes are disabled. Users, settings, security and backups are hidden.'; buildNav();
  const h = location.hash.slice(1); if (SEC[h] && allowed(SEC[h])) CUR = h;
  await go(CUR); refreshBell();
}
async function refreshBell() { try { const n = await api('/notifications?per=1'); const b = $('#bellN'); b.hidden = !n.unread; b.textContent = n.unread; } catch (e) { } }
async function boot() {
  try { applyTheme(localStorage.getItem('pl_theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')); } catch (e) { }
  $('#date').textContent = new Date().toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });
  const m = location.hash.match(/^#reset=(.+)$/); if (m) { RESET_TOKEN = m[1]; history.replaceState(null, '', location.pathname); }
  if (RESET_TOKEN) { $('#loginTitle').textContent = 'Choose a new password'; $('#lEmail').closest('label') ; }
  try { DEMO = await api('/auth/demo-info', { noAuth: true }); if (DEMO.demo) { $('#demoBox').hidden = false; if (DEMO.readonly) $('#demoNote').textContent = 'Read-only demo: browse everything, nothing can be changed.'; $('#demoCreds').textContent = DEMO.email + ' / ' + DEMO.password;
    $('#demoFill').addEventListener('click', () => { $('#lEmail').value = DEMO.email; $('#lPass').value = DEMO.password; }); } } catch (e) { }
  try { await enter(await api('/auth/me', { noAuth: true })); } catch (e) { showLogin(); }
}
document.addEventListener('submit', e => e.preventDefault());
$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault(); $('#lErr').textContent = '';
  try {
    if (RESET_TOKEN) {
      await api('/auth/reset', { method: 'POST', noAuth: true, body: { token: RESET_TOKEN, password: $('#lPass').value } });
      RESET_TOKEN = null; $('#loginTitle').textContent = 'Sign in'; $('#lErr').textContent = 'Password updated. Please sign in.'; $('#lPass').value = ''; return;
    }
    const me = await api('/auth/login', { method: 'POST', noAuth: true, body: { email: $('#lEmail').value, password: $('#lPass').value, otp: $('#lOtp').value || null } });
    $('#lPass').value = ''; $('#lOtp').value = ''; $('#otpRow').hidden = true; await enter(me);
  } catch (err) {
    if (err.message === 'otp_required') { $('#otpRow').hidden = false; $('#lOtp').focus(); $('#lErr').textContent = 'Enter the 6-digit code from your authenticator app.'; }
    else $('#lErr').textContent = err.message;
  }
});
$('#forgot').addEventListener('click', safe(async () => {
  const email = $('#lEmail').value.trim(); if (!email) { $('#lErr').textContent = 'Enter your email first.'; return; }
  await api('/auth/forgot', { method: 'POST', noAuth: true, body: { email } }); $('#lErr').textContent = 'If that account exists, a reset link has been emailed.';
}));
$('#logout').addEventListener('click', safe(async () => { await api('/auth/logout', { method: 'POST' }); showLogin(); }));
$('#theme').addEventListener('click', () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
$('#burger').addEventListener('click', () => $('#side').classList.toggle('open'));
$('#bell').addEventListener('click', () => go('notifs'));
$('#meBtn').addEventListener('click', () => go('account'));
$('#mbg').addEventListener('click', e => { if (e.target.id === 'mbg') closeModal(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });
document.addEventListener('click', e => {
  const b = e.target.closest('[data-act]'); if (!b) return;
  if (b.dataset.act === 'closeModal') return closeModal();
  const fn = ACT[b.dataset.act]; if (fn) { e.preventDefault(); Promise.resolve(fn(b.dataset, b)).catch(err => toast(err.message, true)); }
});

/* ---------- safe markdown preview (escape first) ---------- */
function md(src) {
  const e = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const inl = s => e(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/!\[([^\]]*)\]\(((?:https?:\/\/|\/)[^)\s]*)\)/g, '<img alt="$1" src="$2" style="max-width:100%">')
    .replace(/\[([^\]]+)\]\(((?:https?:\/\/|\/)[^)\s]*)\)/g, '<a href="$2" rel="noopener">$1</a>');
  return String(src || '').split(/\n{2,}/).map(b => { b = b.trim(); if (!b) return ''; if (/^#{1,3} /.test(b)) return '<h3>' + inl(b.replace(/^#{1,3} /, '')) + '</h3>'; if (b.startsWith('> ')) return '<blockquote>' + inl(b.slice(2)) + '</blockquote>'; return '<p>' + inl(b).replace(/\n/g, '<br>') + '</p>'; }).join('');
}

/* ---------- dashboard ---------- */
async function dashboard() {
  let s = null, h = null, recent = null;
  if (can('posts.create')) { s = await api('/analytics/dashboard'); recent = await api('/posts?per=5'); }
  if (can('logs.view')) h = await api('/system/health');
  const card = (n, l, sub) => `<div class="stat"><b>${esc(n)}</b><span>${esc(l)}</span><em>${esc(sub)}</em></div>`;
  const quick = [['newPost', 'Create Post', 'posts.create'], ['newPage', 'Create Page', 'pages.manage'], ['gotoMedia', 'Upload Media', 'media.manage'], ['gotoUsers', 'Add User', 'users.create'], ['gotoCats', 'Add Category', 'taxonomy.manage'], ['gotoSettings', 'Settings', 'settings.manage']].filter(q => can(q[2]));
  V().innerHTML = head('Dashboard Overview', 'Welcome back, ' + (ME.user.name || ME.user.email) + '.') +
    (s ? `<div class="stats">${card(s.total_posts, 'Total Posts', s.published_posts + ' published')}${card(s.total_pages, 'Total Pages', 'Website pages')}${card(s.total_users, 'Total Users', 'Registered accounts')}${card(s.pending_comments, 'Pending Comments', 'Awaiting moderation')}</div>
    <div class="alert">${s.in_review} in review · ${s.scheduled} scheduled · ${s.unread_contacts} unread messages · ${s.views_7d} page views in the last 7 days</div>` : '') +
    `<div class="st">Quick actions</div><div class="btns">${quick.map(q => `<button class="btn" data-act="${q[0]}">${q[1]}</button>`).join('')}</div>
    <div class="two"><div><div class="st">Latest stories</div>${recent ? (recent.items.length ? recent.items.map(p => `<div class="row"><div><h4>${esc(p.title)}</h4><small>By ${esc(p.author)} · ${when(p.updated_at)}</small></div>${pill(p.status)}</div>`).join('') : '<div class="alert">No posts yet. Create your first one.</div>') : '<div class="alert">You do not have access to post statistics.</div>'}</div>
    <div><div class="st">System health</div>${h ? `<div class="row"><small>Database</small><b>${h.database.ok ? 'OK' : 'Down'} · ${h.database.latency_ms} ms</b></div>
      <div class="row"><small>Disk usage</small><b>${h.disk.percent}%</b></div><div class="row"><small>Memory</small><b>${h.memory ? h.memory.percent + '%' : 'n/a'}</b></div>
      <div class="row"><small>Errors (24h)</small><b>${h.errors_24h}</b></div><div class="row"><small>Last backup</small><b>${h.last_backup ? when(h.last_backup) : 'never'}</b></div>
      <div class="row"><small>SSL expires</small><b>${h.ssl_days_left == null ? 'n/a' : h.ssl_days_left + ' days'}</b></div>` : '<div class="alert">Health data needs the logs permission.</div>'}</div></div>`;
  Object.assign(ACT, { newPost: () => editor('post'), newPage: () => editor('page'), gotoMedia: () => go('media'), gotoUsers: () => go('users'), gotoCats: () => go('categories'), gotoSettings: () => go('settings') });
}

/* ---------- posts & pages ---------- */
const CP = { post: { pub: 'posts.publish', del: 'posts.delete', create: 'posts.create', any: 'posts.edit_any' }, page: { pub: 'pages.manage', del: 'pages.manage', create: 'pages.manage', any: 'pages.manage' } };
async function contentList(kind, st) {
  st = st || { status: '', q: '', page: 1 }; const P = CP[kind], word = kind + 's', sel = new Set();
  const draw = safe(async () => {
    const qs = new URLSearchParams({ page: st.page, per: 15 }); if (st.status) qs.set('status', st.status); if (st.q) qs.set('q', st.q);
    const res = await api(`/${word}?${qs}`);
    const stT = [['', 'All'], ['draft', 'Draft'], ['review', 'In review'], ['scheduled', 'Scheduled'], ['published', 'Published'], ['archived', 'Archived'], ['trash', 'Trash']];
    V().innerHTML = head(kind === 'post' ? 'Posts / Articles' : 'Pages', kind === 'post' ? 'Write, schedule and manage every article.' : 'Static pages like About, Contact and Privacy.', can(P.create) ? btn('add', kind === 'post' ? 'Add New' : 'Add Page', 'p') + btn('exp', 'Export JSON') + btn('imp', 'Import JSON') : '') +
      `<div class="tabs">${stT.map(([k, l]) => `<button data-act="stat" data-k="${k}" class="${k === st.status ? 'on' : ''}">${l}</button>`).join('')}</div>
      <input type="search" id="q" placeholder="Search…" value="${esc(st.q)}" style="max-width:320px;margin-bottom:.8rem">
      <div class="btns" style="margin-bottom:.6rem"><select id="bulk" style="max-width:200px"><option value="">Bulk actions…</option>${can(P.pub) ? '<option value="publish">Publish</option><option value="archive">Archive</option><option value="draft">Move to draft</option>' : ''}${can(P.del) ? '<option value="trash">Move to trash</option><option value="restore">Restore</option><option value="delete">Delete permanently</option>' : ''}</select>${btn('bulkGo', 'Apply')}</div>` +
      table(['', 'Title', 'Author', kind === 'post' ? 'Category' : 'Template', 'Status', 'Updated', ''], res.items.map(p => [
        `<input type="checkbox" data-sel="${p.id}" ${sel.has(p.id) ? 'checked' : ''}>`, `<a href="#" data-act="edit" data-id="${p.id}">${esc(p.title)}</a><br><small>/${esc(p.slug)} · ${esc(p.lang)}</small>`,
        esc(p.author), esc(kind === 'post' ? p.category || '—' : p.template), pill(p.status), when(p.updated_at),
        btn('edit', 'Edit', '', `data-id="${p.id}"`) + (can(P.create) ? btn('dup', 'Duplicate', '', `data-id="${p.id}"`) : '') +
        (p.status === 'trash' ? (can(P.del) ? btn('restore', 'Restore', '', `data-id="${p.id}"`) + btn('purge', 'Delete forever', 'danger', `data-id="${p.id}"`) : '') :
          (can(P.pub) && p.status !== 'published' ? btn('publish', 'Publish', '', `data-id="${p.id}"`) : '') + (can(P.pub) && p.status === 'published' ? btn('unpub', 'Unpublish', '', `data-id="${p.id}"`) + btn('archive', 'Archive', '', `data-id="${p.id}"`) : '') +
          (p.status === 'review' && can('workflow.approve') ? btn('approve', 'Approve', '', `data-id="${p.id}"`) + btn('reject', 'Reject', '', `data-id="${p.id}"`) : '') +
          (can(P.del) ? btn('trash', 'Trash', 'danger', `data-id="${p.id}"`) : ''))]), 'No ' + word + ' found.') + pager(res, 'page');
    $$('[data-sel]').forEach(c => c.addEventListener('change', () => c.checked ? sel.add(+c.dataset.sel) : sel.delete(+c.dataset.sel)));
    let t; $('#q').addEventListener('input', e => { clearTimeout(t); t = setTimeout(() => { st.q = e.target.value; st.page = 1; draw(); }, 300); });
  });
  const call = (m, path, body) => safe(async () => { await api(`/${word}/${path}`, { method: m, body }); draw(); })();
  Object.assign(ACT, {
    stat: d => { st.status = d.k; st.page = 1; draw(); }, page: d => { st.page = +d.p; draw(); },
    add: () => editor(kind, null, draw), edit: d => editor(kind, d.id, draw),
    dup: d => call('POST', d.id + '/duplicate'), restore: d => call('POST', d.id + '/restore'), publish: d => call('POST', d.id + '/publish'), archive: d => call('POST', d.id + '/archive'),
    unpub: d => call('PATCH', d.id, { status: 'draft' }), approve: d => call('POST', d.id + '/approve'), trash: d => ask('Move to trash?') && call('DELETE', d.id),
    purge: d => ask('Delete permanently? This cannot be undone.') && call('DELETE', d.id + '?permanent=true'),
    reject: d => { const note = prompt('Reason for rejection (shown to the author):'); if (note !== null) call('POST', d.id + '/reject', { note }); },
    bulkGo: safe(async () => { const a = $('#bulk').value; if (!a || !sel.size) return toast('Choose an action and select items', true);
      if (['delete', 'trash'].includes(a) && !ask(a + ' ' + sel.size + ' item(s)?')) return;
      const r = await api(`/${word}/bulk`, { method: 'POST', body: { action: a, ids: [...sel] } }); sel.clear(); toast(`${r.done} done, ${r.skipped} skipped`); draw(); }),
    exp: safe(async () => { const d = await api('/content/export'); const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: 'application/json' })); a.download = 'pressloom-export.json'; a.click(); }),
    imp: () => { const i = document.createElement('input'); i.type = 'file'; i.accept = '.json'; i.onchange = safe(async () => { const d = JSON.parse(await i.files[0].text()); const r = await api('/content/import', { method: 'POST', body: d }); toast(`${r.imported} imported, ${r.skipped} skipped`); draw(); }); i.click(); },
  });
  await draw();
}

async function editor(kind, id, after) {
  const P = CP[kind], word = kind + 's';
  const [cats, types, pagesList] = await Promise.all([kind === 'post' ? api('/categories?per=200') : { items: [] }, api('/content-types?per=200').catch(() => ({ items: [] })), kind === 'page' ? api('/pages?per=100') : { items: [] }]);
  let c = id ? await api(`/${word}/${id}`) : { title: '', slug: '', content: '', excerpt: '', status: 'draft', visibility: 'public', tags: [], lang: 'en', template: 'default', extra: {}, noindex: false };
  const canPub = can(P.pub);
  const stOpts = (canPub ? ['draft', 'review', 'scheduled', 'published', 'archived'] : ['draft', 'review']).map(x => [x, x]);
  if (!stOpts.some(o => o[0] === c.status)) stOpts.push([c.status, c.status]);
  const f = (k, l, t = 'text', extra = {}) => fieldHtml({ k, l, t, ...extra }, c);
  openModal(`<div class="st" style="margin-top:0">${id ? 'Edit' : 'Add New'} ${kind} ${pill(c.status)}</div>
  <div class="ed"><div>
    <input type="text" class="ttl" id="f_title" placeholder="Enter your ${kind} title…" value="${esc(c.title)}">
    <label>Content editor <small>(Markdown: **bold**, *italic*, ## heading, [link](url))</small></label>
    <div class="tool">${[['bold', 'B'], ['italic', 'I'], ['h2', 'H2'], ['quote', 'Quote'], ['link', 'Link'], ['image', 'Image']].map(([k, l]) => `<button class="btn" data-act="fmt" data-k="${k}">${l}</button>`).join('')}<button class="btn" data-act="preview">Preview</button></div>
    <textarea id="ed_content" style="margin-top:.6rem" placeholder="Write your content here…">${esc(c.content)}</textarea>
    <div class="help" id="autoMsg">${id ? 'Drafts autosave every 30 seconds.' : 'Autosave starts after the first save.'}</div>
    ${f('excerpt', 'Excerpt (shown in lists)', 'textarea', { rows: 2 })}
    ${c.review_note ? `<div class="alert">Reviewer note: ${esc(c.review_note)}</div>` : ''}
  </div><div>
    <div class="st" style="margin-top:0">Publishing</div>
    ${f('status', 'Status', 'select', { opts: stOpts })}${f('visibility', 'Visibility', 'select', { opts: [['public', 'Public'], ['private', 'Private']] })}
    ${f('publish_at', 'Schedule for', 'datetime', {})}
    ${f('slug', 'URL slug', 'text', { help: 'Leave empty to generate from the title' })}${f('lang', 'Language', 'text')}
    ${kind === 'post' ? f('category_id', 'Category', 'select', { num: 1, opts: [['', '— none —']].concat(cats.items.map(x => [x.id, x.name])) }) + f('tags', 'Tags', 'list', { help: 'Comma separated' }) :
      f('template', 'Template', 'text') + f('parent_id', 'Parent page', 'select', { num: 1, opts: [['', '— none —']].concat(pagesList.items.filter(x => x.id !== id).map(x => [x.id, x.title])) })}
    ${types.items.length ? f('ctype', 'Content type', 'select', { opts: [['', 'Standard']].concat(types.items.map(x => [x.slug, x.name])) }) + f('extra', 'Custom fields (JSON)', 'json') : ''}
    <div class="st">SEO settings</div>
    ${f('meta_title', 'Meta title')}${f('meta_desc', 'Meta description', 'textarea', { rows: 2 })}${f('focus_kw', 'Focus keyword')}${f('canonical', 'Canonical URL')}${f('og_image', 'Open Graph image URL')}${f('noindex', 'Hide from search engines (noindex)', 'bool')}
    ${can('seo.manage') ? btn('seoCheck', 'Check SEO') + '<div id="seoOut"></div>' : ''}
  </div></div>
  <div class="err" id="mErr"></div>
  <div class="btns" style="margin-top:1.2rem;justify-content:flex-end">
    ${id ? btn('revs', 'Revisions') + btn('translate', 'Translate') : ''}
    <button class="btn" data-act="save" data-s="draft">Save draft</button>
    ${canPub ? '<button class="btn p" data-act="save" data-s="published">Publish</button>' : '<button class="btn p" data-act="save" data-s="review">Submit for review</button>'}
  </div>`, true);
  if (c.publish_at) $('#f_publish_at').value = new Date(c.publish_at + 'Z').toISOString().slice(0, 16);
  const FS = [{ k: 'title', t: 'text' }, { k: 'excerpt', t: 'text' }, { k: 'status', t: 'select' }, { k: 'visibility', t: 'select' }, { k: 'publish_at', t: 'datetime' }, { k: 'slug', t: 'text' }, { k: 'lang', t: 'text' },
  ...(kind === 'post' ? [{ k: 'category_id', t: 'select', num: 1 }, { k: 'tags', t: 'list' }] : [{ k: 'template', t: 'text' }, { k: 'parent_id', t: 'select', num: 1 }]),
  ...(types.items.length ? [{ k: 'ctype', t: 'select' }, { k: 'extra', t: 'json', l: 'Custom fields' }] : []), { k: 'meta_title', t: 'text' }, { k: 'meta_desc', t: 'text' }, { k: 'focus_kw', t: 'text' }, { k: 'canonical', t: 'text' }, { k: 'og_image', t: 'text' }, { k: 'noindex', t: 'bool' }];
  const collect = () => { const v = readForm(FS, $('#modal')); v.content = $('#ed_content').value; if (!v.ctype) v.ctype = null; if (v.status !== 'scheduled') delete v.publish_at; return v; };
  if (id && c.status === 'draft') window.__auto = setInterval(safe(async () => { const v = collect(); delete v.status; delete v.publish_at; await api(`/${word}/${id}?autosave=true`, { method: 'PATCH', body: v }); $('#autoMsg').textContent = 'Autosaved at ' + new Date().toLocaleTimeString(); }), 30000);
  Object.assign(ACT, {
    fmt: d => { const t = $('#ed_content'), s = t.selectionStart, e = t.selectionEnd, sel = t.value.slice(s, e);
      let url = ''; if (d.k === 'link' || d.k === 'image') { url = prompt(d.k === 'image' ? 'Image URL (upload in Media Library first):' : 'Link URL:', 'https://'); if (!url) return; }
      const M = { bold: ['**', '**', 'bold text'], italic: ['*', '*', 'italic'], h2: ['\n\n## ', '\n\n', 'Heading'], quote: ['\n\n> ', '\n\n', 'Quote'], link: ['[', `](${url})`, 'link text'], image: [`![`, `](${url})`, 'description'] }[d.k];
      t.setRangeText(M[0] + (sel || M[2]) + M[1], s, e, 'end'); t.focus(); },
    preview: () => openModal(`<div class="st" style="margin-top:0">Preview</div><h1 style="margin-top:.5rem">${esc($('#f_title').value)}</h1><div style="font-family:Fraunces,serif;font-size:1.1rem">${md($('#ed_content').value)}</div><div class="btns" style="margin-top:1rem"><button class="btn" data-act="closeModal">Close</button></div>`),
    seoCheck: safe(async () => { const v = collect(); const r = await api('/seo/preview', { method: 'POST', body: { title: v.title, meta_title: v.meta_title, meta_desc: v.meta_desc || v.excerpt, slug: v.slug || c.slug || '', focus_kw: v.focus_kw } });
      $('#seoOut').innerHTML = `<div class="serp" style="margin-top:.6rem"><b>${esc(r.google.title)}</b><u>${esc(r.google.url)}</u><p>${esc(r.google.description)}</p></div><div class="help">Score ${r.score}/100</div>` + r.checks.map(x => `<div class="help">${x.ok ? '✓' : '✗'} ${esc(x.label)}</div>`).join(''); }),
    save: async d => { try {
      const v = collect(); if (d.s === 'review') v.status = 'review'; else if (d.s === 'published' && v.status !== 'scheduled') v.status = 'published';
      if (v.status === 'scheduled' && !v.publish_at) throw new Error('Pick a schedule date and time');
      const saved = await api(id ? `/${word}/${id}` : `/${word}`, { method: id ? 'PATCH' : 'POST', body: v }); toast('Saved'); closeModal(); if (after) after(); else go(CUR);
    } catch (e) { $('#mErr').textContent = e.message; } },
    revs: safe(async () => { const rs = await api(`/${word}/${id}/revisions`);
      openModal(`<div class="st" style="margin-top:0">Revision history</div>${table(['When', 'Note', 'Size', ''], rs.map(r => [when(r.created_at), esc(r.note || ''), r.size + ' chars', btn('cmp', 'Compare with current', '', `data-r="${r.id}"`) + btn('rrest', 'Restore', '', `data-r="${r.id}"`)]), 'No earlier versions yet.')}<div id="diffOut"></div>`);
      ACT.cmp = safe(async d => { const x = await api(`/${word}/${id}/compare?a=${d.r}&b=current`); $('#diffOut').innerHTML = `<div class="st">Changes (old → current)</div><div class="diff">${x.diff.length ? x.diff.map(l => `<span class="${l[0] === '+' ? 'a' : l[0] === '-' ? 'd' : ''}">${esc(l)}</span>`).join('\n') : 'No differences.'}</div>`; });
      ACT.rrest = safe(async d => { if (!ask('Restore this version? The current text is saved as a revision first.')) return; await api(`/${word}/${id}/revisions/${d.r}/restore`, { method: 'POST' }); toast('Restored'); closeModal(); editor(kind, id, after); }); }),
    translate: safe(async () => { const lang = prompt('Language code for the translation (e.g. hi, fr, es):'); if (!lang) return; const n = await api(`/${word}/${id}/translate`, { method: 'POST', body: { lang } }); closeModal(); editor(kind, n.id, after); }),
  });
}

/* ---------- helpers for tabbed pages ---------- */
function tabbed(title, sub, names, fns, start) {
  let cur = start || names[0][0];
  const draw = () => { V().innerHTML = head(title, sub) + tabs(names, cur) + '<div id="tabBody"></div>'; Promise.resolve(fns[cur]($('#tabBody'))).catch(e => toast(e.message, true)); };
  ACT.tab = d => { cur = d.k; draw(); };
  draw();
}
const download = (name, obj) => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 1)], { type: 'application/json' })); a.download = name; a.click(); };

/* ---------- taxonomy ---------- */
function categories() {
  return crudView({ api: '/categories', title: 'Categories', sub: 'Group posts into sections.', addLabel: 'Add Category',
    cols: [['name', 'Name'], ['slug', 'Slug'], ['description', 'Description']],
    fields: [{ k: 'name', l: 'Name', t: 'text' }, { k: 'slug', l: 'Slug (optional)', t: 'text' }, { k: 'description', l: 'Description', t: 'textarea', rows: 2 }],
    rowActs: i => btn('merge', 'Merge', '', `data-id="${i.id}"`),
    acts: (find, draw, items) => ({ merge: d => formModal('Merge into…', [{ k: 'into', l: 'Keep this category (the other one is deleted)', t: 'select', num: 1, opts: items.filter(x => String(x.id) !== d.id).map(x => [x.id, x.name]) }],
      {}, async v => { await api(`/categories/${d.id}/merge`, { method: 'POST', body: v }); toast('Merged'); draw(); }, 'Merge') }) });
}
function tagsPage() {
  return crudView({ api: '/tags', title: 'Tags', sub: 'Label posts with keywords.', addLabel: 'Add Tag', cols: [['name', 'Name'], ['slug', 'Slug']],
    fields: [{ k: 'name', l: 'Name', t: 'text' }, { k: 'slug', l: 'Slug (optional)', t: 'text' }],
    rowActs: i => btn('merge', 'Merge', '', `data-id="${i.id}"`),
    acts: (find, draw, items) => ({ merge: d => formModal('Merge into…', [{ k: 'into', l: 'Keep this tag (the other one is deleted)', t: 'select', num: 1, opts: items.filter(x => String(x.id) !== d.id).map(x => [x.id, x.name]) }],
      {}, async v => { await api(`/tags/${d.id}/merge`, { method: 'POST', body: v }); toast('Merged'); draw(); }, 'Merge') }) });
}
function typesPage() {
  return crudView({ api: '/content-types', title: 'Content Types', sub: 'Define custom field sets (recipes, events, products) and pick them in the editor.', addLabel: 'New Type',
    cols: [['name', 'Name'], ['slug', 'Slug'], ['fields', 'Fields', i => esc((i.fields || []).map(f => f.key).join(', '))]],
    fields: [{ k: 'name', l: 'Name', t: 'text' }, { k: 'slug', l: 'Slug', t: 'text' }, { k: 'fields', l: 'Fields (JSON list of {key,label,type})', t: 'json', def: [{ key: 'example', label: 'Example', type: 'text' }] }] });
}

/* ---------- media ---------- */
async function mediaPage() {
  const st = { page: 1, q: '' };
  const draw = safe(async () => {
    const res = await api(`/media?page=${st.page}&per=40&q=${encodeURIComponent(st.q)}`);
    V().innerHTML = head('Media Library', 'Images, video and documents.', btn('upload', 'Upload', 'p') + btn('unused', 'Find unused')) +
      `<input type="search" id="q" placeholder="Search files…" value="${esc(st.q)}" style="max-width:300px;margin:.8rem 0">
      <div class="mgrid" id="dz">${res.items.map(m => `<div class="mcard">${m.mime.startsWith('image/') ? `<img src="${esc(m.url)}" alt="${esc(m.alt_text)}" loading="lazy">` : `<div class="ph">${esc(m.mime.split('/')[1])}</div>`}
        <b>${esc(m.filename)}</b><br><small>${Math.round(m.size / 1024)} KB${m.width ? ` · ${m.width}×${m.height}` : ''}</small><br>${btn('copy', 'Copy URL', '', `data-u="${esc(m.url)}"`)}${btn('alt', 'Alt text', '', `data-id="${m.id}" data-a="${esc(m.alt_text)}"`)}${btn('repl', 'Replace', '', `data-id="${m.id}"`)}${btn('del', 'Delete', 'danger', `data-id="${m.id}"`)}</div>`).join('') || '<div class="alert">No files yet. Upload or drop files here.</div>'}</div>` + pager(res, 'page');
    let t; $('#q').addEventListener('input', e => { clearTimeout(t); t = setTimeout(() => { st.q = e.target.value; st.page = 1; draw(); }, 300); });
    const dz = $('#dz'); dz.addEventListener('dragover', e => e.preventDefault()); dz.addEventListener('drop', e => { e.preventDefault(); up(e.dataTransfer.files); });
  });
  const up = safe(async files => { const fd = new FormData(); [...files].forEach(f => fd.append('files', f)); await api('/media', { method: 'POST', body: fd }); toast('Uploaded'); draw(); });
  Object.assign(ACT, {
    page: d => { st.page = +d.p; draw(); },
    upload: () => { const i = document.createElement('input'); i.type = 'file'; i.multiple = true; i.onchange = () => up(i.files); i.click(); },
    copy: d => { navigator.clipboard.writeText(location.origin + d.u).then(() => toast('URL copied')).catch(() => prompt('Copy this URL:', location.origin + d.u)); },
    alt: d => formModal('Alt text', [{ k: 'alt_text', l: 'Describe the image for screen readers', t: 'text' }], { alt_text: d.a }, async v => { await api('/media/' + d.id, { method: 'PATCH', body: v }); draw(); }),
    repl: d => { const i = document.createElement('input'); i.type = 'file'; i.onchange = safe(async () => { const fd = new FormData(); fd.append('file', i.files[0]); await api(`/media/${d.id}/replace`, { method: 'PUT', body: fd }); toast('Replaced'); draw(); }); i.click(); },
    del: safe(async d => { if (ask('Delete this file? Pages using it will break.')) { await api('/media/' + d.id, { method: 'DELETE' }); draw(); } }),
    unused: safe(async () => { const u = await api('/media/unused'); openModal(`<div class="st" style="margin-top:0">Unused files (${u.length})</div>${table(['File', 'Size'], u.map(m => [esc(m.filename), Math.round(m.size / 1024) + ' KB']), 'Every file is used somewhere.')}`); }),
  });
  await draw();
}

/* ---------- navigation menus ---------- */
async function menusPage() {
  let menus = await api('/menus'), mi = 0, rows = [];
  const flat = (items, d = 0, out = []) => { items.forEach(i => { out.push({ label: i.label, url: i.url, depth: d }); flat(i.children, d + 1, out); }); return out; };
  const toTree = () => { const root = [], stack = []; rows.forEach(r => { const n = { label: r.label, url: r.url, children: [] }; const d = Math.min(r.depth, stack.length); if (d === 0) root.push(n); else stack[d - 1].children.push(n); stack.length = d; stack[d] = n; }); return root; };
  const sync = () => $$('[data-row]').forEach(el => { const r = rows[+el.dataset.row]; if (r) { r.label = $('[data-f=label]', el).value; r.url = $('[data-f=url]', el).value; } });
  const draw = () => {
    const m = menus[mi];
    V().innerHTML = head('Navigation Menus', 'Build the header and footer menus of the public site.', btn('addMenu', 'Add Menu', 'p') + (m ? btn('addItem', 'Add Item') + btn('saveMenu', 'Save', 'p') + btn('delMenu', 'Delete Menu', 'danger') : '')) +
      (m ? `<label>Menu</label><select id="menuSel">${menus.map((x, i) => `<option value="${i}" ${i === mi ? 'selected' : ''}>${esc(x.name)} (${esc(x.location)})</option>`).join('')}</select>
      <div class="st">Items</div>${rows.map((r, i) => `<div data-row="${i}" style="display:flex;gap:.4rem;align-items:center;margin-bottom:.4rem;padding-left:${r.depth * 28}px"><input data-f="label" type="text" value="${esc(r.label)}" placeholder="Label" style="max-width:220px"><input data-f="url" type="text" value="${esc(r.url)}" placeholder="/page or https://…">
        ${btn('up', '↑', '', `data-i="${i}"`)}${btn('dn', '↓', '', `data-i="${i}"`)}${btn('ind', '→', '', `data-i="${i}"`)}${btn('out', '←', '', `data-i="${i}"`)}${btn('rm', '✕', 'danger', `data-i="${i}"`)}</div>`).join('') || '<div class="alert">No items yet.</div>'}` : '<div class="alert">Create your first menu (for example “Header” with location “header”).</div>');
    const sel = $('#menuSel'); if (sel) sel.addEventListener('change', () => { mi = +sel.value; rows = flat(menus[mi].items); draw(); });
  };
  rows = menus[0] ? flat(menus[0].items) : [];
  const mv = (i, f) => { sync(); f(i); draw(); };
  Object.assign(ACT, {
    addMenu: () => formModal('Add Menu', [{ k: 'name', l: 'Name', t: 'text' }, { k: 'location', l: 'Location key (e.g. header, footer)', t: 'text' }], {}, async v => { await api('/menus', { method: 'POST', body: v }); menus = await api('/menus'); mi = menus.length - 1; rows = []; draw(); }),
    addItem: () => { sync(); rows.push({ label: '', url: '/', depth: 0 }); draw(); },
    up: d => mv(+d.i, i => { if (i > 0) [rows[i - 1], rows[i]] = [rows[i], rows[i - 1]]; }), dn: d => mv(+d.i, i => { if (i < rows.length - 1) [rows[i + 1], rows[i]] = [rows[i], rows[i + 1]]; }),
    ind: d => mv(+d.i, i => { if (i > 0 && rows[i].depth <= rows[i - 1].depth) rows[i].depth++; }), out: d => mv(+d.i, i => { if (rows[i].depth > 0) rows[i].depth--; }), rm: d => mv(+d.i, i => rows.splice(i, 1)),
    saveMenu: safe(async () => { sync(); const r = await api(`/menus/${menus[mi].id}/items`, { method: 'PUT', body: { items: toTree() } }); menus[mi] = r; rows = flat(r.items); toast('Menu saved'); draw(); }),
    delMenu: safe(async () => { if (!ask('Delete this menu?')) return; await api('/menus/' + menus[mi].id, { method: 'DELETE' }); menus = await api('/menus'); mi = 0; rows = menus[0] ? flat(menus[0].items) : []; draw(); }),
  });
  draw();
}

/* ---------- comments ---------- */
async function commentsPage() {
  const st = { status: 'pending', page: 1 };
  const draw = safe(async () => {
    const res = await api(`/comments?status=${st.status}&page=${st.page}&per=20`), c = res.counts || {};
    V().innerHTML = head('Comments', 'Moderate reader discussion.') + `<div class="tabs">${[['pending', 'Pending'], ['approved', 'Approved'], ['spam', 'Spam'], ['trash', 'Trash']].map(([k, l]) => `<button data-act="stat" data-k="${k}" class="${k === st.status ? 'on' : ''}">${l} (${c[k] || 0})</button>`).join('')}</div>` +
      table(['Author', 'Comment', 'On post', 'Date', ''], res.items.map(m => [`<b>${esc(m.author_name)}</b><br><small>${esc(m.email)}</small>`, esc(m.body), esc(m.post_title), when(m.created_at),
        (m.status !== 'approved' ? btn('set', 'Approve', '', `data-id="${m.id}" data-s="approved"`) : btn('set', 'Reject', '', `data-id="${m.id}" data-s="pending"`)) + (m.status !== 'spam' ? btn('set', 'Spam', '', `data-id="${m.id}" data-s="spam"`) : '') +
        (m.status !== 'trash' ? btn('set', 'Trash', '', `data-id="${m.id}" data-s="trash"`) : btn('purge', 'Delete', 'danger', `data-id="${m.id}"`)) + btn('reply', 'Reply', '', `data-id="${m.id}"`)]), 'No comments in this tab.') + pager(res, 'page');
  });
  Object.assign(ACT, { stat: d => { st.status = d.k; st.page = 1; draw(); }, page: d => { st.page = +d.p; draw(); },
    set: safe(async d => { await api('/comments/' + d.id, { method: 'PATCH', body: { status: d.s } }); draw(); }),
    purge: safe(async d => { if (ask('Delete permanently?')) { await api('/comments/bulk', { method: 'POST', body: { action: 'delete', ids: [+d.id] } }); draw(); } }),
    reply: d => formModal('Reply', [{ k: 'body', l: 'Your reply (published immediately)', t: 'textarea', rows: 4 }], {}, async v => { await api(`/comments/${d.id}/reply`, { method: 'POST', body: v }); toast('Reply posted'); draw(); }, 'Post reply') });
  await draw();
}

/* ---------- users & roles ---------- */
const tempShown = (pw, who) => openModal(`<div class="st" style="margin-top:0">Temporary password</div><div class="alert">Share this with ${esc(who)} securely. It is shown only once.</div><input type="text" readonly value="${esc(pw)}"><div class="btns" style="margin-top:1rem"><button class="btn" data-act="closeModal">Done</button></div>`);
function usersPage() {
  tabbed('Users & Roles', 'Accounts and what each role may do.', [['users', 'Users'], ['roles', 'Roles & permissions']], {
    users: async h => {
      const [res, rl] = await Promise.all([api('/users?per=200'), api('/roles')]);
      const roleOpts = rl.roles.map(r => [r.key, r.label]), label = k => (rl.roles.find(r => r.key === k) || {}).label || k;
      const draw = () => go('users');
      h.innerHTML = (can('users.create') ? `<div class="btns">${btn('addUser', 'Add User', 'p')}</div>` : '') + table(['Name', 'Email', 'Role', 'Status', '2FA', 'Last login', ''], res.items.map(u => [esc(u.name), esc(u.email), esc(label(u.role)), pill(u.status), u.totp_enabled ? 'On' : '—', when(u.last_login),
        (can('users.edit') ? btn('editUser', 'Edit', '', `data-id="${u.id}"`) + (u.status === 'active' ? btn('susp', 'Suspend', '', `data-id="${u.id}"`) : btn('act', 'Activate', '', `data-id="${u.id}"`)) + btn('resetPw', 'Reset Password', '', `data-id="${u.id}"`) : '') + (can('users.delete') ? btn('delUser', 'Delete', 'danger', `data-id="${u.id}"`) : '')]));
      const F = (edit) => [{ k: 'name', l: 'Name', t: 'text' }, { k: 'email', l: 'Email', t: 'text' }, { k: 'role', l: 'Role', t: 'select', opts: roleOpts }, { k: 'password', l: edit ? 'New password (optional)' : 'Password (leave empty to generate one)', t: 'password', help: 'At least 10 characters with letters and digits' }];
      const find = id => res.items.find(u => String(u.id) === String(id)), call = (m, p, b) => safe(async () => { const r = await api('/users' + p, { method: m, body: b }); draw(); return r; })();
      Object.assign(ACT, {
        addUser: () => formModal('Add User', F(false), { role: 'author' }, async v => { if (!v.password) delete v.password; const r = await api('/users', { method: 'POST', body: v }); draw(); if (r.temp_password) tempShown(r.temp_password, r.email); }),
        editUser: d => formModal('Edit User', F(true), find(d.id), async v => { if (!v.password) delete v.password; await api('/users/' + d.id, { method: 'PATCH', body: v }); draw(); }),
        susp: d => ask('Suspend this user and end their sessions?') && call('POST', `/${d.id}/suspend`), act: d => call('POST', `/${d.id}/activate`),
        resetPw: safe(async d => { if (!ask('Reset this password and sign the user out?')) return; const r = await api(`/users/${d.id}/reset-password`, { method: 'POST', body: {} }); tempShown(r.temp_password, find(d.id).email); }),
        delUser: d => ask('Delete this user permanently?') && call('DELETE', '/' + d.id),
      });
    },
    roles: async h => {
      const rl = await api('/roles'), edit = can('roles.manage'), dirty = new Set();
      h.innerHTML = (edit ? `<div class="btns">${btn('addRole', 'New custom role')}${btn('saveRoles', 'Save changes', 'p')}</div>` : '') + `<div class="tbl"><table class="matrix"><tr><th>Permission</th>${rl.roles.map(r => `<th>${esc(r.label)}<br><small>${r.users} user(s)</small>${edit && !r.builtin ? `<br>${btn('delRole', 'Delete', 'danger', `data-r="${r.key}"`)}` : ''}</th>`).join('')}</tr>
        ${rl.permissions.map(p => `<tr><td>${esc(p)}</td>${rl.roles.map(r => `<td><input type="checkbox" class="sw" data-r="${r.key}" data-p="${p}" ${r.perms.includes(p) ? 'checked' : ''} ${(!edit || r.key === 'super_admin') ? 'disabled' : ''}></td>`).join('')}</tr>`).join('')}</table></div>
        <div class="help" style="margin-top:.6rem">Super Admin always has every permission. Authors can edit only their own posts; contributors can only create drafts.</div>`;
      $$('input[data-r]', h).forEach(c => c.addEventListener('change', () => dirty.add(c.dataset.r)));
      Object.assign(ACT, {
        saveRoles: safe(async () => { for (const r of dirty) { await api('/roles/' + r, { method: 'PUT', body: { perms: $$(`input[data-r="${r}"]:checked`, h).map(c => c.dataset.p) } }); } toast('Roles updated'); go('users'); }),
        addRole: () => formModal('New role', [{ k: 'label', l: 'Role name', t: 'text' }, { k: 'key', l: 'Key (letters/underscore)', t: 'text' }], {}, async v => { await api('/roles', { method: 'POST', body: { ...v, perms: [] } }); go('users'); }),
        delRole: safe(async d => { if (ask('Delete this role?')) { await api('/roles/' + d.r, { method: 'DELETE' }); go('users'); } }),
      });
    },
  });
}

/* ---------- contact submissions & notifications ---------- */
async function contactPage() {
  const draw = safe(async () => {
    const res = await api('/contacts?per=100');
    V().innerHTML = head('Contact Submissions', 'Messages sent through your contact form.', `<a class="btn sm" href="/api/contacts-export.csv">Export CSV</a>`) +
      table(['From', 'Subject', 'Message', 'Received', ''], res.items.map(c => [`<b>${esc(c.name)}</b>${c.is_read ? '' : ' ' + pill('new')}<br><small>${esc(c.email)}</small>`, esc(c.subject), esc(c.message), when(c.created_at),
        btn('read', c.is_read ? 'Mark unread' : 'Mark read', '', `data-id="${c.id}" data-v="${c.is_read ? 0 : 1}"`) + btn('creply', 'Reply', '', `data-id="${c.id}"`) + btn('cdel', 'Delete', 'danger', `data-id="${c.id}"`)]), 'No messages yet.');
  });
  Object.assign(ACT, { read: safe(async d => { await api('/contacts/' + d.id, { method: 'PATCH', body: { is_read: d.v === '1' } }); draw(); refreshBell(); }),
    creply: d => formModal('Reply by email', [{ k: 'message', l: 'Message', t: 'textarea', rows: 6 }], {}, async v => { await api(`/contacts/${d.id}/reply`, { method: 'POST', body: v }); toast('Reply queued (needs SMTP settings)'); draw(); }, 'Send'),
    cdel: safe(async d => { if (ask('Delete this message?')) { await api('/contacts/' + d.id, { method: 'DELETE' }); draw(); } }) });
  await draw();
}
async function notifsPage() {
  const draw = safe(async () => { const r = await api('/notifications?per=100');
    V().innerHTML = head('Notifications', 'Alerts about new comments, messages and reviews.', btn('readAll', 'Mark all read', 'p')) + table(['', 'Notification', 'When'], r.items.map(n => [n.is_read ? '' : pill('new'), `<b>${esc(n.title)}</b><br><small>${esc(n.body)}</small>`, when(n.created_at)]), 'You are all caught up.'); });
  ACT.readAll = safe(async () => { await api('/notifications/read-all', { method: 'POST' }); draw(); refreshBell(); });
  await draw(); refreshBell();
}

/* ---------- account (own password, 2FA, sessions) ---------- */
async function accountPage() {
  const [me, ss] = await Promise.all([api('/auth/me'), api('/auth/sessions')]); ME = { ...ME, ...me };
  V().innerHTML = head('My Account', ME.user.email) + `<div class="st">Change password</div><div class="fgrid">${fieldHtml({ k: 'cur', l: 'Current password', t: 'password' })}${fieldHtml({ k: 'new', l: 'New password', t: 'password', help: 'At least 10 characters with letters and digits' })}</div>
    <div class="btns" style="margin-top:.8rem">${btn('chpw', 'Update password', 'p')}</div>
    <div class="st">Two-factor authentication</div><div id="tfa">${me.user.totp_enabled ? `<div class="alert">2FA is on.</div><div class="fgrid">${fieldHtml({ k: 'tpw', l: 'Password to turn it off', t: 'password' })}</div>${btn('tfaOff', 'Disable 2FA', 'danger')}` : `<div class="alert">2FA is off. Use an authenticator app (Google Authenticator, Aegis, 1Password…).</div>${btn('tfaSetup', 'Set up 2FA', 'p')}`}</div>
    <div class="st">My active sessions</div>${table(['Device', 'IP', 'Last seen', ''], ss.map(s => [esc(s.ua.slice(0, 60)), esc(s.ip), when(s.last_seen), s.current ? pill('this device') : '']))}`;
  Object.assign(ACT, {
    chpw: safe(async () => { await api('/auth/change-password', { method: 'POST', body: { current: $('#f_cur').value, new: $('#f_new').value } }); toast('Password updated; other sessions signed out'); accountPage(); }),
    tfaOff: safe(async () => { await api('/auth/2fa/disable', { method: 'POST', body: { password: $('#f_tpw').value } }); toast('2FA disabled'); accountPage(); }),
    tfaSetup: safe(async () => { const r = await api('/auth/2fa/setup', { method: 'POST' });
      $('#tfa').innerHTML = `<div class="alert">Add this key to your authenticator app, then enter the 6-digit code.<br><b>${esc(r.secret)}</b><br><small>${esc(r.otpauth)}</small></div><div class="fgrid">${fieldHtml({ k: 'tcode', l: 'Code', t: 'text' })}</div>${btn('tfaOn', 'Enable 2FA', 'p')}`; }),
    tfaOn: safe(async () => { await api('/auth/2fa/enable', { method: 'POST', body: { code: $('#f_tcode').value } }); toast('2FA enabled'); accountPage(); }),
  });
}

/* ---------- SEO ---------- */
function seoPage() {
  tabbed('SEO Manager', 'Control how search engines and social networks see your site.', [['red', 'Redirects'], ['prev', 'SEO preview'], ['broken', 'Broken links'], ['def', 'Defaults']], {
    red: h => crudView({ host: h, api: '/redirects', addLabel: 'Add Redirect', cols: [['from_path', 'From'], ['to_path', 'To'], ['code', 'Type'], ['hits', 'Hits']],
      fields: [{ k: 'from_path', l: 'From path (e.g. /old-page)', t: 'text' }, { k: 'to_path', l: 'To (path or full URL)', t: 'text' }, { k: 'code', l: 'Type', t: 'select', num: 1, opts: [[301, '301 permanent'], [302, '302 temporary']] }], defaults: { code: 301 } }),
    prev: h => {
      h.innerHTML = `<div class="fgrid">${[['title', 'Title'], ['meta_desc', 'Meta description'], ['slug', 'URL slug'], ['focus_kw', 'Focus keyword']].map(([k, l]) => fieldHtml({ k, l, t: 'text' })).join('')}</div><div class="btns" style="margin-top:.8rem">${btn('prevGo', 'Preview', 'p')}</div><div id="pvOut"></div>`;
      ACT.prevGo = safe(async () => { const r = await api('/seo/preview', { method: 'POST', body: Object.fromEntries(['title', 'meta_desc', 'slug', 'focus_kw'].map(k => [k, $('#f_' + k).value])) });
        $('#pvOut').innerHTML = `<div class="serp" style="margin-top:1rem"><b>${esc(r.google.title)}</b><u>${esc(r.google.url)}</u><p>${esc(r.google.description)}</p></div><div class="alert">Score ${r.score}/100</div>` + r.checks.map(x => `<div class="help">${x.ok ? '✓' : '✗'} ${esc(x.label)}</div>`).join(''); });
    },
    broken: h => { h.innerHTML = `<div class="btns">${btn('scanLinks', 'Run link check', 'p')}</div><div id="blOut" class="help" style="margin-top:.8rem">Checks internal links and up to 40 external links in published content.</div>`;
      ACT.scanLinks = safe(async () => { $('#blOut').textContent = 'Checking…'; const r = await api('/seo/broken-links', { method: 'POST' }); $('#blOut').innerHTML = `<div class="alert">${r.broken.length} problem(s) · ${r.external_checked} external link(s) checked</div>` + table(['Page', 'Link', 'Problem'], r.broken.map(b => [esc(b.title), esc(b.url), esc(b.problem)])); }); },
    def: async h => h.append(await settingsForm('seo', FIELDS.seo, 'SEO defaults', 'Open Graph and Twitter Card tags and JSON-LD schema are generated automatically for every public post.')),
  });
}
async function sitemapPage() {
  await settingsPage('Sitemap & Robots.txt', 'Help crawlers find your content.', ['seo', 'robots']);
  V().insertAdjacentHTML('afterbegin', '');
  V().querySelector('.sub').insertAdjacentHTML('afterend', `<div class="alert">Live files: <a href="/sitemap.xml" target="_blank" rel="noopener">/sitemap.xml</a> · <a href="/robots.txt" target="_blank" rel="noopener">/robots.txt</a> · <a href="/rss.xml" target="_blank" rel="noopener">/rss.xml</a>. The sitemap updates itself whenever content is published.</div>`);
}

/* ---------- analytics ---------- */
async function analyticsPage(days = 30) {
  const a = await api('/analytics/summary?days=' + days), max = Math.max(1, ...a.series.map(s => s.views));
  V().innerHTML = head('Analytics', 'Privacy-friendly traffic stats (no cookies, daily-rotating hashed visitor IDs).') +
    `<select id="days" style="max-width:180px">${[7, 30, 90, 365].map(d => `<option value="${d}" ${d === days ? 'selected' : ''}>Last ${d} days</option>`).join('')}</select>
    <div class="stats" style="margin-top:1rem"><div class="stat"><b>${a.page_views}</b><span>Page views</span></div><div class="stat"><b>${a.visitors}</b><span>Visitor-days</span></div><div class="stat"><b>${a.live_visitors}</b><span>Live now (5 min)</span></div></div>
    <div class="st">Views per day</div><div class="bars">${a.series.map(s => `<i style="height:${Math.max(3, Math.round(100 * s.views / max))}%" title="${esc(s.date)}: ${s.views} views"></i>`).join('') || ''}</div>
    <div class="two"><div><div class="st">Popular pages</div>${table(['Page', 'Views'], a.popular_pages.map(p => [esc(p.path), p.views]), 'No traffic yet.')}</div><div><div class="st">Referrers</div>${table(['Source', 'Views'], a.referrers.map(r => [esc(r.referrer), r.views]), 'No referrers yet.')}</div></div>`;
  $('#days').addEventListener('change', e => analyticsPage(+e.target.value).catch(x => toast(x.message, true)));
}

/* ---------- plugins, API & webhooks ---------- */
async function pluginsPage() {
  const draw = safe(async () => { const ps = await api('/plugins');
    V().innerHTML = head('Plugins / Extensions', 'Drop a folder with plugin.json and plugin.py into the server’s plugins/ directory, then activate it here.') +
      table(['Plugin', 'Version', 'Description', 'Status', ''], ps.map(p => [`<b>${esc(p.name)}</b><br><small>${esc(p.slug)}</small>`, esc(p.version), esc(p.description), pill(p.active ? 'active' : 'inactive'), btn('tog', p.active ? 'Deactivate' : 'Activate', '', `data-s="${esc(p.slug)}" data-a="${p.active ? 'deactivate' : 'activate'}"`)]), 'No plugins found.'); });
  ACT.tog = safe(async d => { await api(`/plugins/${d.s}/${d.a}`, { method: 'POST' }); draw(); });
  await draw();
}
function apiPage() {
  tabbed('Integrations & API', 'Read-only REST API (X-API-Key header) and signed webhooks.', [['keys', 'API keys'], ['hooks', 'Webhooks']], {
    keys: async h => { const ks = await api('/api-keys');
      h.innerHTML = `<div class="btns">${btn('newKey', 'Create API Key', 'p')}</div><div class="alert">Use <code>GET /api/v1/posts</code> and <code>/api/v1/posts/{slug}</code> with header <code>X-API-Key: …</code></div>` +
        table(['Name', 'Prefix', 'Last used', 'Status', ''], ks.map(k => [esc(k.name), esc(k.prefix) + '…', when(k.last_used), pill(k.revoked ? 'revoked' : 'active'), k.revoked ? '' : btn('revoke', 'Revoke Key', 'danger', `data-id="${k.id}"`)]));
      Object.assign(ACT, { newKey: () => formModal('Create API key', [{ k: 'name', l: 'Name', t: 'text' }], { name: '' }, async v => { const r = await api('/api-keys', { method: 'POST', body: v }); apiPage(); openModal(`<div class="st" style="margin-top:0">Your new key</div><div class="alert">${esc(r.note)}</div><input type="text" readonly value="${esc(r.key)}"><div class="btns" style="margin-top:1rem"><button class="btn" data-act="closeModal">Done</button></div>`); }),
        revoke: safe(async d => { if (ask('Revoke this key? Apps using it stop working.')) { await api('/api-keys/' + d.id, { method: 'DELETE' }); apiPage(); } }) }); },
    hooks: async h => { const evs = await api('/webhook-events');
      return crudView({ host: h, api: '/webhooks', addLabel: 'Add Webhook', cols: [['url', 'URL'], ['events', 'Events', i => esc((i.events || []).join(', '))], ['active', 'Active', i => pill(i.active ? 'active' : 'off')], ['last_status', 'Last delivery']],
        fields: [{ k: 'url', l: 'Endpoint URL', t: 'text' }, { k: 'events', l: 'Events', t: 'list', help: 'Choose from: ' + evs.join(', ') + ' (or *)' }, { k: 'active', l: 'Active', t: 'bool' }], defaults: { active: true, events: ['post.published'] },
        rowActs: i => btn('whTest', 'Send test', '', `data-id="${i.id}"`) + btn('whSecret', 'Secret', '', `data-id="${i.id}"`),
        acts: (find, draw) => ({ whTest: safe(async d => { const r = await api(`/webhooks/${d.id}/test`, { method: 'POST' }); toast('Delivery: ' + r.last_status); draw(); }),
          whSecret: safe(async d => { const r = await api(`/webhooks/${d.id}/secret`); openModal(`<div class="st" style="margin-top:0">Signing secret</div><div class="alert">Each delivery carries X-Pressloom-Signature: sha256=HMAC(body, secret).</div><input type="text" readonly value="${esc(r.secret)}"><div class="btns" style="margin-top:1rem"><button class="btn" data-act="closeModal">Done</button></div>`); }) }) }); },
  });
}

/* ---------- security centre ---------- */
function securityPage() {
  tabbed('Security Center', 'Protect the admin and your readers.', [['ov', 'Overview'], ['lh', 'Login history'], ['ss', 'Sessions'], ['ip', 'IP rules'], ['au', 'Audit trail'], ['cfg', 'Settings']], {
    ov: h => { h.innerHTML = `<div class="btns">${btn('scan', 'Run Scan', 'p')}${btn('fla', 'Force Logout All', 'danger')}</div><div id="scanOut" class="help" style="margin-top:.8rem">Checks secrets, HTTPS, 2FA coverage and backup age.</div>`;
      Object.assign(ACT, { scan: safe(async () => { const r = await api('/security/scan', { method: 'POST' }); $('#scanOut').innerHTML = (r.findings.length ? r.findings.map(f => `<div class="row"><span>${esc(f.message)}</span>${pill(f.severity)}</div>`).join('') : '<div class="alert">No issues found.</div>'); }),
        fla: safe(async () => { if (!ask('Sign out every other user and device?')) return; const r = await api('/security/force-logout-all', { method: 'POST' }); toast(r.revoked + ' session(s) ended'); }) }); },
    lh: async h => { const r = await api('/security/login-history?per=100'); h.innerHTML = table(['When', 'Email', 'IP', 'Result', 'Reason'], r.items.map(e => [when(e.ts), esc(e.email), esc(e.ip), pill(e.success ? 'ok' : 'failed'), esc(e.reason)])); },
    ss: async h => { const r = await api('/security/sessions'); h.innerHTML = table(['User', 'IP', 'Device', 'Last seen', ''], r.map(s => [esc(s.email), esc(s.ip), esc(s.ua.slice(0, 50)), when(s.last_seen), btn('kill', 'Revoke', 'danger', `data-id="${s.id}"`)]));
      ACT.kill = safe(async d => { await api('/security/sessions/' + d.id, { method: 'DELETE' }); securityPage(); }); },
    ip: h => crudView({ host: h, api: '/security/ip-rules', addLabel: 'Add IP Rule', cols: [['ip', 'IP / CIDR'], ['kind', 'Rule', i => pill(i.kind)], ['note', 'Note']], edit: false,
      fields: [{ k: 'ip', l: 'IP address or CIDR range', t: 'text' }, { k: 'kind', l: 'Rule', t: 'select', opts: [['block', 'Block'], ['allow', 'Allowlist (only these IPs can use the admin)']] }, { k: 'note', l: 'Note', t: 'text' }], defaults: { kind: 'block' } }),
    au: async h => { const r = await api('/security/audit?per=100'); h.innerHTML = table(['When', 'User', 'Action', 'Item', 'Detail', 'IP'], r.items.map(a => [when(a.ts), esc(a.user_email), esc(a.action), esc(a.entity + ' ' + a.entity_id), esc(a.detail), esc(a.ip)])); },
    cfg: async h => h.append(await settingsForm('security', FIELDS.security, 'Login security', 'Login rate limiting, CSRF protection and password hashing are always on.')),
  });
}

/* ---------- backups ---------- */
async function backupsPage() {
  const draw = safe(async () => { const bs = await api('/backups'); const sz = n => (n / 1024 / 1024).toFixed(2) + ' MB';
    V().innerHTML = head('Database & Backups', 'Database + uploaded files, optionally encrypted.', btn('bk', 'Backup Now', 'p')) +
      table(['Created', 'Type', 'Size', 'Encrypted', ''], bs.map(b => [when(b.created_at), esc(b.kind), sz(b.size), b.encrypted ? 'Yes' : 'No',
        `<a class="btn sm" href="/api/backups/${b.id}/download">Download</a>` + btn('bt', 'Test Restore', '', `data-id="${b.id}"`) + (can('backups.restore') ? btn('br', 'Restore', 'danger', `data-id="${b.id}"`) : '') + btn('bd', 'Delete', 'danger', `data-id="${b.id}"`)]), 'No backups yet.');
    V().append(await settingsForm('backup', FIELDS.backup, 'Backup policy', 'Encrypted backups can only be opened with this server’s SECRET_KEY: keep it safe.')); });
  Object.assign(ACT, { bk: safe(async () => { await api('/backups', { method: 'POST' }); toast('Backup created'); draw(); }),
    bt: safe(async d => { const r = await api(`/backups/${d.id}/test`, { method: 'POST' }); toast(`Backup OK: ${r.files} files, DB ${r.database ? (r.database.integrity || 'dump') : 'n/a'}`); }),
    br: safe(async d => { if (prompt('Restoring replaces ALL current data with this backup. Type RESTORE to continue.') !== 'RESTORE') return; const r = await api(`/backups/${d.id}/restore`, { method: 'POST', body: { confirm: 'RESTORE' } }); toast(r.message); setTimeout(() => location.reload(), 1200); }),
    bd: safe(async d => { if (ask('Delete this backup?')) { await api('/backups/' + d.id, { method: 'DELETE' }); draw(); } }) });
  await draw();
}

/* ---------- logs & monitoring ---------- */
function logsPage() {
  const kv = (k, v) => `<div class="row"><small>${esc(k)}</small><b>${v}</b></div>`;
  tabbed('System Logs', 'Server status, errors, cron jobs and email delivery.', [['h', 'Server status'], ['l', 'Application logs'], ['c', 'Cron jobs'], ['e', 'Email delivery']], {
    h: async h => { const s = await api('/system/health'), gb = n => (n / 1073741824).toFixed(1) + ' GB';
      h.innerHTML = `<div class="two"><div>${kv('App uptime', Math.floor(s.app_uptime_seconds / 3600) + ' h ' + Math.floor(s.app_uptime_seconds % 3600 / 60) + ' m')}${kv('CPU cores / load', s.cpu.cores + ' / ' + (s.cpu.load_avg ? s.cpu.load_avg.map(x => x.toFixed(2)).join(' ') : 'n/a'))}${kv('Memory', s.memory ? s.memory.percent + '%' : 'n/a')}${kv('Disk', s.disk.percent + '% of ' + gb(s.disk.total))}${kv('Database', esc(s.database.engine) + ' · ' + s.database.latency_ms + ' ms')}</div>
        <div>${kv('Errors (24h)', s.errors_24h)}${kv('SSL expiry', s.ssl_days_left == null ? 'n/a (set an https Site URL)' : s.ssl_days_left + ' days')}${kv('Last backup', s.last_backup ? when(s.last_backup) : 'never')}${kv('API keys / webhooks', s.api.keys_active + ' / ' + s.api.webhooks_active)}${kv('Emails (7d)', esc(JSON.stringify(s.email_7d)))}</div></div>`; },
    l: async h => { const r = await api('/system/logs?per=100'); h.innerHTML = `<div class="btns">${can('settings.manage') ? btn('clr', 'Clear logs', 'danger') : ''}</div>` + table(['When', 'Level', 'Area', 'Message'], r.items.map(l => [when(l.ts), pill(l.level), esc(l.category), esc(l.message)]), 'No log entries.');
      ACT.clr = safe(async () => { if (ask('Clear all logs?')) { await api('/system/logs', { method: 'DELETE' }); logsPage(); } }); },
    c: async h => { const s = await api('/system/health'); h.innerHTML = table(['Job', 'Last run', 'Status', 'Detail'], Object.entries(s.cron).map(([k, v]) => [esc(k), when(v.last_run), pill(v.status), esc(v.detail)]), 'Jobs have not run yet (they run every 30 seconds after startup).'); },
    e: async h => { const r = await api('/system/emails?per=50'); h.innerHTML = table(['When', 'To', 'Subject', 'Status', 'Error'], r.items.map(m => [when(m.ts), esc(m.to), esc(m.subject), pill(m.status), esc(m.error)]), 'No emails sent yet.'); },
  });
}

/* ---------- calendar, workflow ---------- */
async function calendarPage(ym) {
  const now = new Date(), [y, m] = (ym || `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`).split('-').map(Number);
  const items = await api(`/posts/calendar?month=${y}-${String(m).padStart(2, '0')}`), first = new Date(y, m - 1, 1).getDay(), days = new Date(y, m, 0).getDate();
  const by = {}; items.forEach(i => { const d = new Date(i.date + 'Z').getDate(); (by[d] = by[d] || []).push(i); });
  const prev = m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, '0')}`, next = m === 12 ? `${y + 1}-01` : `${y}-${String(m + 1).padStart(2, '0')}`;
  V().innerHTML = head('Content Calendar', 'Everything scheduled or published this month.', btn('cprev', '‹', '', `data-m="${prev}"`) + `<b style="align-self:center">${new Date(y, m - 1).toLocaleString('en', { month: 'long', year: 'numeric' })}</b>` + btn('cnext', '›', '', `data-m="${next}"`) + btn('cnew', 'Schedule Post', 'p')) +
    `<div class="cal">${'Sun Mon Tue Wed Thu Fri Sat'.split(' ').map(d => `<b>${d}</b>`).join('')}${'<div></div>'.repeat(first)}${Array.from({ length: days }, (_, i) => `<div><b>${i + 1}</b>${(by[i + 1] || []).map(p => `<span title="${esc(p.status)}">${esc(p.title)}</span>`).join('')}</div>`).join('')}</div>`;
  Object.assign(ACT, { cprev: d => calendarPage(d.m).catch(e => toast(e.message, true)), cnext: d => calendarPage(d.m).catch(e => toast(e.message, true)), cnew: () => editor('post', null, () => calendarPage(ym)) });
}
async function workflowPage() {
  const draw = safe(async () => { const r = await api('/posts?status=review&per=100');
    V().innerHTML = head('Workflow & Approvals', 'Contributors submit drafts; editors approve or send them back with a note.') + table(['Title', 'Author', 'Submitted', ''], r.items.map(p => [esc(p.title), esc(p.author), when(p.updated_at), btn('wedit', 'Open', '', `data-id="${p.id}"`) + btn('wok', 'Approve & publish', '', `data-id="${p.id}"`) + btn('wno', 'Reject', 'danger', `data-id="${p.id}"`)]), 'Nothing is waiting for review.'); });
  Object.assign(ACT, { wedit: d => editor('post', d.id, draw), wok: safe(async d => { await api(`/posts/${d.id}/approve`, { method: 'POST' }); toast('Published'); draw(); }),
    wno: safe(async d => { const note = prompt('Tell the author what to change:'); if (note === null) return; await api(`/posts/${d.id}/reject`, { method: 'POST', body: { note } }); draw(); }) });
  await draw();
}

/* ---------- newsletter, privacy, performance ---------- */
function mailPage() {
  tabbed('Email & Newsletter', 'Subscribers, campaigns and SMTP.', [['s', 'Subscribers'], ['c', 'Send campaign'], ['m', 'SMTP & welcome email']], {
    s: async h => { const r = await api('/subscribers?per=200'); h.innerHTML = table(['Email', 'Status', 'Joined', ''], r.items.map(s => [esc(s.email), pill(s.active ? 'active' : 'unsubscribed'), when(s.created_at), btn('sdel', 'Delete', 'danger', `data-id="${s.id}"`)]), 'No subscribers yet.');
      ACT.sdel = safe(async d => { await api('/subscribers/' + d.id, { method: 'DELETE' }); mailPage(); }); },
    c: h => { h.innerHTML = `<div class="fgrid">${fieldHtml({ k: 'subj', l: 'Subject', t: 'text' })}${fieldHtml({ k: 'body', l: 'Message (plain text)', t: 'textarea', rows: 8 })}</div><div class="btns" style="margin-top:.8rem">${btn('send', 'Send to all subscribers', 'p')}</div>`;
      ACT.send = safe(async () => { if (!ask('Send this to every active subscriber?')) return; const r = await api('/newsletter/send', { method: 'POST', body: { subject: $('#f_subj').value, body: $('#f_body').value } }); toast(r.queued + ' email(s) queued'); }); },
    m: async h => { h.append(await settingsForm('mail', FIELDS.mail, 'SMTP')); h.append(await settingsForm('mail', FIELDS.welcome, 'Welcome email')); },
  });
}
async function privacyPage() {
  await settingsPage('Privacy & GDPR', 'Cookie banner, data retention and data-subject requests.', ['privacy']);
  const stats = await api('/privacy/consent');
  V().insertAdjacentHTML('beforeend', `<div class="st">Consent log</div><div class="alert">Accepted: ${stats.accept || 0} · Rejected: ${stats.reject || 0}</div><div class="st">Data requests</div>
    <div class="fgrid">${fieldHtml({ k: 'pemail', l: 'Person’s email address', t: 'text' })}</div><div class="btns" style="margin-top:.8rem">${btn('pexp', 'Export their data')}${btn('perase', 'Erase their data', 'danger')}</div>`);
  Object.assign(ACT, { pexp: safe(async () => { download('data-export.json', await api('/privacy/export', { method: 'POST', body: { email: $('#f_pemail').value } })); }),
    perase: safe(async () => { if (!ask('Erase this person’s comments, messages and subscription? This cannot be undone.')) return; const r = await api('/privacy/erase', { method: 'POST', body: { email: $('#f_pemail').value } }); toast(JSON.stringify(r)); }) });
}
async function speedPage() {
  await settingsPage('Performance & Cache', 'Make pages load fast.', ['performance']);
  V().querySelector('.sub').insertAdjacentHTML('afterend', `<div class="btns">${btn('cc', 'Clear Cache', 'p')}</div>`);
  ACT.cc = safe(async () => { await api('/system/cache/clear', { method: 'POST' }); toast('Cache cleared'); });
}

/* ---------- registry & navigation ---------- */
const GROUPS = ['Main', 'Engagement', 'Growth & SEO', 'System', 'Also added'];
FIELDS.lang = [FIELDS.general[4], FIELDS.general[5]];
const SEC = {
  dashboard: { g: 0, n: 'Dashboard', r: dashboard },
  posts: { g: 0, n: 'Posts / Articles', p: 'posts.create', r: () => contentList('post') },
  pages: { g: 0, n: 'Pages', p: 'pages.manage', r: () => contentList('page') },
  categories: { g: 0, n: 'Categories', p: 'taxonomy.manage', r: categories }, tags: { g: 0, n: 'Tags', p: 'taxonomy.manage', r: tagsPage },
  media: { g: 0, n: 'Media Library', p: 'media.manage', r: mediaPage }, menus: { g: 0, n: 'Navigation Menus', p: 'menus.manage', r: menusPage },
  comments: { g: 1, n: 'Comments', p: 'comments.moderate', r: commentsPage }, users: { g: 1, n: 'Users & Roles', p: 'users.view', r: usersPage },
  contact: { g: 1, n: 'Contact Submissions', p: 'contact.view', r: contactPage }, notifs: { g: 1, n: 'Notifications', noRO: true, r: notifsPage },
  seo: { g: 2, n: 'SEO Manager', p: 'seo.manage', r: seoPage }, analytics: { g: 2, n: 'Analytics', p: 'analytics.view', r: () => analyticsPage(30) },
  sitemap: { g: 2, n: 'Sitemap & Robots.txt', p: 'seo.manage', r: sitemapPage }, social: { g: 2, n: 'Social Media Settings', p: 'settings.manage', r: () => settingsPage('Social Media Settings', 'Profiles and sharing defaults.', ['social']) },
  appearance: { g: 3, n: 'Appearance & Themes', p: 'appearance.manage', r: () => settingsPage('Appearance & Themes', 'Look and feel of the public site (served at /api/public/settings).', ['appearance']) },
  plugins: { g: 3, n: 'Plugins / Extensions', p: 'plugins.manage', r: pluginsPage }, api: { g: 3, n: 'Integrations & API', p: 'api.manage', r: apiPage },
  security: { g: 3, n: 'Security Center', p: 'security.manage', r: securityPage }, backups: { g: 3, n: 'Database & Backups', p: 'backups.manage', r: backupsPage },
  logs: { g: 3, n: 'System Logs', p: 'logs.view', r: logsPage }, settings: { g: 3, n: 'General Settings', p: 'settings.manage', r: () => settingsPage('General Settings', 'Site name, URL, email, timezone, language, comments.', ['general', 'comments']) },
  calendar: { g: 4, n: 'Content Calendar', p: 'posts.edit_any', r: () => calendarPage() }, types: { g: 4, n: 'Content Types', p: 'content_types.manage', r: typesPage },
  workflow: { g: 4, n: 'Workflow & Approvals', p: 'workflow.approve', r: workflowPage }, lang: { g: 4, n: 'Multi-language', p: 'settings.manage', r: () => settingsPage('Multi-language', 'Enable languages here; create translations from the post editor (Translate button).', ['lang']) },
  mail: { g: 4, n: 'Email & Newsletter', p: 'newsletter.manage', r: mailPage }, privacy: { g: 4, n: 'Privacy & GDPR', p: 'privacy.manage', r: privacyPage },
  speed: { g: 4, n: 'Performance & Cache', p: 'cache.manage', r: speedPage }, account: { g: -1, n: 'My Account', r: accountPage },
};
const allowed = s => (!s.p || can(s.p)) && !(s.noRO && ME && ME.user.role === 'viewer');
function buildNav() {
  $('#nav').innerHTML = GROUPS.map((g, gi) => { const items = Object.entries(SEC).filter(([, s]) => s.g === gi && allowed(s)); return items.length ? `<div class="grp">${esc(g)}</div>` + items.map(([k, s]) => `<a data-id="${k}" tabindex="0" class="${k === CUR ? 'on' : ''}">${esc(s.n)}</a>`).join('') : ''; }).join('');
  $$('#nav a').forEach(a => { a.addEventListener('click', () => go(a.dataset.id)); a.addEventListener('keydown', e => { if (e.key === 'Enter') go(a.dataset.id); }); });
}
async function go(id) {
  if (!SEC[id] || !allowed(SEC[id])) id = 'dashboard';
  CUR = id; ACT = {}; closeModal(); history.replaceState(null, '', '#' + id);
  $$('#nav a').forEach(a => a.classList.toggle('on', a.dataset.id === id)); $('#side').classList.remove('open');
  V().innerHTML = '<div class="alert">Loading…</div>';
  try { await SEC[id].r(); } catch (e) { if (e.message !== 'Please sign in') V().innerHTML = `<div class="alert">${esc(e.message)}</div>`; }
  window.scrollTo(0, 0);
}
boot();
