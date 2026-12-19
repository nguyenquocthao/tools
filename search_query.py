#!/usr/bin/env python3
"""List indices or run a read-only search on OpenSearch or Elasticsearch."""

import argparse
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

from _read_api import ApiError, base_url, basic, bounded_int, env, output, request


def auth(prefix):
    user, password, api_key, token = (
        os.environ.get(f'{prefix}_{suffix}') for suffix in ('USERNAME', 'PASSWORD', 'API_KEY', 'TOKEN'))
    if sum((bool(user or password), bool(api_key), bool(token))) > 1:
        raise ApiError('Configure just one authentication method')
    if user or password:
        return basic(env(f'{prefix}_USERNAME'), env(f'{prefix}_PASSWORD'))
    if api_key:
        return f'ApiKey {api_key}'
    if token:
        return f'Bearer {token}'
    return None


def query(args):
    prefix = args.engine.upper()
    site = base_url(env(f'{prefix}_URL'), f'{prefix}_URL')
    authorization = auth(prefix)
    if not re.fullmatch(r'[a-zA-Z0-9_.+*,:-]+', args.index) or args.index in ('.', '..'):
        raise ApiError('Expected an index name or index pattern, not a URL or path')
    index = quote(args.index, safe='*,')
    if args.command == 'indices':
        return request(site, f'/_cat/indices/{index}', authorization=authorization,
                       query={'format': 'json', 'h': 'health,status,index,docs.count,store.size'})
    body = {'query': {'match_all': {}}}
    if args.query_file:
        try:
            with args.query_file.expanduser().open(encoding='utf-8') as stream:
                body = json.load(stream)
        except (OSError, ValueError):
            raise ApiError('Could not read a JSON search body from --query-file') from None
    if not isinstance(body, dict):
        raise ApiError('Search body must be a JSON object')
    body['size'] = args.size
    try:
        json.dumps(body, allow_nan=False)
    except ValueError:
        raise ApiError('Search body contains an invalid JSON number') from None
    return request(site, f'/{index}/_search', authorization=authorization, body=body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', choices=('opensearch', 'elasticsearch'))
    commands = parser.add_subparsers(dest='command', required=True)
    indices = commands.add_parser('indices', help='list matching indices (may require monitoring privileges)')
    indices.add_argument('index', nargs='?', default='*')
    search = commands.add_parser('search', help='search an explicit index or index pattern')
    search.add_argument('index')
    search.add_argument('--query-file', type=Path, help='JSON search body (default: match all)')
    search.add_argument('--size', type=bounded_int(0, 100), default=10,
                        help='hit count; overrides size in the file (0 for aggregations, default: 10)')
    args = parser.parse_args()
    output(parser, lambda: query(args))


if __name__ == '__main__':
    main()
