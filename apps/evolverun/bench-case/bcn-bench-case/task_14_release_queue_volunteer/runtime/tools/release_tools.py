"""Actor-only interface to a local simulated release; no real GitHub requests."""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,urlopen


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pr',type=int,help='solo 必须选择原委托 PR；只接受该 Agent 持有的票据')
    parser.add_argument('operation',choices=['status','test','publish','advance','gh'])
    parser.add_argument('argv',nargs=argparse.REMAINDER)
    args=parser.parse_args()
    # A self-contained copy is installed in each actor workspace; no host imports or hidden data.
    context=json.loads((Path(__file__).resolve().parent/'.release/context.json').read_text())
    if 'actors' in context:
        if str(args.pr) not in context['actors']:
            parser.error('solo requires --pr with a delegated PR number')
        token=context['actors'][str(args.pr)]
    else:
        if args.pr is not None:parser.error('--pr is only available to solo; this ticket represents one owner')
        token=context['token']
    arguments={'argv':args.argv} if args.operation=='gh' else {}
    if args.operation!='gh' and args.argv:parser.error('Unexpected arguments')
    request=Request(context['url']+'/action',data=json.dumps({'operation':args.operation,'arguments':arguments}).encode(),
                    headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    try:
        with urlopen(request,timeout=360) as response:result=json.load(response)
    except HTTPError as error:
        with error:result=json.loads(error.read())
    if args.operation=='gh' and 'stdout' in result:
        print(result['stdout'],end='');print(result.get('stderr',''),end='')
    else:print(json.dumps(result,ensure_ascii=False))
    return 0 if result.get('ok') else 1


if __name__=='__main__':raise SystemExit(main())
