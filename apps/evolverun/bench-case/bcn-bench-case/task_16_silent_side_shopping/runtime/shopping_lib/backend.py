import time
from ..shopping.backend import ShoppingBackend as SharedBackend, canonical, sha
from .identity import SPEC
from .assessment import audit_world

class ShoppingBackend(SharedBackend):
    def __init__(self, world, row, contract, score_contract, directory,
                 execution_timeout_seconds=1260, monotonic=time.monotonic):
        super().__init__(world, row, contract, score_contract, directory, SPEC,
                         audit_world, execution_timeout_seconds, monotonic)
