"""Actor CLI for the simulated shared trip draft; no real merchant or payment service is used."""
import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as', dest='actor', help='solo 必须指定原用户代表的业务别名')
    parser.add_argument('command')
    parser.add_argument('arguments', nargs='?', default='{}', help='JSON object of tool arguments')
    args = parser.parse_args()
    context = json.loads((Path(__file__).resolve().parent / '.travel/context.json').read_text())
    if 'actors' in context:
        if args.actor not in context['actors']:
            parser.error('solo requires --as with a delegated user alias')
        token = context['actors'][args.actor]
    else:
        if args.actor is not None:
            parser.error('--as is only available to solo; this ticket represents one authenticated actor')
        token = context['token']
    arguments = json.loads(args.arguments)
    if not isinstance(arguments, dict): parser.error('arguments must be a JSON object')
    body = json.dumps({'command': args.command, 'arguments': arguments}, allow_nan=False).encode()
    request = Request(context['url'] + '/action', data=body,
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=30) as response: result = json.load(response)
    except HTTPError as error:
        with error: result = json.loads(error.read())
        print(json.dumps(result, ensure_ascii=False)); return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('ok') is True else 1


if __name__ == '__main__': raise SystemExit(main())
