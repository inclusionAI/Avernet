from pathlib import Path
import sys
CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
from task_15_wedding_brunch_shopping.runtime.shopping.prepare_environment import main

if __name__ == '__main__': main(CASE)