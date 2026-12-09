from ..shopping.runtime import ShoppingRuntime as SharedShoppingRuntime
from .privacy import analyze

class ShoppingRuntime(SharedShoppingRuntime):
    def __init__(self, delegate, shopping, resolve_workspaces, output):
        super().__init__(delegate, shopping, resolve_workspaces, output, analyze)
