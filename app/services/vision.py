"""The AI that looks at live freshness photos. It runs on our own server: photos are never sent to another company.

Model: OpenAI CLIP ViT-B/32, image half, 8-bit ONNX build from Hugging Face (Xenova/clip-vit-base-patch32, MIT).
On top sits a small layer we trained (app/vision_head.json): fresh or past its best, and "is this a flower,
fruit or vegetable at all". docs/FRESHNESS.md has the training photos, the measured accuracy and its limits.

The model file (89 MB) is fetched by `flask init-db` / `flask seed-demo` at build time and checked against a
fixed SHA-256. If it is missing, checks still work: the photo is stamped and shown with no AI opinion."""
import hashlib
import json
import logging
import os
import threading
import urllib.request

from flask import current_app
from PIL import Image, ImageOps

log = logging.getLogger(__name__)
REVISION = '6b7c523703ae26e39be4b03774966f8571c7f523'
URL = f'https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/{REVISION}/onnx/vision_model_quantized.onnx'
SHA256 = '583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299'
VERSION = 'clip-b32-q8/head-1'

# Chosen on the measured photos to never call a wilted flower fresh there; the gap between is "can't tell".
FRESH_BELOW, TIRED_ABOVE, PATCH_ABOVE = -1.5, 1.0, 3.0
SURE_SUBJECT = 2.2          # "fresh" also needs the photo to be clearly of flowers, not people or cloth in flower colours
WAIT_SECONDS = 25           # one photo at a time; after this long in the queue, go on without the AI

_lock = threading.Lock()
_loaded = {}


def model_path():
    return os.path.join(current_app.config['MODEL_DIR'], 'clip-vit-b32-vision-q8.onnx')


def _digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def fetch():
    """Download the model once. Returns True when a verified copy is on disk. Never raises: no AI is not an outage."""
    path = model_path()
    if os.path.exists(path):
        return True
    tmp = f'{path}.{os.getpid()}.part'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with urllib.request.urlopen(URL, timeout=60) as src, open(tmp, 'wb') as out:
            for block in iter(lambda: src.read(1 << 20), b''):
                out.write(block)
        if _digest(tmp) != SHA256:
            raise ValueError('the downloaded model is not the expected file')
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001
        log.exception('Could not fetch the freshness model')
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def available():
    return bool(current_app.config['FRESHNESS_AI']) and os.path.exists(model_path())


def _load():
    if 'session' not in _loaded:
        import numpy as np
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.intra_op_num_threads = o.inter_op_num_threads = 1     # small servers: keep memory and CPU low
        o.enable_cpu_mem_arena = o.enable_mem_pattern = False
        with open(os.path.join(current_app.root_path, 'vision_head.json'), encoding='utf-8') as fh:
            head = json.load(fh)
        _loaded.update({k: np.array(head[k], 'float32') for k in ('weights', 'bias', 'subject', 'not_subject')})
        _loaded['session'] = ort.InferenceSession(model_path(), o, providers=['CPUExecutionProvider'])
    return _loaded


def _look(img):
    """(how tired it looks: below 0 is fresh; how much it looks like flowers or produce: above 0 is yes)."""
    import numpy as np
    m = _load()
    x = np.asarray(ImageOps.fit(img, (224, 224), Image.BICUBIC), 'float32') / 255
    x = (x - np.array([.48145466, .4578275, .40821073], 'float32')) / np.array([.26862954, .26130258, .27577711], 'float32')
    e = m['session'].run(None, {'pixel_values': x.transpose(2, 0, 1)[None]})[0][0]
    e = e / np.linalg.norm(e)
    return float(e @ m['weights'] + m['bias']), float(100 * ((m['subject'] @ e).max() - (m['not_subject'] @ e).max()))


def judge(frames):
    """frames: RGB images of the same flowers, moments apart. Returns None when the AI can't run, else
    {'verdict': fresh | unsure | tired | not_flower, 'score': float, 'mixed': bool}."""
    if not available() or not _lock.acquire(timeout=WAIT_SECONDS):
        return None
    try:
        looks = [_look(f) for f in frames]
        if max(s for _, s in looks) <= 0:
            return {'verdict': 'not_flower', 'score': 0.0, 'mixed': False}
        tired = [t for t, _ in looks]
        score = sum(tired) / len(tired)
        # A bunch can hide a bad patch: look at each quarter too. Background quarters don't count.
        sq = ImageOps.fit(frames[0], (448, 448), Image.BICUBIC)
        quarters = [_look(sq.crop((x, y, x + 224, y + 224))) for x in (0, 224) for y in (0, 224)]
        mixed = any(t > PATCH_ABOVE and s > 0 for t, s in quarters)
        if score > TIRED_ABOVE:
            verdict = 'tired'
        elif max(tired) < FRESH_BELOW and min(s for _, s in looks) > SURE_SUBJECT and not mixed:
            verdict = 'fresh'
        else:
            verdict = 'unsure'
        return {'verdict': verdict, 'score': round(score, 2), 'mixed': mixed and verdict != 'tired'}
    except Exception:  # noqa: BLE001 - the stamped photo is still worth showing
        log.exception('Freshness model failed')
        return None
    finally:
        _lock.release()
