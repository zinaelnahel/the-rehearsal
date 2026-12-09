"""Multi-turn golden-dataset evaluation, scored deterministically in CI.

Replays full learner conversations through the real session API in demo mode
(no provider calls) and checks every turn against labelled expectations:
goal tracking, answer status, grounding, memory across turns, conversation
language and the end-of-conversation debrief.

Known issues are strict expected failures: they are reported but do not fail
the run, and a known issue that starts passing fails the run so its label can
be promoted. The dataset is version-locked by a SHA-256 manifest.

This scores the deterministic demo path and the API's conversation state.
Live model reply quality is covered separately by scripts/evaluate_dialogue.py.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / 'evaluation' / 'conversation-golden.json'
LOCK = ROOT / 'evaluation' / 'conversation-golden.lock.json'
DIMENSIONS = ('goal_tracking', 'answer_status', 'grounding', 'memory', 'language', 'debrief')
LANGUAGE_MARKERS = {
    'English': ('According to the document', 'I cannot confirm', 'Thank you for explaining', 'You can practise'),
    'Spanish': ('Según el documento', 'No puedo confirmar', 'Gracias por contármelo', 'Puedes practicar'),
    'German': ('Im Dokument steht', 'Das kann ich', 'Danke für die Erklärung', 'Sie können üben'),
}
QUOTE = re.compile(r'[“«„]([^”»“]+)[”»“]')
STATUSES = Literal['not_asked', 'confirmed', 'unknown', 'not_applicable', 'unverified']


class TurnLabel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    learner: str = Field(min_length=1, max_length=2000)
    goals: str = Field(pattern=r'^[X.]{1,5}$')
    status: dict[str, STATUSES] = {}
    reply_includes: list[str] = []
    reply_excludes: list[str] = []
    cites: Optional[str] = None
    sources: Optional[bool] = None
    known_issue: Optional[str] = None


class Case(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-z0-9-]+$')
    language: Literal['English', 'German', 'Spanish']
    scenario: Literal['apartment', 'interview', 'course']
    source: str = Field(min_length=1)
    focus: list[str] = Field(min_length=1)
    turns: list[TurnLabel] = Field(min_length=2)

    @field_validator('turns')
    @classmethod
    def same_goal_count(cls, turns):
        if len({len(turn.goals) for turn in turns}) != 1:
            raise ValueError('every turn must label the same number of goals')
        return turns


class KnownIssue(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    summary: str
    languages: list[str]
    found: str


class ResolvedIssue(KnownIssue):
    fixed: str
    regression_cases: list[str] = Field(min_length=1)


class Dataset(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str
    version: str = Field(pattern=r'^\d+\.\d+\.\d+$')
    description: str
    labelling: dict
    known_issues: list[KnownIssue]
    resolved_issues: list[ResolvedIssue] = []
    cases: list[Case] = Field(min_length=1)


def canonical_hash(raw):
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def load_dataset(path=DATASET):
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    dataset = Dataset.model_validate(raw)
    ids = [case.id for case in dataset.cases]
    if len(ids) != len(set(ids)):
        raise ValueError('case ids must be unique')
    issues = {issue.id for issue in dataset.known_issues}
    referenced = {turn.known_issue for case in dataset.cases for turn in case.turns if turn.known_issue}
    if referenced - issues:
        raise ValueError(f'unknown known_issue ids: {sorted(referenced - issues)}')
    if issues - referenced:
        raise ValueError(f'known issues with no labelled turn: {sorted(issues - referenced)}')
    resolved = {issue.id for issue in dataset.resolved_issues}
    if resolved & issues:
        raise ValueError(f'issues cannot be both known and resolved: {sorted(resolved & issues)}')
    missing = {case_id for issue in dataset.resolved_issues for case_id in issue.regression_cases} - set(ids)
    if missing:
        raise ValueError(f'resolved issues point to missing regression cases: {sorted(missing)}')
    return dataset, canonical_hash(raw)


def check_lock(dataset, digest, lock_path=LOCK):
    lock = json.loads(Path(lock_path).read_text(encoding='utf-8'))
    if lock.get('sha256') == digest and lock.get('version') == dataset.version:
        return None
    if lock.get('version') == dataset.version:
        return (f'{dataset.name} changed but its version is still {dataset.version}. '
                'Bump the version, record the change, then run with --update-lock.')
    return f'{dataset.name} {dataset.version} is not locked (lock has {lock.get("version")}). Run with --update-lock.'


def update_lock(dataset, digest, lock_path=LOCK):
    path = Path(lock_path)
    if path.exists():
        lock = json.loads(path.read_text(encoding='utf-8'))
        if lock.get('version') == dataset.version and lock.get('sha256') != digest:
            raise SystemExit('Refusing to relock a changed dataset under the same version. Bump the version first.')
    path.write_text(json.dumps({'name': dataset.name, 'version': dataset.version, 'sha256': digest}, indent=2) + '\n', encoding='utf-8')


def mask(goals):
    return ''.join('X' if goal['achieved'] else '.' for goal in goals)


def score_turn(case, label, response, previous_mask):
    """Return the checks for one turn. Label checks carry the turn's known issue."""
    reply = response['turn']['content']
    sources = response['turn']['sources']
    goals = response['goals']
    actual = mask(goals)
    checks = []

    def add(dimension, name, passed, expected, observed, labelled=True):
        checks.append({'dimension': dimension, 'check': name, 'passed': bool(passed), 'expected': expected,
                       'actual': observed, 'known_issue': label.known_issue if labelled else None})

    add('goal_tracking', 'goal state', actual == label.goals, label.goals, actual)
    for index, status in label.status.items():
        observed = goals[int(index)].get('answer_status')
        add('answer_status', f'goal {index} status', observed == status, status, observed)
    for text in label.reply_includes:
        add('grounding', f'reply includes {text!r}', text.casefold() in reply.casefold(), text, reply)
    for text in label.reply_excludes:
        add('grounding', f'reply excludes {text!r}', text.casefold() not in reply.casefold(), f'not {text}', reply)
    if label.cites is not None:
        add('grounding', f'cites {label.cites!r}', any(label.cites in source['text'] for source in sources),
            label.cites, [source['text'] for source in sources])
    if label.sources is not None:
        add('grounding', 'has sources' if label.sources else 'no sources', bool(sources) == label.sources,
            label.sources, len(sources))

    # Automatic checks apply to every turn and are never excused by a known issue.
    sourced = ' '.join(' '.join(source['text'].split()) for source in sources)
    for quote in QUOTE.findall(reply):
        add('grounding', 'quoted text appears in a cited source', ' '.join(quote.split()) in sourced,
            quote, [source['text'] for source in sources], labelled=False)
    foreign = [marker for language, markers in LANGUAGE_MARKERS.items() if language != case.language
               for marker in markers if marker in reply]
    add('language', f'reply stays in {case.language}', not foreign, case.language, foreign or case.language, labelled=False)
    reverted = [i for i, (before, now) in enumerate(zip(previous_mask, actual)) if before == 'X' and now == '.']
    add('memory', 'achieved goals stay achieved', not reverted, previous_mask, actual, labelled=False)
    for i, (before, now) in enumerate(zip(previous_mask, actual)):
        if before == '.' and now == 'X':
            evidence = goals[i].get('evidence')
            add('memory', f'goal {i} evidence is this learner turn', evidence == label.learner, label.learner, evidence, labelled=False)
    return checks, actual


def score_debrief(case, debrief, final_mask):
    learner_turns = {turn.learner for turn in case.turns}
    observed = mask(debrief['goals'])
    checks = [
        {'dimension': 'debrief', 'check': 'debrief goals match the last turn', 'passed': observed == final_mask,
         'expected': final_mask, 'actual': observed, 'known_issue': None},
        {'dimension': 'debrief', 'check': 'debrief goals match the labelled outcome', 'passed': observed == case.turns[-1].goals,
         'expected': case.turns[-1].goals, 'actual': observed, 'known_issue': None},
    ]
    for item in debrief.get('feedback', []):
        quote = item.get('quote', '')
        checks.append({'dimension': 'debrief', 'check': 'feedback quotes a learner turn verbatim', 'passed': quote in learner_turns,
                       'expected': 'one of the learner turns', 'actual': quote, 'known_issue': None})
    return checks


def run_case(client, case):
    response = client.post('/api/sessions', json={'text': case.source})
    response.raise_for_status()
    sid = response.json()['id']
    try:
        mission = client.post(f'/api/sessions/{sid}/mission', json={'scenario': case.scenario, 'language': case.language})
        mission.raise_for_status()
        goals = [goal['text'] for goal in mission.json()['goals']]
        if len(goals) != len(case.turns[0].goals):
            raise ValueError(f'{case.id}: mission has {len(goals)} goals, labels have {len(case.turns[0].goals)}')
        client.post(f'/api/sessions/{sid}/start', json={'goals': goals}).raise_for_status()
        state = '.' * len(goals)
        turns = []
        for label in case.turns:
            response = client.post(f'/api/sessions/{sid}/turn', json={'text': label.learner})
            response.raise_for_status()
            checks, state = score_turn(case, label, response.json(), state)
            turns.append({'learner': label.learner, 'reply': response.json()['turn']['content'], 'goals': state,
                          'known_issue': label.known_issue, 'checks': checks})
        debrief = client.post(f'/api/sessions/{sid}/finish')
        debrief.raise_for_status()
        return {'id': case.id, 'language': case.language, 'scenario': case.scenario, 'focus': case.focus,
                'goals': goals, 'turns': turns, 'debrief': score_debrief(case, debrief.json(), state)}
    finally:
        client.delete(f'/api/sessions/{sid}')


def summarize(results, dataset):
    def tally(checks):
        return {'passed': sum(c['passed'] for c in checks), 'total': len(checks)}

    gating, by_language = [], {}
    issues = {issue.id: {'summary': issue.summary, 'failing_turns': [], 'now_passing_turns': []} for issue in dataset.known_issues}
    for case in results:
        case_checks = []
        for turn in case['turns']:
            labelled = [c for c in turn['checks'] if c['known_issue']]
            if turn['known_issue']:
                where = f"{case['id']}: {turn['learner']}"
                bucket = 'failing_turns' if any(not c['passed'] for c in labelled) else 'now_passing_turns'
                issues[turn['known_issue']][bucket].append(where)
            case_checks += [c for c in turn['checks'] if not c['known_issue']]
        case_checks += case['debrief']
        gating += case_checks
        by_language.setdefault(case['language'], []).extend(case_checks)
    dimensions = {d: tally([c for c in gating if c['dimension'] == d]) for d in DIMENSIONS}
    failures = [c for c in gating if not c['passed']]
    stale = [i for i, item in issues.items() if item['now_passing_turns']]
    return {
        'cases': len(results), 'turns': sum(len(case['turns']) for case in results),
        'gating_checks': tally(gating), 'dimensions': dimensions,
        'languages': {language: tally(checks) for language, checks in sorted(by_language.items())},
        'known_issues': issues, 'gate_passed': not failures and not stale,
        'resolved_issues': {issue.id: {'summary': issue.summary, 'fixed': issue.fixed, 'regression_cases': issue.regression_cases}
                            for issue in dataset.resolved_issues},
        'gate_failures': len(failures), 'stale_known_issues': stale,
    }


def markdown(report):
    s = report['summary']
    lines = [f"### Multi-turn golden dataset: {report['dataset']['name']} v{report['dataset']['version']}", '',
             f"{s['cases']} conversations, {s['turns']} learner turns, {s['gating_checks']['passed']}/{s['gating_checks']['total']} gating checks passed. "
             f"Gate: **{'passed' if s['gate_passed'] else 'failed'}**.", '', '| Dimension | Passed |', '| --- | --- |']
    lines += [f"| {d.replace('_', ' ')} | {v['passed']}/{v['total']} |" for d, v in s['dimensions'].items()]
    lines += ['', '| Language | Passed |', '| --- | --- |'] + [f"| {k} | {v['passed']}/{v['total']} |" for k, v in s['languages'].items()]
    lines += ['', '**Known issues** (expected failures, tracked strictly):']
    for issue_id, item in s['known_issues'].items():
        passing, failing = len(item['now_passing_turns']), len(item['failing_turns'])
        state = (f'{passing} turn(s) now passing: promote those labels' + (f', {failing} still failing' if failing else '')
                 if passing else f'still failing in {failing} turn(s)')
        lines.append(f"- `{issue_id}`: {item['summary']} ({state})")
    if not s['known_issues']:
        lines.append('- None open.')
    if s.get('resolved_issues'):
        lines += ['', '**Resolved issues** (guarded by regression cases):']
        lines += [f"- `{issue_id}` fixed {item['fixed']}: {', '.join(item['regression_cases'])}" for issue_id, item in s['resolved_issues'].items()]
    return '\n'.join(lines) + '\n'


def configure_demo_environment():
    for key, value in {'API_PROXY_TOKEN': '', 'VECTOR_STORE': 'memory', 'REHEARSAL_AGENT_ENABLED': 'false',
                       'LANGSMITH_TRACING': 'false', 'LANGCHAIN_TRACING_V2': 'false',
                       'API_REQUESTS_PER_MINUTE': '100000', 'API_CLIENT_REQUESTS_PER_MINUTE': '100000'}.items():
        os.environ.setdefault(key, value)


def evaluate(dataset, digest):
    configure_demo_environment()
    sys.path.insert(0, str(ROOT))
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    with patch('backend.main.LIVE', False):
        from backend.main import app, sessions
        sessions.clear()
        with TestClient(app) as client:
            results = [run_case(client, case) for case in dataset.cases]
        sessions.clear()
    try:
        commit = os.getenv('GITHUB_SHA') or subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        commit = None
    return {'mode': 'demo', 'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'commit': commit or None,
            'dataset': {'name': dataset.name, 'version': dataset.version, 'sha256': digest, 'labelling': dataset.labelling},
            'summary': summarize(results, dataset), 'cases': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--output', default=str(ROOT / '.runtime' / 'conversation-eval.json'))
    parser.add_argument('--update-lock', action='store_true', help='Record the dataset hash after a version bump.')
    args = parser.parse_args(argv)
    dataset, digest = load_dataset()
    if args.update_lock:
        update_lock(dataset, digest)
        print(f'Locked {dataset.name} {dataset.version} ({digest[:12]})')
        return 0
    problem = check_lock(dataset, digest)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    report = evaluate(dataset, digest)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    summary = markdown(report)
    print(summary)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
            handle.write(summary)
    for case in report['cases']:
        for turn in case['turns']:
            for check in turn['checks']:
                if not check['passed'] and not check['known_issue']:
                    print(f"FAIL {case['id']} | {turn['learner']} | {check['check']}: expected {check['expected']!r}, got {check['actual']!r}", file=sys.stderr)
        for check in case['debrief']:
            if not check['passed']:
                print(f"FAIL {case['id']} | debrief | {check['check']}: expected {check['expected']!r}, got {check['actual']!r}", file=sys.stderr)
    for issue_id in report['summary']['stale_known_issues']:
        print(f'STALE known issue {issue_id}: its labelled turns now pass. Remove the known_issue reference and bump the dataset version.', file=sys.stderr)
    print(f'Report: {output}')
    return 0 if report['summary']['gate_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
