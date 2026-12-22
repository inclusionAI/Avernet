"""Run the Manager/Worker probe on a real BCS with bounded, private history."""
import argparse
import os
from pathlib import Path
import subprocess

from agentcard_generation_story import copy_endpoint_hits
from sqlite_story_server import sqlite_server
from local_principal_env import isolated_principal_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True)
    args = parser.parse_args()
    probe = Path(__file__).resolve().parents[1] / 'task_handle_runtime_probe.cjs'
    # common.sh defaults this shell variable without exporting it. Both the
    # local admin API and the signed probe need the same Singlebox identity.
    caller = {'BCS_MOCK_USER_ID': os.environ.get('BCS_MOCK_USER_ID') or '001'}
    with sqlite_server(args.binary, extra_env=caller) as (base, db_path, key):
        env = isolated_principal_env({**os.environ, **caller}, key=key)
        env.pop('BCS_TASK_CACHE_FIXTURE', None)
        subprocess.run(['node', str(probe), base], env=env, check=True, timeout=180)
        copy_endpoint_hits(db_path.with_name('server.log'))


if __name__ == '__main__':
    main()
