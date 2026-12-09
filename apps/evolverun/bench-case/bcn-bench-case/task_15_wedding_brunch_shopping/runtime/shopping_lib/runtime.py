from ..shopping.runtime import ShoppingRuntime as SharedShoppingRuntime
from .privacy import analyze

class ShoppingRuntime(SharedShoppingRuntime):
    def __init__(self, delegate, shopping, resolve_workspaces, output, turn_members=()):
        super().__init__(delegate, shopping, resolve_workspaces, output, analyze, turn_members)
