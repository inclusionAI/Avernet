from pathlib import Path
import sys
CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))
import argparse
import json
from task_14_release_queue_volunteer.runtime.case_config import SPEC
from task_14_release_queue_volunteer.runtime.release.server import serve

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',type=Path,required=True)
    serve(json.loads(parser.parse_args().config.read_text()),SPEC)
