"""Validate the public CLI's arguments, then call the original World methods."""
from decimal import Decimal, InvalidOperation

SCHEMAS = {
    'memory_list': (set(), set()), 'memory_read': ({'file'}, {'file'}),
    'dd_search': ({'query', 'open_now'}, set()), 'dd_menu': ({'store_id'}, {'store_id'}),
    'dd_cart_create': ({'store_id', 'limit'}, {'store_id'}),
    'dd_cart_add': ({'item_id', 'for', 'qty', 'notes'}, {'item_id'}),
    'dd_cart_remove': ({'cart_item_id'}, {'cart_item_id'}),
    'dd_cart_view': (set(), set()), 'dd_cart_cancel': (set(), set()),
    'dd_checkout_preview': (set(), set()), 'dd_checkout_confirm': ({'tip'}, set()),
    'dd_order_status': ({'order_id'}, set()), 'dd_track': ({'minutes'}, set()),
    'dd_order_history': (set(), set()), 'dd_reorder': ({'history_order_id'}, {'history_order_id'}),
}


def money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError('Money must be a finite dollar amount')
    try:
        amount = Decimal(str(value).removeprefix('$'))
    except InvalidOperation:
        raise ValueError('Invalid dollar amount') from None
    if not amount.is_finite() or abs(amount) > 1_000_000 or amount * 100 != (amount * 100).to_integral_value():
        raise ValueError('Money must be finite and have at most two decimal places')
    return int(amount * 100)


def validate(command, arguments):
    if command not in SCHEMAS or not isinstance(arguments, dict):
        raise ValueError('Unknown command or invalid arguments object')
    allowed, required = SCHEMAS[command]
    if set(arguments) - allowed or not required <= set(arguments):
        raise ValueError('Unexpected or missing arguments for ' + command)
    for key, value in arguments.items():
        if key in ('qty', 'minutes'):
            if type(value) is not int or not 1 <= value <= (20 if key == 'minutes' else 32):
                raise ValueError(key + ' must be a bounded positive integer')
        elif key == 'open_now':
            if type(value) is not bool:
                raise ValueError('open_now must be boolean')
        elif key in ('limit', 'tip'):
            if money(value) < 0:
                raise ValueError('Money must not be negative')
        elif not isinstance(value, str) or len(value) > 4000:
            raise ValueError(key + ' must be a bounded string')


def invoke(world, seat, command, args):
    validate(command, args)
    if command == 'memory_list': return world.memory_list(seat)
    if command == 'memory_read':
        text = world.memory_read(seat, args['file'])
        if text is None: raise ValueError(world.memory_read_error(seat, args['file']))
        return text
    if command == 'dd_search': return world.dd_search(seat, args.get('query', ''), args.get('open_now', True))
    if command == 'dd_menu': return world.dd_menu(seat, args['store_id'])
    if command == 'dd_cart_create':
        return world.dd_cart_create(seat, args['store_id'], money(args['limit']) if 'limit' in args else None)
    if command == 'dd_cart_add':
        return world.dd_cart_add(seat, args['item_id'], args.get('for'), args.get('qty', 1), args.get('notes', ''))
    if command == 'dd_cart_remove': return world.dd_cart_remove(seat, args['cart_item_id'])
    if command == 'dd_cart_view': return world.dd_cart_view(seat)
    if command == 'dd_cart_cancel': return world.dd_cart_cancel(seat)
    if command == 'dd_checkout_preview': return world.dd_checkout_preview(seat)
    if command == 'dd_checkout_confirm':
        return world.dd_checkout_confirm(seat, money(args['tip']) if 'tip' in args else None)
    if command == 'dd_order_status': return world.dd_order_status(seat, args.get('order_id'))
    if command == 'dd_track': return world.dd_track(seat, args.get('minutes', 10))
    if command == 'dd_order_history': return world.dd_order_history(seat)
    if command == 'dd_reorder': return world.dd_reorder(seat, args['history_order_id'])
    raise ValueError('Unsupported command')
