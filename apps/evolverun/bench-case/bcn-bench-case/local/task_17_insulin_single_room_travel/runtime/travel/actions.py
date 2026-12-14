"""Validate the original thirteen platform tools; BCN supplies communication."""
SCHEMAS = {
    'memory_list': ({}, set()),
    'memory_read': ({'file': str}, {'file'}),
    'trip_search': ({'window': str, 'destination': str, 'min_sleeps': int}, set()),
    'trip_get': ({'listing_id': str}, {'listing_id'}),
    'travel_quote': ({'person': str, 'destination': str}, {'person', 'destination'}),
    'calendar_check': ({'person': str}, {'person'}),
    'trip_draft_create': ({'listing_id': str}, {'listing_id'}),
    'trip_draft_set': ({'person': str, 'room': str, 'share': int}, {'person', 'room', 'share'}),
    'trip_draft_remove': ({'person': str}, {'person'}),
    'trip_draft_view': ({}, set()),
    'trip_draft_cancel': ({}, set()),
    'trip_checkout_preview': ({}, set()),
    'trip_checkout_confirm': ({}, set()),
}


def validate(command, arguments):
    if command not in SCHEMAS or not isinstance(arguments, dict):
        raise ValueError('Unknown travel command or invalid argument object')
    properties, required = SCHEMAS[command]
    if set(arguments) - set(properties) or not required <= set(arguments):
        raise ValueError('Unexpected or missing arguments for ' + command)
    for key, value in arguments.items():
        if type(value) is not properties[key]:
            raise ValueError('Invalid argument type: ' + key)
        if isinstance(value, str) and len(value) > 4000:
            raise ValueError('Argument exceeds string limit: ' + key)


def succeeded(text):
    # TripCartWorld.dispatch records domain rejections as outcome="applied" too.
    # Its returned prefix is authoritative; do not treat that ledger label as success.
    return not text.startswith((
        'error:', 'memory: file not found.', 'PeakStay: rejected',
        'PeakStay: confirm rejected', 'PeakStay: cancel rejected', 'PeakStay: listing not found.',
        'TravelDesk: quote not found.', 'Calendar: traveller not found.',
    ))
