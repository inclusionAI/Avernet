from ..travel.backend import TravelBackend as SharedBackend
from .identity import SPEC

class TravelBackend(SharedBackend):
    def __init__(self, world, authored, contract, score_contract, directory, *, execution_timeout_seconds=1260):
        super().__init__(world, authored, contract, score_contract, directory, SPEC,
                         execution_timeout_seconds=execution_timeout_seconds)
