"""Interactively submit a URL list to the owner's locally configured Ollama batch."""
import argparse
import getpass
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--base', required=True, help='HTTPS address of your trusted CVTailor instance')
    args = parser.parse_args()
    url = urlsplit(args.base)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
        parser.error('Use the trusted HTTPS application URL without credentials.')
    content = args.file.read_bytes()
    if not 0 < len(content) <= 65536:
        parser.error('Expected a non-empty UTF-8 URL list, at most 64 KiB.')
    options = json.dumps(dict(llm_provider='ollama', template_name='ats_classic', export=True, allow_fallback=False))
    key = hashlib.sha256(options.encode() + b'\0' + content).hexdigest()
    with httpx.Client(base_url=args.base.rstrip('/') + '/', timeout=30, follow_redirects=False) as client:
        client.get('login').raise_for_status()
        login = client.post('login', data=dict(username=input('Login CVTailor: '), password=getpass.getpass(),
                                               csrf_token=client.cookies['csrf_token']))
        if login.status_code != 303:
            raise SystemExit('Logowanie nie powiodło się.')
        client.get('api/v1/batches/options').raise_for_status()
        response = client.post('api/v1/batches/upload',
                               headers={'X-CSRF-Token': client.cookies['csrf_token'], 'Idempotency-Key': key},
                               files={'file': ('oferty.txt', content, 'text/plain')}, data={'options': options})
        response.raise_for_status()
        task = response.json()
        print(f"Status: {task['status']}. Otwórz po zalogowaniu: {url.scheme}://{url.netloc}{task['view_url']}")


if __name__ == '__main__':
    main()
