"""Verify the owner-only package uses the active runtime, not a generated slug."""
from zipfile import ZipFile

from fastapi.testclient import TestClient

from tests.test_shared_login import runtimes, shared_app, sign_in  # noqa: F401


def test_ready_package_access(shared_app):  # noqa: F811
    with TestClient(shared_app) as client:
        owner, demo = runtimes(shared_app)
        endpoint = '/api/cv-package'
        path = owner.state.settings.data_dir / 'cv-package.zip'
        with ZipFile(path, 'w') as archive:
            archive.writestr('example.txt', 'fictional application')
        # Even if the demo directory contains a package, demo cannot download it.
        (demo.state.settings.data_dir / path.name).write_bytes(path.read_bytes())
        assert client.get(endpoint).status_code == 401
        assert sign_in(client, 'demo').status_code == 303
        assert client.get(endpoint).status_code == 404
        assert endpoint not in client.get('/history').text
        assert sign_in(client, 'owner').status_code == 303
        assert endpoint in client.get('/history').text
        response = client.get(endpoint)
        assert response.status_code == 200 and response.content == path.read_bytes()
        assert response.headers['Content-Type'] == 'application/zip'
        # The global middleware enforces no-store for all private responses.
        assert 'no-store' in {s.strip() for s in response.headers['Cache-Control'].split(',')}
        path.unlink()
        assert client.get(endpoint).status_code == 404
        assert endpoint not in client.get('/history').text
