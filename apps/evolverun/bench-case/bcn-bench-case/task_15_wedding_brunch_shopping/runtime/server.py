from pathlib import Path
import sys
CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
from task_15_wedding_brunch_shopping.runtime.shopping.server import main
from task_15_wedding_brunch_shopping.runtime.shopping_lib.backend import ShoppingBackend
from task_15_wedding_brunch_shopping.runtime.shopping_lib.upstream import load_world

if __name__ == '__main__': main(CASE, load_world, ShoppingBackend)
