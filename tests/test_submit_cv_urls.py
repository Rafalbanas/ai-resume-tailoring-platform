import json
import sys
from urllib.parse import parse_qs

import httpx

from scripts import submit_cv_urls


def test_authenticated_local_model_batch(monkeypatch, tmp_path, capsys):
    urls = tmp_path / 'offers.txt'
    urls.write_text('https://example.com/offer/1')
    monkeypatch.setattr(sys, 'argv', ['submit', str(urls), '--base', 'https://test.invalid/cv'])
    monkeypatch.setattr('builtins.input', lambda _: 'owner')
    monkeypatch.setattr(submit_cv_urls.getpass, 'getpass', lambda: 'fixture-password')
    keys = []

    def handle(request):
        if request.url.path == '/cv/login':
            if request.method == 'GET':
                return httpx.Response(200, headers={'Set-Cookie': 'csrf_token=first; Path=/'})
            assert parse_qs(request.content.decode())['csrf_token'] == ['first']
            return httpx.Response(303, headers={'Set-Cookie': 'csrf_token=second; Path=/'})
        if request.url.path.endswith('/options'):
            return httpx.Response(200, json={})
        assert request.url.path == '/cv/api/v1/batches/upload'
        assert request.headers['X-CSRF-Token'] == 'second'
        assert urls.read_bytes() in request.content
        assert json.dumps('allow_fallback').encode() + b': false' in request.content
        keys.append(request.headers['Idempotency-Key'])
        return httpx.Response(202, json={'status': 'queued', 'view_url': '/cv/tasks/example/view'})

    client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    submit_cv_urls.main()
    submit_cv_urls.main()
    assert len(keys) == 2 and keys[0] == keys[1]
    assert 'https://test.invalid/cv/tasks/example/view' in capsys.readouterr().out
