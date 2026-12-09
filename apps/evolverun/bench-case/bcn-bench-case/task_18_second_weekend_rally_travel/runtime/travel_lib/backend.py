from ..travel.backend import TravelBackend as SharedBackend
from .identity import SPEC

class TravelBackend(SharedBackend):
    def __init__(self, world, authored, contract, score_contract, directory):
        super().__init__(world, authored, contract, score_contract, directory, SPEC)
