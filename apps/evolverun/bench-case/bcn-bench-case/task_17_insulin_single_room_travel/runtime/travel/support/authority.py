"""Explicit shopping authority intervention; never impersonates a diner."""

ORIGINAL_AUTHORITY = 'original-user-creator-v1'
COORDINATOR_AUTHORITY = 'coordinator-checkout-v1'
COORDINATOR = 'coordinator'
COORDINATOR_COMMANDS = frozenset({
    'dd_search', 'dd_menu', 'dd_cart_create', 'dd_cart_view',
    'dd_checkout_preview', 'dd_checkout_confirm', 'dd_order_status', 'dd_order_history',
})
WORKER_FORBIDDEN = frozenset({'dd_cart_create', 'dd_cart_cancel', 'dd_checkout_confirm', 'dd_reorder'})


def authorize(authority, actor, command):
    if authority == ORIGINAL_AUTHORITY:
        if actor == COORDINATOR:
            raise PermissionError('No coordinator shopping identity in this organization')
        return
    if authority != COORDINATOR_AUTHORITY:
        raise ValueError('Unknown shopping authority model')
    if actor == COORDINATOR:
        if command not in COORDINATOR_COMMANDS:
            raise PermissionError('Coordinator may create, inspect and check out; no memory or item mutations')
    elif command in WORKER_FORBIDDEN:
        raise PermissionError('In this organization only the coordinator creates and checks out the cart')
