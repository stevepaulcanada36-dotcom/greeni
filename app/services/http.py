"""Small JSON-over-HTTPS helper for the payment and SMS providers (standard library only).
Tests replace `send` to record calls instead of reaching the network."""
import base64
import json
import urllib.error
import urllib.request


class HttpError(Exception):
    def __init__(self, status, body):
        super().__init__(f'HTTP {status}: {body[:300]}')
        self.status, self.body = status, body


def send(method, url, body=None, headers=None, basic=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Content-Type', 'application/json')
    req.add_header('User-Agent', 'greeni-app')
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if basic:
        req.add_header('Authorization', 'Basic ' + base64.b64encode(f'{basic[0]}:{basic[1]}'.encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode() or '{}'
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode(errors='replace'))
    except (urllib.error.URLError, TimeoutError) as e:
        raise HttpError(0, str(e))
    return json.loads(raw)
