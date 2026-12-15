from ..shopping.upstream import load_world as shared_load_world
from .identity import SPEC

def load_world(directory):
    return shared_load_world(directory, SPEC)
