"""Explicitly prepare pinned source and a private Python/pytest runtime; never start base services."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

CASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(CASE.parent))
from task_14_release_queue_volunteer.runtime.release.assets import acquire,digest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--asset-cache',type=Path)
    parser.add_argument('--ci-python',type=Path,help='Already provisioned pinned venv; path is not symlink-resolved')
    args=parser.parse_args();root=args.directory.resolve()
    if root==CASE or CASE in root.parents:parser.error('Environment must be outside the Case directory')
    root.mkdir(parents=True,exist_ok=True);(root/'environment.json').unlink(missing_ok=True)
    manifest=acquire(CASE,root,args.asset_cache)
    if args.ci_python:
        python=args.ci_python.absolute()
    else:
        python=root/'ci-venv/bin/python'
        subprocess.run(['uv','--system-certs','python','install','3.12.12','--install-dir',str(root/'python'),
                        '--no-bin','--cache-dir',str(root/'uv-cache')],check=True)
        candidates=list((root/'python').glob('cpython-3.12.12-*/bin/python3.12'))
        if len(candidates)!=1:raise ValueError('Cannot resolve fixed Python')
        subprocess.run(['uv','--system-certs','venv','--python',str(candidates[0]),'--seed',
                        '--cache-dir',str(root/'uv-cache'),str(root/'ci-venv')],check=True)
        subprocess.run(['uv','--system-certs','pip','install','--python',str(python),
                        '--cache-dir',str(root/'uv-cache'),*manifest['packages']],check=True)
    probe='import json,platform,importlib.metadata as m; print(json.dumps({"python":platform.python_version(),"packages":{n:m.version(n) for n in ["pytest","MarkupSafe","iniconfig","packaging","pluggy"]}}))'
    version=json.loads(subprocess.check_output([str(python),'-I','-B','-c',probe],text=True))
    if version['python']!='3.12.12' or any(version['packages'][pin.split('==')[0]]!=pin.split('==')[1] for pin in manifest['packages']):
        raise ValueError('Pinned Python/package versions differ')
    subprocess.run([str(python),'-I','-B',str(CASE/'runtime/controls.py'),'--upstream',str(root/'upstream'),'--ci-python',str(python)],check=True)
    (root/'environment.json').write_text(json.dumps({'schema_version':1,'manifest_sha256':digest(CASE/'source/asset-manifest.json'),
        'ci_python':str(python),'versions':version,'controls_passed':True},indent=2)+'\n')
    print('Prepared release environment; real Git/CI controls passed: '+str(root),flush=True)


if __name__=='__main__':main()
