"""Shared cache and authenticated HTTPS helpers for the full service scripts."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests

from _read_api import ApiError


def cache_path(service, *scope):
    root = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    namespace = hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:24]
    return root / 'cli-tools' / service / namespace


def save_cache(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as fh:
        try:
            json.dump(data, fh, ensure_ascii=False)
            fh.flush()
            os.replace(fh.name, path)
        finally:
            Path(fh.name).unlink(missing_ok=True)


def origin(url):
    value = urlsplit(url)
    return value.scheme, value.hostname, value.port or (443 if value.scheme == 'https' else 80)


class FixedSiteSession(requests.Session):
    def __init__(self, base_url, *, timeout=30):
        super().__init__()
        self.site_origin = origin(base_url)
        self.timeout = timeout

    def request(self, method, url, **kwargs):
        if self.site_origin != origin(url):
            raise ApiError('Request URL is outside the configured service')
        explicit_no_redirect = kwargs.get('allow_redirects') is False
        kwargs['allow_redirects'] = False
        kwargs.setdefault('timeout', self.timeout)
        response = super().request(method, url, **kwargs)
        if 300 <= response.status_code < 400 and not explicit_no_redirect:
            response.close()
            raise ApiError('Redirect not followed; configure the final service URL')
        return response
