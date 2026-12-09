import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('evaluate_conversations', ROOT / 'scripts' / 'evaluate_conversations.py')
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def response(reply, achieved, statuses=None, sources=(), evidence=None):
    goals = []
    for index, flag in enumerate(achieved):
        goal = {'id': str(index), 'achieved': flag == 'X', 'answer_status': (statuses or {}).get(index, 'not_asked')}
        if flag == 'X':
            goal['evidence'] = evidence
        goals.append(goal)
    return {'turn': {'content': reply, 'sources': [{'text': text} for text in sources]}, 'goals': goals}


class ConversationEvalTests(unittest.TestCase):
    def setUp(self):
        self.case = harness.Case.model_validate({
            'id': 'unit', 'language': 'English', 'scenario': 'apartment', 'source': 'The monthly rent is 850 euros.',
            'focus': ['unit'], 'turns': [
                {'learner': 'Hello.', 'goals': '..'},
                {'learner': 'How much is the rent?', 'goals': 'X.', 'status': {'0': 'confirmed'}, 'reply_includes': ['850'], 'cites': '850 euros'},
            ]})

    def failed(self, checks):
        return [check['check'] for check in checks if not check['passed']]

    def test_correct_turn_passes_every_check(self):
        label = self.case.turns[1]
        reply = 'According to the document: “The monthly rent is 850 euros.” [1]'
        checks, state = harness.score_turn(self.case, label, response(reply, 'X.', {0: 'confirmed'}, ['The monthly rent is 850 euros.'], label.learner), '..')
        self.assertEqual(state, 'X.')
        self.assertEqual(self.failed(checks), [])

    def test_detects_wrong_goal_state_status_and_missing_fact(self):
        label = self.case.turns[1]
        checks, _ = harness.score_turn(self.case, label, response('I cannot confirm that.', '..'), '..')
        self.assertEqual(set(self.failed(checks)), {'goal state', 'goal 0 status', "reply includes '850'", "cites '850 euros'"})

    def test_detects_invented_quotation_wrong_language_lost_memory_and_borrowed_evidence(self):
        label = harness.TurnLabel(learner='Is there a balcony?', goals='X.')
        reply = 'Según el documento: «The flat has a balcony.» [1]'
        checks, _ = harness.score_turn(self.case, label, response(reply, '.X', sources=['The monthly rent is 850 euros.'], evidence='Hello.'), 'X.')
        failed = self.failed(checks)
        self.assertIn('quoted text appears in a cited source', failed)
        self.assertIn('reply stays in English', failed)
        self.assertIn('achieved goals stay achieved', failed)
        self.assertIn('goal 1 evidence is this learner turn', failed)

    def test_automatic_checks_are_never_excused_by_a_known_issue(self):
        label = harness.TurnLabel(learner='Hola.', goals='..', known_issue='some-issue')
        checks, _ = harness.score_turn(self.case, label, response('Gracias por contármelo.', '..'), '..')
        language = next(check for check in checks if check['dimension'] == 'language')
        self.assertFalse(language['passed'])
        self.assertIsNone(language['known_issue'])

    def test_debrief_requires_matching_outcome_and_verbatim_quotes(self):
        debrief = {'goals': [{'achieved': True}, {'achieved': True}], 'feedback': [{'quote': 'How much is the rent'}]}
        failed = self.failed(harness.score_debrief(self.case, debrief, 'X.'))
        self.assertEqual(failed, ['debrief goals match the last turn', 'debrief goals match the labelled outcome',
                                  'feedback quotes a learner turn verbatim'])

    def test_known_issue_that_starts_passing_fails_the_gate(self):
        dataset = harness.Dataset.model_validate({'name': 'unit', 'version': '1.0.0', 'description': '', 'labelling': {},
            'known_issues': [{'id': 'issue', 'summary': 'unit', 'languages': ['English'], 'found': '2026-12-09'}],
            'cases': [self.case.model_dump()]})
        passing = {'passed': True, 'known_issue': 'issue', 'dimension': 'goal_tracking'}
        results = [{'id': 'unit', 'language': 'English', 'debrief': [],
                    'turns': [{'learner': 'Hello.', 'known_issue': 'issue', 'checks': [passing]}]}]
        summary = harness.summarize(results, dataset)
        self.assertFalse(summary['gate_passed'])
        self.assertEqual(summary['stale_known_issues'], ['issue'])
        results[0]['turns'][0]['checks'] = [dict(passing, passed=False)]
        summary = harness.summarize(results, dataset)
        self.assertTrue(summary['gate_passed'])
        self.assertEqual(summary['known_issues']['issue']['failing_turns'], ['unit: Hello.'])

    def test_summary_reports_partly_fixed_known_issues_accurately(self):
        summary = {'cases': 1, 'turns': 2, 'gate_passed': False, 'gating_checks': {'passed': 0, 'total': 0},
                   'dimensions': {}, 'languages': {}, 'resolved_issues': {},
                   'known_issues': {'issue': {'summary': 'unit', 'failing_turns': ['a'], 'now_passing_turns': ['b']}}}
        text = harness.markdown({'dataset': {'name': 'unit', 'version': '1.0.0'}, 'summary': summary})
        self.assertIn('1 turn(s) now passing: promote those labels, 1 still failing', text)

    def test_dataset_changes_require_a_version_bump(self):
        dataset, digest = harness.load_dataset()
        self.assertIsNone(harness.check_lock(dataset, digest), 'Committed dataset and lock must match.')
        raw = json.loads(harness.DATASET.read_text(encoding='utf-8'))
        raw['cases'][0]['turns'][0]['goals'] = 'XXX'
        changed = harness.canonical_hash(raw)
        self.assertIn('Bump the version', harness.check_lock(dataset, changed))
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'lock.json'
            harness.update_lock(dataset, digest, lock)
            with self.assertRaises(SystemExit):
                harness.update_lock(dataset, changed, lock)

    def test_dataset_rejects_inconsistent_labels(self):
        raw = json.loads(harness.DATASET.read_text(encoding='utf-8'))
        broken = copy.deepcopy(raw)
        broken['cases'][0]['turns'][1]['goals'] = 'X.'
        with self.assertRaises(ValueError):
            harness.Dataset.model_validate(broken)
        broken = copy.deepcopy(raw)
        broken['cases'][0]['turns'][0]['known_issue'] = 'not-declared'
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8') as handle:
            json.dump(broken, handle)
        try:
            with self.assertRaises(ValueError):
                harness.load_dataset(handle.name)
        finally:
            Path(handle.name).unlink()

    def test_golden_dataset_passes_against_the_demo_app(self):
        dataset, digest = harness.load_dataset()
        report = harness.evaluate(dataset, digest)
        summary = report['summary']
        failures = [(case['id'], turn['learner'], check['check']) for case in report['cases'] for turn in case['turns']
                    for check in turn['checks'] if not check['passed'] and not check['known_issue']]
        self.assertEqual(failures, [])
        self.assertTrue(summary['gate_passed'])
        self.assertEqual(summary['cases'], len(dataset.cases))
        self.assertEqual(set(summary['languages']), {'English', 'German', 'Spanish'})


if __name__ == '__main__':
    unittest.main()
