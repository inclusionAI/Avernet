import time
from ..shopping.backend import ShoppingBackend as SharedBackend, canonical, sha
from .identity import SPEC

class ShoppingBackend(SharedBackend):
    def __init__(self, world, row, contract, score_contract, directory,
                 deadline_seconds=1260, monotonic=time.monotonic):
        super().__init__(world, row, contract, score_contract, directory, SPEC,
                         lambda world, summary: {}, deadline_seconds, monotonic)
