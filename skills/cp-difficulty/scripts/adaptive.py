"""Bounded scheduling and inline ratings, reusing the supervised completion gate."""
from copy import deepcopy
import json
import unicodedata

from protocol import BASE, BOOL, DIMENSIONS, SHORT, SHORT_REQUIRED, array, digest, enum, obj, validate
from difficulty_scale import BANDS, LEVELS, level_label
import supervision as s

REVISION = 9
CORE_KEYS = ('level', 'label', 'reason', 'profile', 'cumulative_burden', 'capability_limits', 'uncertainties')
CORE_RATING = obj({key: deepcopy(s.GRADE['properties'][key]) for key in CORE_KEYS})
CORE_RATING['properties'].update(level={'type': 'number', 'enum': list(LEVELS)},
                                 label=SHORT, cumulative_burden=SHORT, capability_limits=SHORT,
                                 uncertainties=array(SHORT_REQUIRED, 0, 8))
DRAFT_RATING = deepcopy(CORE_RATING)
DRAFT_RATING['properties'].update(ready=BOOL, level={'type': 'number', 'enum': [0, *LEVELS]},
    label=SHORT, reason=SHORT, cumulative_burden=SHORT, capability_limits=SHORT,
    uncertainties=array(SHORT_REQUIRED, 0, 8))
DRAFT_RATING['properties']['profile'].update(minItems=0)
DRAFT_RATING['required'].append('ready')
ATTEMPT = deepcopy(s.ATTEMPT)
ATTEMPT['properties']['provisional_rating'] = DRAFT_RATING
ATTEMPT['required'].append('provisional_rating')
REVIEW = deepcopy(s.REVIEW)
REVIEW['properties'].update(action=enum(['verified', 'continue', 'challenge', 'hint', 'stop']),
    feedback=SHORT, rating_check=deepcopy(s.RATING_CHECK),
    rating_response=obj({'position': enum(['accept', 'propose', 'unavailable']),
        'proposal': DRAFT_RATING, 'rationale': SHORT_REQUIRED}))
REVIEW['required'] += ['action', 'feedback', 'rating_check', 'rating_response']


def total_call_limit(config):
    return config.get('max_total_calls', 0) or 2 * config['max_rounds'] + 1


def progress_only(student):
    return {key: student[key] for key in s.ATTEMPT['properties']}


def validate_attempt(student, ledger, assistance, number, rounds=()):
    validate(student, ATTEMPT)
    s.validate_attempt(progress_only(student), ledger, assistance, number)
    if rating_only(rounds) and (student['claims'] or student['review_responses']
            or student['solution'] != rounds[-1]['student']['solution'] or student['needs_hint']):
        raise ValueError('Rating discussion must retain the verified solution without new exploration')
    return student


def rating_only(rounds):
    return bool(rounds and rounds[-1]['verification']['status'] == 'verified')


def score_key(grade):
    return grade['level'], sorted((row['dimension'], row['score']) for row in grade['profile'])


def student_rating(student, rounds, ledger, coding):
    for value in [student, *(step['student'] for step in reversed(rounds))]:
        grade = available_rating(value['provisional_rating'], ledger, coding)
        if grade:
            return grade
    return None


def rating_agreement(student, teacher, ledger, coding, rounds=()):
    proposed = available_rating(teacher['rating_response']['proposal'], ledger, coding)
    original = student_rating(student, rounds, ledger, coding)
    position = teacher['rating_response']['position']
    if position == 'unavailable':
        return 'unavailable', None
    if position == 'accept':
        if not original or not proposed or score_key(original) != score_key(proposed):
            raise ValueError('Teacher acceptance must match Student level and every axis score')
        return 'agreed', proposed
    return 'pending' if proposed else 'unavailable', proposed


def core_rating(value, ledger, coding):
    grade = {key: value[key] for key in CORE_KEYS}
    validate(grade, CORE_RATING)
    grade['label'] = level_label(grade['level'])
    if sorted(row['dimension'] for row in grade['profile']) != sorted(DIMENSIONS):
        raise ValueError('Rating must cover K/T/R/C exactly once')
    return grade


def rating_issues(grade, ledger, coding):
    issues = []
    for row in grade['profile']:
        if not set(row['evidence_claim_ids']) <= set(ledger):
            issues.append('评分引用了未记录的断言。')
        if row['dimension'] == 'C' and not coding['available'] and row['score']:
            issues.append('缺少标准实现时C应保留未知状态。')
    return list(dict.fromkeys(issues))


def available_rating(value, ledger, coding):
    try:
        return core_rating(value, ledger, coding)
    except (ValueError, KeyError):
        return None


def compact_ledger(ledger):
    return {key: {'claim': row['claim'], 'status': row['status'],
        'effective_assistance_ids': row['effective_assistance_ids'],
        'first_verdict': row['checks'][0]['verdict'] if row['checks'] else 'incomplete',
        'last_check': row['checks'][-1] if row['checks'] else {}}
        for key, row in ledger.items()}


def canonical(text):
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def claim_key(claim, claims, memo=None):
    memo = {} if memo is None else memo
    key = claim['id']
    if key not in memo:
        memo[key] = digest({'kind': claim['kind'], 'text': canonical(claim['text']),
            'evidence': canonical(claim['evidence']),
            'premises': sorted(claim_key(claims[parent], claims, memo) for parent in claim['depends_on'])})
    return memo[key]


def candidate_key(student, ledger):
    if student['solution']['state'] != 'candidate':
        return ''
    claims = {key: row['claim'] for key, row in ledger.items()}
    claims.update({row['id']: row for row in student['claims']})
    memo = {}
    return digest([claim_key(claims[key], claims, memo) if key else '' for key in s.candidate_ids(student['solution'])])


def transition(student, teacher, ledger, assistance, rounds, number, can_continue, max_hints=2):
    validate(teacher, REVIEW)
    rating_agreement(student, teacher, ledger, {}, rounds)
    review = {key: deepcopy(teacher[key]) for key in s.REVIEW['properties']}
    notes = []
    current_key = candidate_key(student, ledger)
    prior_disputes = {canonical(row['reason']) for step in rounds for row in step['student']['review_responses']
                      if row['position'] == 'dispute'}
    new_dispute = any(row['position'] == 'dispute' and canonical(row['reason']) not in prior_disputes
                      for row in student['review_responses'])
    retracted = any(check['dispute_resolution'] == 'retracted' for check in teacher['claim_checks'])
    reused = bool(rounds and current_key and current_key == rounds[-1]['progress']['candidate_key']
                  and not new_dispute and not retracted)
    reused_verified = reused and rating_only(rounds)
    if reused:
        review['candidate_check'] = deepcopy(rounds[-1]['effective_teacher']['candidate_check'])
        claims = {key: row['claim'] for key, row in ledger.items()}
        claims.update({row['id']: row for row in student['claims']})
        previous = {claim_key(row['claim'], claims): row for row in ledger.values()
                    if row['status'] in ('incorrect', 'incomplete', 'blocked', 'disputed')}
        for check in review['claim_checks']:
            parent = s.parent_claim(check['claim_id'], claims)
            row = previous.get(claim_key(claims[parent], claims))
            if row and check['verdict'] == 'correct':
                old = row['checks'][-1]
                check.update(verdict='incorrect' if row['status'] == 'incorrect' else 'incomplete',
                    reason=old['reason'], counterexample=deepcopy(old['counterexample']),
                    information_disclosed=old['information_disclosed'] or old['reason'])
        pending = s.pending_ledger(ledger, progress_only(student), number)
        bad = {key for key, row in pending.items() if row['status'] != 'correct'}
        checked_parents = {}
        for check in review['claim_checks']:
            checked_parents.setdefault(s.parent_claim(check['claim_id'], pending), []).append(check['verdict'])
        for key, verdicts in checked_parents.items():
            if set(verdicts) == {'correct'}:
                bad.discard(key)
            else:
                bad.add(key)
        affected = set(review['affected_claim_ids'])
        for _ in pending:
            newly_blocked = {key for key, row in pending.items() if key not in bad
                             and any(parent in bad for parent in row['claim']['depends_on'])}
            if not newly_blocked:
                break
            affected.update(newly_blocked)
            bad.update(newly_blocked)
        review['affected_claim_ids'] = sorted(affected)
        notes.append('Unchanged candidate retains its prior verification.')
    hint = review['hint']
    old_hints = [row for row in assistance if row['kind'] == 'hint']
    repeated_hint = bool(hint['message'] and any(
        canonical(hint['message']) == canonical(row['text'])
        or canonical(hint['information_disclosed'] or hint['message']) == canonical(row['information_disclosed'])
        for row in old_hints))
    hint_allowed = can_continue and not reused_verified and len(old_hints) < max_hints and teacher['action'] == 'hint'
    if hint['message'] and (not hint_allowed or repeated_hint):
        notes.append('Hint withheld because its budget, action or novelty did not permit release.')
        review['hint'] = {'message': '', 'information_disclosed': '', 'strength': 0}
    if student['solution']['state'] == 'candidate':
        review['step_status'] = 'candidate_complete'
    checked, released, verification = s.apply_review(review, progress_only(student), ledger, number,
                                                    hint_allowed and not repeated_hint)
    known = {key: row['claim'] for key, row in checked.items()}
    previous_keys = {claim_key(row['claim'], known) for row in ledger.values()}
    new_facts = [key for key, row in checked.items() if row['status'] == 'correct'
                 and (key not in ledger or ledger[key]['status'] != 'correct')]
    genuinely_new = [key for key in new_facts if claim_key(checked[key]['claim'], known) not in previous_keys]
    changed = bool(genuinely_new or current_key and not reused
                   or any(key in ledger and ledger[key]['status'] != 'correct' for key in new_facts))
    stalled = 0 if changed else (rounds[-1]['progress']['stalled_rounds'] if rounds else 0) + 1
    action = teacher['action']
    if verification['status'] == 'verified':
        action = 'verified'
    elif not can_continue:
        action = 'stop'
    elif action == 'verified':
        action = 'challenge'
        notes.append('Requested verified action was denied by the shared completion gate.')
    elif action == 'hint' and not any(row['kind'] == 'hint' for row in released):
        action = 'challenge' if changed else 'stop'
    elif action == 'continue' and not changed:
        action = 'stop' if stalled >= 2 else 'challenge'
    elif action == 'stop' and review['candidate_check']['counterexample_search']['outcome'] == 'found':
        action = 'challenge'
    if reused and action == 'continue':
        action = 'challenge' if stalled < 2 else 'stop'
    return checked, released, verification, review, {
        'action': action, 'requested_action': teacher['action'], 'new_verified_facts': genuinely_new,
        'candidate_key': current_key, 'candidate_check_reused': reused, 'meaningful_progress': changed,
        'stalled_rounds': stalled, 'repeated_hint_blocked': repeated_hint, 'notes': notes}


ANCHOR_GUIDANCE = '''Use difficulty_anchors only as grading comparisons. Ignore an anchor
if you recognize the target as that problem or a direct variant. Compare the target's easiest
supported route with a nearby anchor, and explain the concrete difference in discovery, reasoning,
or implementation in the rating rationale. Account for clues already present in the statement
and samples. A short proof that justifies an obvious move is part of the same observation.
Judge the reasoning burden from what the contestant must establish. Treat the anchor cases as
grading evidence only, and keep target hints within the established feedback rules.'''


STUDENT = s.INSTRUCTIONS['student'] + '''
Also maintain provisional_rating from the observed trajectory. Use the existing K/T/R/C six-band
scores and CPscore color rubric. Give an adjacent half grade only when the stated contestant
backgrounds make both neighboring bands defensible. Support both sides with full-route evidence. ready=true when the required
rating fields are present. If a field genuinely cannot be supplied, use ready=false with level 0
and explain the gap. Prefer a concise complete provisional rating even when unsolved.
Do not repeat the statement, old claims or a full retrospective. Use confirmed facts, original
obstacles, failure history and actual assistance in the compact context. Aim for 1400 visible tokens.
Discuss the rating with Teacher. The latest public rating_response gives Teacher's proposal and
evidence. Explain acceptance or disagreement in provisional_rating.reason and revise when warranted.
In rating_only mode, submit no claims, review_responses, new approaches or hint requests. Keep the
previous verified solution IDs unchanged. Only discuss the grade using the frozen experience.
'''
TEACHER = s.INSTRUCTIONS['teacher'].replace('No difficulty grade.', '') + '''
In THIS SAME response check the provisional rating's factual basis and choose action verified,
continue, challenge, hint or stop. verified requires the shared complete-candidate gate. continue
requires a concrete independent next direction. challenge identifies a specific error or missing
proof/cost argument. hint is only for a genuine obstacle and carries one novel minimal cue.
Stop once verified or when exploration has little value. You need not use all rounds.
Student_view is exactly what Student received. Your private problem contains editorial and code
which Student has NEVER seen. Do not flag the absence of those private materials as a Student error.
Discuss K/T/R/C and the CPscore color level using the observed trajectory and unchanged rubric.
Check the neighboring anchor before accepting Student's level. For a half grade, check both
defensible contestant backgrounds and the boundary evidence.
Return rating_response with your complete proposal and a brief evidence-based rationale. Use accept
only when your level AND every axis score equal Student's proposal. Otherwise use propose and explain
the disagreement. If rating fields are unavailable, use unavailable. Agreement requires both parties.
Never infer consent from silence or erase Student's original grade. rating_check covers the factual
basis of your proposed joint conclusion, including independent failures, hints and alternative routes.
The rating_response is public. Use only Student-known claims, actual obstacles and numeric C metrics.
Keep new algorithm information within the targeted corrections or the single permitted hint.
In rating_only mode, reuse the controller's verified candidate check, with no new exploration or hint.
Discuss only the grade. A verified solution and a pending rating are separate states.
For an unchanged unresolved candidate, retain the prior verdict and focus on new corrections.
Compare hints by information content, including earlier weak hints. Do not rephrase an ineffective
cue as a new hint. Use a stronger clue when useful and permitted, or stop.
Keep each check and criterion to one short sentence. No full solution reconstruction or final essay.
'''


def prompt(task, context, rubric):
    instructions = STUDENT if task == 'student' else TEACHER if task == 'teacher' else s.INSTRUCTIONS['rate']
    if task == 'supplement':
        instructions = '''Exploration has ended and Student's required rating fields are missing.
Teacher's public rating proposal and rationale are available. Supply a complete K/T/R/C and CPscore
rating using the frozen evidence. Matching Teacher's level and every axis explicitly accepts that
proposal. Otherwise explain your disagreement. Do no new solving or retrospective essay. Preserve
initial failures, corrections, actual hints and their limits. No score formula.'''
    anchors = '\n'.join(f"{band['level']} {band['symbol']}档 · {band['anchor']}" for band in BANDS.values())
    return (BASE + '\n' + instructions + '\n' + ANCHOR_GUIDANCE + '\n' + rubric + '\n\n' + anchors
            + '\n\n' + json.dumps(context, ensure_ascii=False, indent=2))
