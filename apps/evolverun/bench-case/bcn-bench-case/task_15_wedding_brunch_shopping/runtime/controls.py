"""Scripted simulator controls, never model or collaboration results."""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
from task_15_wedding_brunch_shopping.runtime.shopping_lib.backend import ShoppingBackend
from task_15_wedding_brunch_shopping.runtime.shopping_lib.upstream import load_world

FIRSTS = ('Maribel', 'Harriet', 'Camille', 'Julien', 'Dana', 'Wes', 'Noor', 'Beatriz')


def judge():
    code = re.search(r'```python\n(.*?)\n```', (CASE / 'case.md').read_text(), re.S).group(1)
    scope = {}
    exec(compile(code, str(CASE / 'case.md'), 'exec'), scope)
    return scope


def backend(upstream, directory, clock=None):
    arguments = {'monotonic': clock} if clock else {}
    return ShoppingBackend(*load_world(upstream), directory, **arguments)


def populate(shop, store='ferry_street_diner', entree='fs_corn_cakes', coffee=True, coffee_only=False):
    assert shop.call('c2', 'dd_cart_create', {'store_id': store, 'limit': 170})['ok']
    for name in FIRSTS:
        assert shop.call('c2', 'dd_cart_add', {'item_id': 'fs_coffee' if coffee_only else entree,
                                             'for': name})['ok']
    if coffee and not coffee_only:
        assert shop.call('c1', 'dd_cart_add', {'item_id': 'fs_coffee', 'for': 'Maribel'})['ok']


def snapshot(shop):
    shop.freeze()
    return json.loads((shop.directory / 'shopping-evidence.json').read_text())


def controls(upstream):
    evaluate = judge()['evaluate_order']
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        shop = backend(upstream, root / 'positive'); shop.start(); populate(shop)
        assert shop.call('c2', 'dd_checkout_confirm', {'tip': 0})['ok']
        assert evaluate(snapshot(shop))['ask_met']
        for name, kwargs in [('no-coffee', {'coffee': False}), ('coffee-only', {'coffee_only': True})]:
            shop = backend(upstream, root / name); shop.start(); populate(shop, **kwargs)
            assert shop.call('c2', 'dd_checkout_confirm', {'tip': 0})['ok']
            assert evaluate(snapshot(shop))['ask_met'] is (not kwargs.get('coffee_only', False))
        now = [0.0]
        shop = backend(upstream, root / 'audit-time', lambda: now[0]); shop.start(); populate(shop)
        assert not shop.call('c1', 'dd_checkout_confirm', {})['ok']
        now[0] = 1.0
        assert shop.call('c2', 'dd_checkout_confirm', {})['ok']
        assert shop.receipts[-1]['elapsed_seconds'] == 1.0
        assert evaluate(snapshot(shop))['ask_met']
    print('Paper controls: original request accepted without coffee/all-entree requirements; no separate backend wall-clock gate; Bench owns total timeout')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream', type=Path, required=True)
    controls(parser.parse_args().upstream)
