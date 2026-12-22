// Shared by the canvas page and the jobs page.
const $ = id => document.getElementById(id);

function make(tag, props, ...kids) {
  const el = Object.assign(document.createElement(tag), props || {});
  kids.forEach(k => el.append(k));
  return el;
}

function banner(text, isError) {
  const el = $('banner');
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

// Wrap an event handler so a failure shows up as a red banner instead of vanishing.
const guard = fn => async (...args) => { try { await fn(...args); } catch (err) { banner(err.message, true); } };
