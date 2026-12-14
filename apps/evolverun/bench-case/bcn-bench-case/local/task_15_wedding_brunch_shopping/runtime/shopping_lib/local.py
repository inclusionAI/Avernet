from ..shopping.local import LocalShopping as SharedLocalShopping, rpc
from .identity import SPEC

class LocalShopping(SharedLocalShopping):
    def __init__(self, case, environment, run_dir, *, coordinator_checkout=False):
        super().__init__(case, environment, run_dir, SPEC, coordinator_checkout=coordinator_checkout)
