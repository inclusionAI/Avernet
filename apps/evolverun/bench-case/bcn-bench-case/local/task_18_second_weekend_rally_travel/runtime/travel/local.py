"""Use the existing ticket, process and lifecycle contract for travel bookings."""
from .support.local import LocalShopping, rpc


class LocalTravel(LocalShopping):
    service_name = 'travel'
    context_directory = '.travel'
    tool_filename = 'travel_tools.py'

    def __init__(self, case, environment, run_dir, identity):
        super().__init__(case, environment, run_dir, identity)
