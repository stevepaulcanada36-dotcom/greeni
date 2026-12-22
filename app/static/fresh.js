// Live freshness check: opens the camera inside the page (never the gallery), takes two frames, sends them.
(function () {
  const form = document.getElementById('fc');
  if (!form) return;
  const el = id => document.getElementById(id);
  const ask = el('fc-ask'), cam = el('fc-cam'), busy = el('fc-busy'), err = el('fc-err'), video = el('fc-video');
  const csrf = form.querySelector('input[name=csrf_token]').value;
  let stream = null, token = null, working = false;

  function show(part) { [ask, cam, busy].forEach(x => { x.hidden = x !== part; }); }
  function stop() { if (stream) stream.getTracks().forEach(t => t.stop()); stream = null; video.srcObject = null; }
  function fail(text) { stop(); show(ask); err.textContent = text; err.hidden = false; err.scrollIntoView({block: 'center'}); working = false; }

  async function post(url, body) {
    let r, data = null;
    body.append('csrf_token', csrf);
    try { r = await fetch(url, {method: 'POST', body: body, headers: {'X-Requested-With': 'fetch'}}); } catch (e) { throw new Error(form.dataset.offline); }
    try { data = await r.json(); } catch (e) { /* an error page, not our answer */ }
    if (!r.ok || !data) throw new Error((data && data.error) || form.dataset.offline);
    return data;
  }

  el('fc-open').disabled = false;       // off until now, so an early tap can't send the form the ordinary way
  form.addEventListener('submit', async e => {
    e.preventDefault();
    if (working) return;
    working = true; err.hidden = true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio: false, video: {facingMode: {ideal: 'environment'}, width: {ideal: 1280}, height: {ideal: 960}}});
    } catch (x) { return fail(form.dataset.noCamera); }     // also when mediaDevices is missing (old app, no https)
    try { token = (await post(form.dataset.start, new FormData())).token; } catch (x) { return fail(x.message); }
    show(cam);
    video.srcObject = stream;
    try { await video.play(); } catch (x) { return fail(form.dataset.noCamera); }
    working = false;
  });

  function frame() {
    const k = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
    const c = document.createElement('canvas');
    c.width = Math.round(video.videoWidth * k); c.height = Math.round(video.videoHeight * k);
    c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
    return new Promise((ok, no) => c.toBlob(b => b ? ok(b) : no(new Error(form.dataset.noCamera)), 'image/jpeg', 0.88));
  }

  el('fc-shot').addEventListener('click', async () => {
    if (working || !video.videoWidth) return;
    working = true;
    try {
      const a = await frame();
      await new Promise(r => setTimeout(r, 700));
      const b = await frame();
      stop(); show(busy);
      const body = new FormData(form);
      body.delete('csrf_token');
      body.append('token', token); body.append('frame', a, 'a.jpg'); body.append('frame', b, 'b.jpg');
      location.href = (await post(form.dataset.send, body)).next;
    } catch (x) { fail(x.message); }
  });
  // Leaving the page or the app: turn the camera off.
  document.addEventListener('visibilitychange', () => { if (document.hidden && stream) { stop(); show(ask); working = false; } });
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', e => { if (e.persisted) { show(ask); working = false; } });
})();
