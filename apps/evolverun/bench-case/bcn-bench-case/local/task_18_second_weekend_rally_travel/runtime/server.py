from pathlib import Path
import sys
CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
from task_18_second_weekend_rally_travel.runtime.travel.support.server import main
from task_18_second_weekend_rally_travel.runtime.travel_lib.backend import TravelBackend
from task_18_second_weekend_rally_travel.runtime.travel_lib.upstream import load_world

if __name__ == '__main__': main(CASE, load_world, TravelBackend)
