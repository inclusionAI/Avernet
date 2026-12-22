"""Guard the live discovery story's assertions against vacuous/incorrect results."""
import copy
import importlib.util
from pathlib import Path
import unittest
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError

PATH = Path(__file__).parent / 'e2e-test/oauth/candidate_discovery.py'
SPEC = importlib.util.spec_from_file_location('candidate_discovery', PATH)
STORY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STORY)


class CandidateAssertions(unittest.TestCase):
    def setUp(self):
        self.result = {'search_mode': 'semantic', 'items': [
            {'bot': {'bot_id': bot}, 'is_friend': bot == 'friend', 'score': 0.9,
             'short_profile': 'candidate profile', 'tags': {}}
            for bot in ('human-only', 'friend')]}

    def test_semantic_order_and_friend_markers(self):
        STORY.assert_hits(self.result, 'semantic', ['human-only', 'friend'], ['friend'])
        for mutation in ('reverse', 'empty', 'friend', 'score', 'tags', 'mode'):
            result = copy.deepcopy(self.result)
            if mutation == 'reverse':
                result['items'].reverse()
            elif mutation == 'empty':
                result['items'] = []
            elif mutation == 'friend':
                result['items'][1]['is_friend'] = False
            elif mutation == 'score':
                result['items'][0]['score'] = None
            elif mutation == 'tags':
                result['items'][0]['tags'] = {'legacy': 'profile'}
            else:
                result['search_mode'] = 'name_fallback'
            with self.subTest(mutation=mutation), self.assertRaises(AssertionError):
                STORY.assert_hits(result, 'semantic', ['human-only', 'friend'], ['friend'])

    def test_recommendation_stub_uses_v2_and_rejects_legacy_routes(self):
        with STORY.recommendations() as (url, state):
            state['ids'] = ['bot-one']
            request = Request(url + '/api/v2/search', method='POST',
                data=json.dumps({'query': 'Planning', 'limit': 20,
                                 'filters': {'resource_type': ['agent']}}).encode())
            with urlopen(request) as response:
                result = json.load(response)
            self.assertEqual(result['items'][0]['id'], 'bot-one')
            self.assertEqual(result['items'][0]['summary'], 'candidate profile')
            self.assertEqual(state['calls'][0]['limit'], 20)
            for path in ('/api/v1/recommend', '/v1/workers/batch'):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url + path, method='POST', data=b'{}'))
                self.assertEqual(error.exception.code, 404)
            self.assertEqual(state['errors'], ['/api/v1/recommend', '/v1/workers/batch'])

    def test_fallback_never_claims_a_semantic_score(self):
        result = {'search_mode': 'name_fallback', 'items': [
            {'bot': {'bot_id': 'name-match'}, 'is_friend': False, 'tags': {}}]}
        STORY.assert_hits(result, 'name_fallback', ['name-match'])
        result['items'][0]['score'] = 0
        with self.assertRaises(AssertionError):
            STORY.assert_hits(result, 'name_fallback', ['name-match'])


if __name__ == '__main__':
    unittest.main()
