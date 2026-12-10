// Greeni: ADD / stepper without page reloads, and the "replace cart?" sheet.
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
      ? `<form method="post" action="${esc(action)}" class="step js-add">${hidden}<button name="op" value="dec" aria-label="One less">−</button><span>${fmt(qty)}${unit === 'kg' ? ' kg' : ''}</span><button name="op" value="inc" aria-label="One more">+</button></form>`
      : `<form method="post" action="${esc(action)}" class="js-add">${hidden}<button class="addbtn" name="op" value="inc">ADD</button></form>`;
  }

  function updateBar(data) {
    let bar = document.getElementById('cartbar');
    if (!data.count) { if (bar) bar.remove(); document.body.classList.remove('has-cart'); return; }
    const text = `${data.count} item${data.count === 1 ? '' : 's'} | ${data.total_text}`;
    if (!bar) {
      bar = document.createElement('a');
      bar.className = 'cartbar'; bar.id = 'cartbar'; bar.href = '/cart';
      bar.innerHTML = '<div><b id="cb-count"></b><span id="cb-seller"></span></div><span class="go">View cart <svg class="i" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></span>';
      document.body.appendChild(bar);
    }
    document.body.classList.add('has-cart');
    bar.querySelector('#cb-count').textContent = text;
    bar.querySelector('#cb-seller').textContent = 'From ' + data.seller;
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
        document.getElementById('sheet-p').textContent = `Your cart has items from ${data.seller}. Start a new cart with ${data.new_seller}? One grower per order keeps it to one pickup.`;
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

// Likes without reloading
document.addEventListener('submit', function (e) {
  var f = e.target;
  if (!f.classList || !f.classList.contains('js-like')) return;
  e.preventDefault();
  fetch(f.action, {method: 'POST', body: new FormData(f), headers: {'Accept': 'application/json'}, credentials: 'same-origin'})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var b = f.querySelector('button');
      b.classList.toggle('liked', d.liked);
      b.setAttribute('aria-pressed', d.liked ? 'true' : 'false');
      var post = f.closest('.post'), n = post && post.querySelector('.js-likes');
      if (n) n.textContent = d.count + (d.count === 1 ? ' like' : ' likes');
    })
    .catch(function () { f.submit(); });
});
