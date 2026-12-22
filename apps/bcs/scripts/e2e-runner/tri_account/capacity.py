"""Bounded personal-space inventory. A quota estimate never grants ownership."""
import re
from urllib.parse import urlencode

from tri_account_preprod_run import http_json
from .bindings import Blocked, require


def live_ids(runner, owner, slots):
    reason = 'fresh_capacity_unverified'

    def read(suffix, **params):
        query = urlencode({'user_id': owner['user_id'], **params})
        status, doc, _ = http_json('GET', f'{runner.bot_origin}/openapi/v1/bots{suffix}?{query}',
                                   cookie=owner['cookie'], origin=runner.browser_origin,
                                   timeout=runner.timeout)
        require(status == 200 and isinstance(doc, dict) and doc.get('success') is not False
                and doc.get('code') == 200000 and isinstance(doc.get('data'), dict), reason)
        return doc['data']

    try:
        ceiling = read('/ceiling')['ceiling']
        page = read('', page=1, page_size=100)
        rows = page['items']
        require(type(ceiling) is int and type(page['total']) is int and isinstance(rows, list)
                and page['total'] == len(rows) <= 100, reason)
        ids = set()
        for row in rows:
            bare = row['bot_id']
            require(isinstance(bare, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', bare)
                    and bare not in ids, reason)
            ids.add(bare)
            # A BCN address can survive an owner handoff. Exclude both locators.
        limits = owner['capacity']
        require(len(rows) >= limits['fixed_bots'], reason)
        require(1 <= slots <= min(4, limits['free_slots'])
                and len(rows) + slots <= min(ceiling, limits['quota']), 'fresh_capacity_exhausted')
        return ids | {row['bcn_bot_id'].split(':')[0] for row in rows if row.get('bcn_bot_id')}
    except Blocked:
        raise
    except Exception:
        raise Blocked(reason) from None
