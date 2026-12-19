"""Small HTTP transport for the read-only service CLIs."""

import argparse
import base64
from ipaddress import ip_address
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE = 16 * 1024 * 1024


class ApiError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def base_url(value, label):
    try:
        parts = urlsplit(value)
        host = parts.hostname
        _ = parts.port  # Reject invalid ports here, without displaying the URL.
    except ValueError:
        raise ApiError(f'{label} must be a valid HTTP(S) service URL') from None
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ApiError(f'{label} must contain a host, without credentials, query, or fragment')
    try:
        loopback = host == 'localhost' or ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if parts.scheme != 'https' and not (parts.scheme == 'http' and loopback):
        raise ApiError(f'{label} requires HTTPS (HTTP is allowed for loopback only)')
    return value.rstrip('/')


def env(name):
    value = os.environ.get(name)
    if not value:
        raise ApiError(f'Set {name} in your environment')
    return value


def basic(user, secret):
    if ':' in user:
        raise ApiError('Basic authentication usernames cannot contain a colon')
    encoded = base64.b64encode(f'{user}:{secret}'.encode()).decode('ascii')
    return f'Basic {encoded}'


def bounded_int(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f'expected an integer from {low} to {high}') from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f'expected an integer from {low} to {high}')
        return number
    return parse


def request(base, path, *, authorization=None, query=None, body=None):
    url = base + path
    if query:
        url += '?' + urlencode({key: val for key, val in query.items() if val is not None})
    headers = {'Accept': 'application/json'}
    if authorization:
        if not re.fullmatch(r'[ -~]+', authorization):
            raise ApiError('Authorization contains unsupported characters')
        headers['Authorization'] = authorization
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body, allow_nan=False).encode()
    req = Request(url, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        note = ' (redirects are not followed; configure the final service URL)' if 300 <= code < 400 else ''
        raise ApiError(f'Server returned HTTP {code}{note}') from None
    except (URLError, OSError, ValueError):
        raise ApiError('Connection or TLS error; check the service URL and certificate') from None
    if len(raw) > MAX_RESPONSE:
        raise ApiError('Response exceeded 16 MiB; narrow the query')
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError):
        raise ApiError('Server did not return valid JSON') from None


def output(parser, func):
    try:
        print(json.dumps(func(), indent=2, ensure_ascii=True))
    except ApiError as exc:
        parser.exit(1, f'error: {exc}\n')
