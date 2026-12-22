// Shared by the canvas page and the jobs page.
const $ = id => document.getElementById(id);

// A full-page sign-in comes back to the path only. The part after # (which DAG, which run) is
// parked here before leaving and put back before the page reads it.
{
  const parked = sessionStorage.getItem('lgcReturnHash');
  sessionStorage.removeItem('lgcReturnHash');
  if (parked && !location.hash) history.replaceState(null, '', parked);
}

function make(tag, props, ...kids) {
  const el = Object.assign(document.createElement(tag), props || {});
  kids.forEach(k => { if (k !== null && k !== undefined && k !== false) el.append(k); });
  return el;
}

const ICONS = {
  logo: '<path d="M5 6h5v5H5zM14 13h5v5h-5z"/><path d="M10 8.5h3.5a2 2 0 0 1 2 2V13"/>',
  canvas: '<rect x="3" y="4" width="7" height="6" rx="1.5"/><rect x="14" y="14" width="7" height="6" rx="1.5"/><path d="M10 7h4a2.5 2.5 0 0 1 2.5 2.5V14"/>',
  browse: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M16 5.2a3.2 3.2 0 0 1 0 5.6M17.5 14.3c2 .8 3.5 2.9 3.5 5.7"/>',
  jobs: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4M12 13v3l2 1.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  play: '<path d="M7 5l12 7-12 7z"/>',
  chevron: '<path d="M6 9l6 6 6-6"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  code: '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5"/>',
  fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  back: '<path d="M15 6l-6 6 6 6"/>',
  pencil: '<path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z"/><path d="M14.5 6.5l3 3"/>',
  branch: '<circle cx="6" cy="12" r="2.2"/><circle cx="18" cy="6" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8.2 12H11a3 3 0 0 0 3-3V8.5a2.5 2.5 0 0 1 1.8-2.4M11 12a3 3 0 0 1 3 3v.5a2.5 2.5 0 0 0 1.8 2.4"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
};

function icon(name) {
  const span = make('span', { className: 'ico' });
  span.style.display = 'contents';
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return span;
}

function button(label, className, onclick, iconName) {
  return make('button', { className: 'btn ' + (className || ''), type: 'button', onclick }, iconName && icon(iconName), label);
}

function banner(text, isError) {
  const el = $('banner') || document.body.appendChild(make('div', { id: 'banner' }));
  el.textContent = text; el.className = isError ? 'err' : ''; el.style.display = 'block';
  clearTimeout(banner.timer);
  banner.timer = setTimeout(() => el.style.display = 'none', isError ? 9000 : 2500);
}

// Every call to our own backend goes through here. On 401 it climbs the
// recovery ladder: a silent token refresh, then one full-page sign-in.
async function api(method, url, body, isRetry) {
  // When the session cookie is gone, EasyAuth answers with a redirect to the
  // Entra sign-in page, which fetch cannot follow: it surfaces as a network error.
  const response = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined })
    .catch(() => ({ status: 401, ok: false, json: async () => ({ reason: 'no-session' }) }));
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    if (!isRetry && (await fetch('/.auth/refresh').catch(() => ({ ok: false }))).ok) return api(method, url, body, true);
    if (!sessionStorage.getItem('lgcReauthTried')) {
      sessionStorage.setItem('lgcReauthTried', '1');
      sessionStorage.setItem('lgcReturnHash', location.hash);
      // The whole page has to go through sign-in; a background request cannot.
      location.assign('/.auth/login/aad?post_login_redirect_uri=' + encodeURIComponent(location.pathname));
      return new Promise(() => {});
    }
    throw new Error(`Sign-in could not be renewed (${data.reason || ''} ${(data.codes || []).join(',')}). Use /.auth/logout and sign in again.`);
  }
  if (!response.ok) throw new Error(data.errors ? data.errors.join('\n') : (data.detail || data.reason || response.statusText));
  sessionStorage.removeItem('lgcReauthTried');
  return data;
}

// Wrap an event handler so a failure shows up as a red toast instead of vanishing.
const guard = fn => async (...args) => { try { await fn(...args); } catch (err) { banner(err.message, true); } };

// Ask before something that cannot be undone. Resolves true or false.
function confirmDialog(title, text, okLabel) {
  return new Promise(resolve => {
    const dialog = make('dialog', null,
      make('div', { className: 'dhead' }, make('h3', { textContent: title })),
      make('div', { className: 'dbody' }, make('div', { textContent: text })),
      make('div', { className: 'dfoot' },
        button('Cancel', '', () => dialog.close('no')),
        button(okLabel, 'primary', () => dialog.close('yes'))));
    dialog.addEventListener('close', () => { dialog.remove(); resolve(dialog.returnValue === 'yes'); });
    document.body.append(dialog);
    dialog.showModal();
  });
}

// Canvas and Browse live in one page; this moves the highlight between them.
function setNav(active) {
  document.querySelectorAll('#side .navitem').forEach(a => a.classList.toggle('on', a.id === 'nav-' + active));
}

// Build the left sidebar (navigation on top, the signed-in user at the bottom
// left) and return what /api/me says. `active` is 'canvas' or 'jobs'.
async function shell(active) {
  const nav = (key, href, label) => make('a', { className: 'navitem' + (active === key ? ' on' : ''), href, id: 'nav-' + key }, icon(key), make('span', { textContent: label }));
  const who = make('div', { className: 'who' }, make('b', { textContent: '…' }), make('span'));
  const avatar = make('div', { className: 'avatar' });
  $('side').replaceChildren(
    make('div', { className: 'brand' }, make('div', { className: 'logo' }, icon('logo')), make('span', { textContent: 'LangGraph Canvas' })),
    make('nav', null, nav('canvas', '/#/', 'Canvas'), nav('browse', '/#/browse', 'Browse'), nav('jobs', '/jobs', 'Jobs')),
    make('div', { id: 'sideExtra' }),
    make('div', { className: 'foot' }, make('div', { className: 'user' }, avatar, who)));

  const info = await api('GET', '/api/me');
  const me = info.user;
  avatar.textContent = (me.name || me.alias || '?').split(/\s+/).map(w => w[0]).slice(0, 2).join('').toUpperCase();
  who.firstChild.textContent = me.name || me.alias;
  who.lastChild.textContent = me.upn || me.alias;
  return info;
}
