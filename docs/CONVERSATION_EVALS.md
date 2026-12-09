# Multi-turn golden dataset

`scripts/evaluate_conversations.py` replays complete learner conversations
through the real session API and scores every turn against labelled
expectations. It runs in deterministic demo mode with no provider calls, so it
is a CI regression gate rather than an occasional paid experiment.

It complements [the dialogue evaluation](DIALOGUE_EVALS.md): that one asks a
separate model to judge a single live next turn after a fixed history. This one
plays whole conversations from opening to debrief and needs no judge.

## What is scored

The [golden dataset](../evaluation/conversation-golden.json) holds 15
conversations (55 learner turns) in English, German and Spanish across the
apartment, interview and course scenarios. Each turn is labelled with the
expected goal state and, where relevant, answer status and reply content.

| Dimension | Checks |
| --- | --- |
| Goal tracking | Goal state after every turn matches the label, including turns that must not achieve anything (greetings, off-topic questions, negations). |
| Answer status | Each asked goal is `confirmed`, `unknown` or `not_applicable` as labelled. Missing facts must stay unknown. |
| Grounding | Expected facts appear, contradicting claims do not, the right passage is cited, and unknown answers carry no sources. Any quotation in a reply must appear verbatim in a cited source (automatic). |
| Memory | Achieved goals never revert in later turns, and each newly achieved goal's evidence is that turn's learner message (automatic). |
| Language | Partner replies stay in the conversation language (automatic). |
| Debrief | The debrief outcome matches the last turn and the labelled outcome, and feedback quotes learner turns verbatim. |

Automatic checks run on every turn whether or not a label asks for them.

## Known issues

Labels describe intended behaviour, not current output. When the app gets a
turn wrong, the turn references a known issue instead of being relabelled.
Known issues are strict expected failures:

- they are reported in the summary but do not fail CI;
- automatic checks on those turns still gate;
- if every labelled check on a known-issue turn starts passing, the run fails
  so the label is promoted to a normal gating expectation.

Fixed issues move to `resolved_issues` in the dataset, with the date and the
regression cases that guard them. Their turns become normal gating checks.

## Defects found and fixed

Version 1.0.0 found three defects in demo mode. Fixing them and adding
regression cases for version 1.1.0 surfaced two more causes, so four defects
were fixed on 9 December 2026:

| Issue | What went wrong | Fix |
| --- | --- | --- |
| `negation-marks-goal` (English, Spanish) | "I don't want to ask about the rent yet" marked the rent goal achieved and the partner answered it. | A clause in which the learner declines to ask is removed before intent detection; the rest of the turn still counts. |
| `german-rent-retrieval` (German) | Miete and availability questions were answered as unknown although the source stated them. | Compound rent words (Monatsmiete, Kaltmiete…) and "ab … frei / bezugsfrei" are recognised, and German ordinal dates ("ab 1. März") no longer split a sentence in two. |
| `start-date-wrong-sentence` (English, German) | Asking when a course starts quoted the class days instead of the start date. | Start-date questions look for the start sentence instead of weekly class times. |
| `spanish-start-date-intent` (Spanish) | "¿Cuándo empieza el curso?" did not count as asking about the schedule, unlike when/wann questions. Found by a new regression case. | Spanish course patterns recognise cuándo/empieza/comienza. |

[`backend/test_demo_regressions.py`](../backend/test_demo_regressions.py) adds
unit tests for each fix, including guards against over-matching: "I don't want
to pay too much rent, how much is it?" is still a rent question, and German
landlord words are not rent.

## Dataset management

- Every field is schema-validated, case IDs are unique, every turn labels the
  same number of goals, and each known issue is declared and referenced.
- [`conversation-golden.lock.json`](../evaluation/conversation-golden.lock.json)
  records the dataset version and SHA-256. A changed dataset with an unchanged
  version fails the run. Bump the version, then relock:

```bash
python scripts/evaluate_conversations.py --update-lock
```

Relocking a changed dataset under the same version is refused.

## Run

```bash
python scripts/evaluate_conversations.py --output .runtime/conversation-eval.json
python -m unittest backend.test_conversation_eval -v
```

CI runs both on every push and pull request, uploads the JSON report and writes
the summary table to the job summary. The process exits nonzero when a gating
check fails, a known issue starts passing, or the dataset lock does not match.

The unit tests feed the scorer correct and broken turns, check that known issues
cannot excuse automatic checks, and verify the version lock. As a mutation
check, disabling goal detection in the app made the gate fail with 106 failures (version 1.0.0).

## Limits

- Labels were written by the author; there has been no independent review.
- Demo mode uses deterministic intent patterns and scripted replies. These
  results show that the conversation state, goal tracking, citations and
  debrief behave as labelled. They do not measure live model reply quality,
  which needs `scripts/evaluate_dialogue.py` and human review.
- 15 conversations is a small regression set, not a benchmark. Add reviewed
  failures from real use (rewritten as fictional cases) as they are found.
