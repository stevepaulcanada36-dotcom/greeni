// Greeni: ADD / stepper without page reloads, and the "replace cart?" sheet.
// Words the scripts show, in the page's language (base.html writes them into #i18n).
var I18N = (function () { try { return JSON.parse(document.getElementById('i18n').textContent); } catch (e) { return {}; } })();
function T(s, vars) { s = I18N[s] || s; return vars ? s.replace(/\{(\w+)\}/g, function (m, k) { return k in vars ? vars[k] : m; }) : s; }

(function () {
  const sheet = document.getElementById('sheet');
  let pending = null;

  function esc(s) { return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
  function fmt(q) { return (Math.round(q * 100) / 100).toString(); }

  function render(box, qty) {
    const id = box.dataset.id, unit = box.dataset.unit;
    const token = box.querySelector('input[name=csrf_token]').value;
    const action = box.querySelector('form').getAttribute('action');
    const hidden = `<input type="hidden" name="csrf_token" value="${esc(token)}"><input type="hidden" name="listing_id" value="${esc(id)}">`;
    box.innerHTML = qty > 0
      ? `<form method="post" action="${esc(action)}" class="step js-add">${hidden}<button name="op" value="dec" aria-label="${esc(T('One less'))}">−</button><span>${fmt(qty)} ${esc(box.dataset.short || '')}</span><button name="op" value="inc" aria-label="${esc(T('One more'))}">+</button></form>`
      : `<form method="post" action="${esc(action)}" class="js-add">${hidden}<button class="addbtn" name="op" value="inc">${esc(T('ADD'))}</button></form>`;
  }

  function updateBar(data) {
    let bar = document.getElementById('cartbar');
    if (!data.count) { if (bar) bar.remove(); document.body.classList.remove('has-cart'); return; }
    const text = (data.count === 1 ? T('1 item') : T('{n} items', {n: data.count})) + ' | ' + data.total_text;
    if (!bar) {
      bar = document.createElement('a');
      bar.className = 'cartbar'; bar.id = 'cartbar'; bar.href = '/cart';
      bar.innerHTML = '<div><b id="cb-count"></b><span id="cb-seller"></span></div><span class="go">' + esc(T('View cart')) + ' <svg class="i" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></span>';
      document.body.appendChild(bar);
    }
    document.body.classList.add('has-cart');
    bar.querySelector('#cb-count').textContent = text;
    bar.querySelector('#cb-seller').textContent = T('From {shop}', {shop: data.seller});
  }

  function toast(msg) {
    const t = document.createElement('div');
    t.className = 'flash'; t.textContent = msg;
    t.style.cssText = 'position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:60;max-width:90%';
    document.body.appendChild(t); setTimeout(() => t.remove(), 2200);
  }

  async function send(form, op, replace) {
    const fd = new FormData(form); fd.set('op', op); if (replace) fd.set('replace', '1');
    const box = form.closest('.add'); box.classList.add('skel');
    try {
      const r = await fetch(form.action, {method: 'POST', body: fd, headers: {'Accept': 'application/json'}, credentials: 'same-origin'});
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      if (data.conflict) {
        pending = {form, op};
        document.getElementById('sheet-p').textContent = T('Your cart has items from {old}. Start a new cart with {new}? One grower per order keeps it to one pickup.', {old: data.seller, new: data.new_seller});
        sheet.classList.add('open'); document.getElementById('sheet-yes').focus();
        return;
      }
      document.querySelectorAll(`.add[data-id="${data.id}"]`).forEach(b => render(b, data.qty));
      if (data.conflict === undefined && replace) {
        document.querySelectorAll('.add').forEach(b => { if (b.dataset.id !== String(data.id) && b.querySelector('.step')) render(b, 0); });
      }
      updateBar(data);
      if (data.msg) toast(data.msg);
    } catch (e) { form.submit(); }
    finally { box.classList.remove('skel'); }
  }

  document.addEventListener('submit', e => {
    const form = e.target.closest('form.js-add');
    if (!form) return;
    e.preventDefault();
    const op = (e.submitter && e.submitter.value) || 'inc';
    send(form, op, false);
  });
  document.getElementById('sheet-no').addEventListener('click', () => { sheet.classList.remove('open'); pending = null; });
  document.getElementById('sheet-yes').addEventListener('click', () => { sheet.classList.remove('open'); if (pending) send(pending.form, pending.op, true); pending = null; });
  sheet.addEventListener('click', e => { if (e.target === sheet) sheet.classList.remove('open'); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') sheet.classList.remove('open'); });
})();

// Stories: bubbles in the shop open a small pop-up, one slide at a time.
(function () {
  var dlg = document.getElementById('story');
  if (!dlg) return;
  var slides = [].slice.call(dlg.querySelectorAll('.slide')), bars = [].slice.call(dlg.querySelectorAll('.sbar i'));
  var cur = 0, timer = null, MS = 6000;
  function show(i) {
    if (i < 0) i = 0;
    if (i >= slides.length) { close(); return; }
    cur = i;
    slides.forEach(function (s, j) { s.hidden = j !== i; });
    bars.forEach(function (b, j) { b.style.transition = 'none'; b.style.width = j < i ? '100%' : '0'; });
    var b = bars[i];
    if (b) { void b.offsetWidth; b.style.transition = 'width ' + MS + 'ms linear'; b.style.width = '100%'; }
    clearTimeout(timer);
    timer = setTimeout(function () { show(cur + 1); }, MS);
    var bub = document.querySelector('.story[data-i="' + i + '"]');
    if (bub) bub.classList.add('seen');
  }
  function close() { clearTimeout(timer); if (dlg.open) dlg.close(); }
  document.querySelectorAll('.story[data-i]').forEach(function (b) {
    b.addEventListener('click', function (e) { e.preventDefault(); dlg.showModal(); show(+b.dataset.i); });
  });
  // A link to a story (from a notification) lands on the shop as /?story=<id>: open that story if it is still up
  var want = new URLSearchParams(location.search).get('story');
  var hit = want && document.querySelector('.story[data-post="' + want + '"]');
  if (hit) { dlg.showModal(); show(+hit.dataset.i); }
  dlg.querySelector('.sprev').addEventListener('click', function () { show(cur - 1); });
  dlg.querySelector('.snext').addEventListener('click', function () { show(cur + 1); });
  dlg.querySelector('.sclose').addEventListener('click', close);
  dlg.addEventListener('close', function () { clearTimeout(timer); });
  // Pause while the buyer uses the ADD button
  dlg.addEventListener('pointerdown', function (e) { if (e.target.closest('.add')) clearTimeout(timer); });
})();

// Dark mode: Auto (follows the phone) -> Dark -> Light, remembered on this device
(function () {
  var names = {'': T('Auto'), dark: T('On'), light: T('Off')}, order = ['', 'dark', 'light'];
  function label() {
    var t = localStorage.getItem('theme') || '';
    document.querySelectorAll('.js-theme-label').forEach(function (e) { e.textContent = names[t]; });
  }
  label();
  document.addEventListener('click', function (e) {
    var b = e.target.closest('.js-theme');
    if (!b) return;
    var t = localStorage.getItem('theme') || '';
    t = order[(order.indexOf(t) + 1) % order.length];
    if (t) { localStorage.setItem('theme', t); document.documentElement.dataset.theme = t; }
    else { localStorage.removeItem('theme'); delete document.documentElement.dataset.theme; }
    label();
  });
})();

// Saved flowers: heart without reloading
document.addEventListener('submit', function (e) {
  var f = e.target;
  if (!f.classList || !f.classList.contains('js-fav')) return;
  e.preventDefault();
  fetch(f.action, {method: 'POST', body: new FormData(f), headers: {'Accept': 'application/json'}, credentials: 'same-origin'})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var b = f.querySelector('button');
      b.classList.toggle('on', d.saved);
      b.setAttribute('aria-pressed', d.saved ? 'true' : 'false');
    })
    .catch(function () { f.submit(); });
});

// Checkout: show the address box only for "Somewhere else"
(function () {
  var box = document.querySelector('.newaddr');
  if (!box) return;
  document.querySelectorAll('input[name="address_id"]').forEach(function (r) {
    r.addEventListener('change', function () {
      var other = r.value === '' && r.checked;
      if (other) box.removeAttribute('data-hide'); else box.setAttribute('data-hide', '');
      document.getElementById('address_note').required = other;
    });
  });
})();

// Welcome screens: shown once, on the first visit
(function () {
  var intro = document.getElementById('intro');
  if (!intro) return;
  if (localStorage.getItem('introSeen')) return;
  intro.hidden = false;
  var track = intro.querySelector('.slides'), dots = [].slice.call(intro.querySelectorAll('.dots i'));
  var next = intro.querySelector('.js-next');
  function idx() { return Math.round(track.scrollLeft / track.clientWidth); }
  function done() { localStorage.setItem('introSeen', '1'); intro.hidden = true; }
  track.addEventListener('scroll', function () {
    var i = idx();
    dots.forEach(function (d, j) { d.classList.toggle('on', j === i); });
    next.textContent = i === dots.length - 1 ? T('Get started') : T('Next');
  });
  next.addEventListener('click', function () {
    var i = idx();
    if (i >= dots.length - 1) done(); else track.scrollTo({left: (i + 1) * track.clientWidth, behavior: 'smooth'});
  });
  intro.querySelector('.js-skip').addEventListener('click', done);
})();

// Web Push: offered on the notifications page when the server has push keys.
(() => {
  const key = document.querySelector('meta[name=push-key]');
  const btn = document.getElementById('push-on');
  if (!key || !btn || !('serviceWorker' in navigator) || !('PushManager' in window)) return;
  const b64 = (s) => { const p = '='.repeat((4 - s.length % 4) % 4); const r = atob((s + p).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from([...r].map((c) => c.charCodeAt(0))); };
  btn.hidden = false;
  btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      if (await Notification.requestPermission() !== 'granted') { btn.textContent = T('Alerts blocked in browser settings'); return; }
      const reg = await navigator.serviceWorker.register('/sw.js');
      const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64(key.content)});
      const r = await fetch('/push/subscribe', {method: 'POST', credentials: 'same-origin', body: JSON.stringify(sub),
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content}});
      btn.textContent = r.ok ? T('Phone alerts on') : T('Could not turn on alerts');
    } catch (e) { btn.textContent = T('Could not turn on alerts'); btn.disabled = false; }
  });
})();

// Language menu in the header: close it on a tap outside or Escape.
document.addEventListener('click', function (e) {
  document.querySelectorAll('details.langmenu[open]').forEach(function (d) { if (!d.contains(e.target)) d.removeAttribute('open'); });
});
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') document.querySelectorAll('details.langmenu[open]').forEach(function (d) { d.removeAttribute('open'); });
});

// "Share shop link" on the grower's home: the phone's share sheet (WhatsApp and so on), else copy the link.
document.addEventListener('click', function (e) {
  var b = e.target.closest('[data-share]');
  if (!b) return;
  var url = b.getAttribute('data-share'), label = b.innerHTML;
  var done = function () { b.textContent = T('Link copied'); setTimeout(function () { b.innerHTML = label; }, 2000); };
  if (navigator.share) {
    navigator.share({title: b.getAttribute('data-share-title') || '', text: b.getAttribute('data-share-text') || '', url: url}).catch(function () {});
  } else if (navigator.clipboard) {
    navigator.clipboard.writeText(url).then(done, function () { window.prompt(T('Copy your shop link'), url); });
  } else {
    window.prompt(T('Copy your shop link'), url);
  }
});

// "Print or save as PDF" on the rider's weekly statement.
document.addEventListener('click', function (e) {
  if (e.target.closest('[data-print]')) { e.preventDefault(); window.print(); }
});
