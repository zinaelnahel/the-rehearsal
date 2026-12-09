# Multi-turn golden dataset

`scripts/evaluate_conversations.py` replays complete learner conversations
through the real session API and scores every turn against labelled
expectations. It runs in deterministic demo mode with no provider calls, so it
is a CI regression gate rather than an occasional paid experiment.

It complements [the dialogue evaluation](DIALOGUE_EVALS.md): that one asks a
separate model to judge a single live next turn after a fixed history. This one
plays whole conversations from opening to debrief and needs no judge.

## What is scored

The [golden dataset](../evaluation/conversation-golden.json) holds 12
conversations (48 learner turns) in English, German and Spanish across the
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

The first version found three defects in demo mode:

| Known issue | Languages |
| --- | --- |
| `negation-marks-goal`: "I don't want to ask about the rent yet" marks the rent goal achieved and the partner answers it. | English, Spanish |
| `german-rent-retrieval`: questions about Miete and availability are answered as unknown although the source states them. | German |
| `start-date-wrong-sentence`: asking when a course starts quotes the class days instead of the start date. | English, German |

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
check, disabling goal detection in the app makes the gate fail with 106 failures.

## Limits

- Labels were written by the author; there has been no independent review.
- Demo mode uses deterministic intent patterns and scripted replies. These
  results show that the conversation state, goal tracking, citations and
  debrief behave as labelled. They do not measure live model reply quality,
  which needs `scripts/evaluate_dialogue.py` and human review.
- 12 conversations is a small regression set, not a benchmark. Add reviewed
  failures from real use (rewritten as fictional cases) as they are found.
