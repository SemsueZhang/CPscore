"""Claim-level checks and candidate gates for the bounded supervised protocol."""
from copy import deepcopy
import json

from protocol import (BASE, BOOL, DIMENSIONS, LABELS, SHORT, SHORT_REQUIRED, array,
                      enum, obj, validate)

REVISION = 5
IDS = array(SHORT_REQUIRED, 0, 32)
KINDS = ['observation', 'algorithm', 'proof', 'time_complexity', 'space_complexity']
CLAIM = obj({'id': SHORT_REQUIRED, 'kind': enum(KINDS), 'text': SHORT_REQUIRED,
             'evidence': SHORT_REQUIRED, 'depends_on': IDS, 'assistance_ids': IDS})
CANDIDATE = obj({'state': enum(['exploring', 'candidate']), 'algorithm_id': SHORT,
                 'proof_ids': IDS, 'time_id': SHORT, 'space_id': SHORT})
ATTEMPT = obj({'current_goal': SHORT_REQUIRED,
    'attempted_approaches': array(obj({'method': SHORT_REQUIRED, 'result': SHORT_REQUIRED}), 0, 4),
    'claims': array(CLAIM, 0, 8),
    'review_responses': array(obj({'claim_id': SHORT_REQUIRED, 'position': enum(['accept', 'dispute']),
        'reason': SHORT_REQUIRED}), 0, 24),
    'solution': CANDIDATE,
    'unresolved_obstacles': array(obj({'dimension': enum(DIMENSIONS), 'description': SHORT_REQUIRED}), 0, 8),
    'needs_hint': BOOL, 'progress_after_assistance': SHORT})
COUNTEREXAMPLE = obj({'input': SHORT, 'student_outcome': SHORT, 'actual_outcome': SHORT,
                     'justification': SHORT, 'method': enum(['none', 'analytical', 'unverified'])})
CHECK = obj({'claim_id': SHORT_REQUIRED, 'verdict': enum(['correct', 'incorrect', 'incomplete']),
    'reason': SHORT_REQUIRED, 'counterexample': COUNTEREXAMPLE, 'information_disclosed': SHORT,
    'dispute_resolution': enum(['none', 'retracted', 'upheld', 'unresolved'])})
CRITERION = obj({'status': enum(['passed', 'failed', 'unknown']), 'evidence': SHORT_REQUIRED})
VERIFICATION = obj({'status': enum(['not_candidate', 'verified', 'rejected', 'unverified']),
    'completeness': CRITERION, 'correctness': CRITERION,
    'time_complexity': CRITERION, 'space_complexity': CRITERION,
    'counterexample_search': obj({'attempted': BOOL, 'targets': SHORT,
        'outcome': enum(['none_found', 'found', 'inconclusive']), 'example': COUNTEREXAMPLE}),
    'student_supplied_complete': BOOL})
REVIEW = obj({'step_status': enum(['correct', 'incorrect', 'incomplete', 'stalled', 'candidate_complete']),
    'claim_checks': array(CHECK, 0, 32), 'affected_claim_ids': IDS,
    'candidate_check': VERIFICATION,
    'hint': obj({'message': SHORT, 'information_disclosed': SHORT,
        'strength': {'type': 'integer', 'minimum': 0, 'maximum': 3}})})
GRADE = obj({'level': {'type': 'integer', 'minimum': 1, 'maximum': 8}, 'label': enum(LABELS),
    'reason': SHORT_REQUIRED,
    'profile': array(obj({'dimension': enum(DIMENSIONS),
        'score': {'type': 'integer', 'minimum': 0, 'maximum': 6},
        'explanation': SHORT_REQUIRED, 'evidence_claim_ids': IDS}), 4, 4),
    'step_assessments': array(obj({'claim_id': SHORT_REQUIRED,
        'status': enum(['correct', 'incorrect', 'incomplete', 'blocked', 'disputed']),
        'origin': enum(['independent', 'assisted']), 'explanation': SHORT_REQUIRED}), 0, 1000),
    'assistance_effects': array(obj({'assistance_id': SHORT_REQUIRED,
        'information_received': SHORT_REQUIRED, 'effect_on_difficulty': SHORT_REQUIRED}), 0, 1000),
    'independent_obstacles': array(SHORT_REQUIRED, 0, 8), 'cumulative_burden': SHORT_REQUIRED,
    'capability_limits': SHORT_REQUIRED, 'uncertainties': array(SHORT_REQUIRED, 1, 8)})
RATING_CHECK = obj({'consistent': BOOL, 'issues': array(SHORT_REQUIRED, 0, 12),
                    'confidence': enum(['high', 'medium', 'low']), 'comments': SHORT_REQUIRED})


def candidate_ids(solution):
    return [solution['algorithm_id'], *solution['proof_ids'], solution['time_id'], solution['space_id']]


def parent_claim(check_id, ledger):
    if check_id in ledger:
        return check_id
    parents = [key for key in ledger if check_id.startswith(key + '.')]
    if not parents:
        raise ValueError('Check references an unknown Student claim')
    return max(parents, key=len)


def validate_attempt(value, ledger, assistance, number):
    validate(value, ATTEMPT)
    new = {claim['id']: claim for claim in value['claims']}
    if len(new) != len(value['claims']) or set(new) & set(ledger):
        raise ValueError('Claim IDs must be unique and immutable')
    known = {**{key: row['claim'] for key, row in ledger.items()}, **new}
    allowed_assistance = {row['id'] for row in assistance}
    active, done = set(), set()

    def visit(key):
        if key in active or key not in known:
            raise ValueError('Unknown or cyclic claim dependency')
        if key in done:
            return
        active.add(key)
        for parent in known[key]['depends_on']:
            visit(parent)
        active.remove(key)
        done.add(key)

    for key, claim in new.items():
        if not set(claim['assistance_ids']) <= allowed_assistance:
            raise ValueError('Claim cites unreleased assistance')
        visit(key)
    responses = value['review_responses']
    if (len({row['claim_id'] for row in responses}) != len(responses)
            or any(row['claim_id'] not in ledger and row['claim_id'] not in {
                check['claim_id'] for record in ledger.values() for check in record['checks']} for row in responses)):
        raise ValueError('Review response must address a prior claim exactly once')
    solution = value['solution']
    if any(key and key not in known for key in candidate_ids(solution)):
        raise ValueError('Candidate cannot cite nonexistent Student evidence')
    return value


def pending_ledger(ledger, student, number):
    result = deepcopy(ledger)
    for claim in student['claims']:
        result[claim['id']] = {'claim': deepcopy(claim), 'round': number,
            'status': 'incomplete', 'disputed': False, 'checks': []}
    def provenance(key):
        row = result[key]
        if 'effective_assistance_ids' in row:
            return row['effective_assistance_ids']
        inherited = set(row['claim']['assistance_ids'])
        for parent in row['claim']['depends_on']:
            inherited.update(provenance(parent))
        row['effective_assistance_ids'] = sorted(inherited)
        return inherited
    for claim in student['claims']:
        provenance(claim['id'])
    for response in student['review_responses']:
        row = result[parent_claim(response['claim_id'], result)]
        was_disputed = row['disputed']
        row['disputed'] = response['position'] == 'dispute'
        if row['disputed']:
            row['status'] = 'disputed'
        elif was_disputed and row['checks']:
            row['status'] = row['checks'][-1]['verdict']
            last = row['checks'][-1]
            if last['verdict'] == 'incorrect' and last['counterexample']['method'] == 'unverified':
                row['status'] = 'incomplete'
    return result


def apply_review(value, student, ledger, number, hint_allowed, *, allow_verified_hint=False):
    validate(value, REVIEW)
    result = pending_ledger(ledger, student, number)
    checks = {row['claim_id']: row for row in value['claim_checks']}
    required = {row['id'] for row in student['claims']} | {
        parent_claim(row['claim_id'], result) for row in student['review_responses'] if row['position'] == 'dispute'}
    grouped = {}
    for key, check in checks.items():
        grouped.setdefault(parent_claim(key, result), []).append(check)
    if len(checks) != len(value['claim_checks']) or not required <= set(grouped):
        raise ValueError('Teacher must check every new claim and every challenged prior check')
    assistance = []
    for key, group in grouped.items():
        verdicts = {'incomplete' if check['verdict'] == 'incorrect'
                    and check['counterexample']['method'] == 'unverified' else check['verdict'] for check in group}
        verdict = 'incorrect' if 'incorrect' in verdicts else 'incomplete' if 'incomplete' in verdicts else 'correct'
        retracted = any(check['dispute_resolution'] == 'retracted' for check in group)
        row = result[key]
        if key in ledger and ledger[key]['status'] != 'correct' and verdict == 'correct' and not retracted:
            prior_corrections = [f"C{old['round']}_{old['claim_id']}" for old in ledger[key]['checks']
                                 if old['verdict'] != 'correct']
            row['effective_assistance_ids'] = sorted(set(row['effective_assistance_ids']) | set(prior_corrections))
        if row['disputed'] and retracted and verdict == 'correct':
            row['disputed'] = False
        row['status'] = 'disputed' if row['disputed'] else verdict
        for check in group:
            example = check['counterexample']
            if example['method'] == 'analytical' and not all(example[field].strip() for field in
                    ('input', 'student_outcome', 'actual_outcome', 'justification')):
                raise ValueError('Counterexample needs concrete input, both outcomes and verification evidence')
            disclosed = check['information_disclosed']
            if not disclosed.strip() and (check['verdict'] != 'correct' or check['dispute_resolution'] != 'none'):
                disclosed = check['reason']
            row['checks'].append({'round': number, **deepcopy(check)})
            if disclosed.strip():
                kind = 'confirmation' if check['verdict'] == 'correct' and check['dispute_resolution'] == 'none' else 'correction'
                assistance.append({'id': f"C{number}_{check['claim_id']}", 'kind': kind, 'round': number,
                    'claim_id': key, 'text': check['reason'], 'counterexample': deepcopy(example),
                    'information_disclosed': disclosed})
    invalidated = set()
    changed = True
    while changed:
        changed = False
        for key, row in result.items():
            if row['status'] == 'correct' and any(result[parent]['status'] != 'correct'
                                                 for parent in row['claim']['depends_on']):
                row['status'] = 'blocked'
                invalidated.add(key)
                changed = True
    affected = {parent_claim(key, result) for key in value['affected_claim_ids']}
    if not invalidated <= affected:
        raise ValueError('Teacher must identify dependency conclusions affected by invalid premises')
    # A previously blocked claim requires an explicit fresh check before confirmation.
    for key, row in ledger.items():
        if row['status'] == 'blocked' and key not in grouped:
            result[key]['status'] = 'blocked'
    # Reconfirmed premises can acquire correction provenance during this check.
    # Carry that provenance into descendants without rewriting their original claims.
    propagated = set()
    def propagate(key):
        row = result[key]
        if key in propagated:
            return row['effective_assistance_ids']
        inherited = set(row['effective_assistance_ids'])
        for parent in row['claim']['depends_on']:
            inherited.update(propagate(parent))
        row['effective_assistance_ids'] = sorted(inherited)
        propagated.add(key)
        return inherited
    for key in result:
        propagate(key)
    verification = verify_candidate(student['solution'], result, value['candidate_check'])
    candidate = student['solution']['state'] == 'candidate'
    if not candidate and value['step_status'] == 'candidate_complete':
        raise ValueError('Candidate progress requires a Student candidate')
    if candidate and value['candidate_check']['status'] == 'not_candidate':
        raise ValueError('Every Student candidate must undergo the final candidate-check gate')
    if verification['status'] == 'verified' and value['step_status'] != 'candidate_complete':
        raise ValueError('Verified completion contradicts the Teacher step status')
    if not candidate and not student['claims'] and not student['review_responses'] and value['step_status'] != 'stalled':
        raise ValueError('An empty progress step must be marked stalled')
    if not candidate and student['claims']:
        statuses = {result[row['id']]['status'] for row in student['claims']}
        expected = 'incorrect' if 'incorrect' in statuses else 'correct' if statuses == {'correct'} else 'incomplete'
        if value['step_status'] != expected:
            raise ValueError('Step status contradicts the per-claim checks')
    hint = value['hint']
    if hint['message']:
        if (not hint_allowed or not hint['strength']
                or verification['status'] == 'verified' and not allow_verified_hint):
            raise ValueError('Hint requires remaining exploration, disclosure and budget')
        assistance.append({'id': f'H{number}', 'kind': 'hint', 'round': number,
            'text': hint['message'], 'strength': hint['strength'],
            'information_disclosed': hint['information_disclosed'] or hint['message']})
    elif hint['strength']:
        raise ValueError('An absent hint must have zero strength')
    if candidate and verification['status'] != 'verified':
        failed = [value['candidate_check'][key]['evidence'] for key in
                  ('completeness', 'correctness', 'time_complexity', 'space_complexity')
                  if value['candidate_check'][key]['status'] != 'passed']
        search = value['candidate_check']['counterexample_search']
        disclosed = ' '.join(failed + verification['reasons'])
        if search['example']['method'] != 'none':
            disclosed += ' ' + search['example']['justification']
        assistance.append({'id': f'C{number}_candidate', 'kind': 'candidate_check', 'round': number,
            'text': disclosed or 'Candidate remains unverified under the completion gate.',
            'counterexample': deepcopy(search['example']),
            'information_disclosed': disclosed or 'Completion has not been established.'})
    return result, assistance, verification


def verify_candidate(solution, ledger, check):
    if solution['state'] != 'candidate':
        if check['status'] != 'not_candidate':
            raise ValueError('Final verification requires a Student-supplied candidate')
        return {'status': 'not_candidate', 'reasons': []}
    criteria = ('completeness', 'correctness', 'time_complexity', 'space_complexity')
    reasons = [key for key in criteria if check[key]['status'] != 'passed']
    for key, kind in [('algorithm_id', 'algorithm'), ('time_id', 'time_complexity'), ('space_id', 'space_complexity')]:
        claim = ledger.get(solution[key], {}).get('claim', {})
        if claim.get('kind') != kind:
            reasons.append('Missing Student ' + kind + ' artifact')
    proof_kinds = {ledger[key]['claim']['kind'] for key in solution['proof_ids']}
    if 'proof' not in proof_kinds or not proof_kinds <= {'proof', 'observation'}:
        reasons.append('Missing Student proof artifact')
    if not check['student_supplied_complete']:
        reasons.append('Student-supplied route has missing steps')
    if any(not key or ledger[key]['status'] != 'correct' for key in candidate_ids(solution)):
        reasons.append('Candidate references unconfirmed, incorrect or disputed claims')
    search = check['counterexample_search']
    if search['outcome'] == 'found' and (search['example']['method'] == 'none' or not all(
            search['example'][key].strip() for key in ('input', 'student_outcome', 'actual_outcome', 'justification'))):
        raise ValueError('Candidate counterexample must state concrete input and both outcomes')
    if not search['attempted'] or not search['targets'].strip() or search['outcome'] != 'none_found':
        reasons.append('Counterexample challenge incomplete or adverse')
    if check['status'] != 'verified':
        reasons.append('Teacher has not verified the route')
    status = 'verified' if not reasons else 'unverified'
    if check['status'] == 'rejected' or search['outcome'] == 'found' and search['example']['method'] == 'analytical':
        status = 'rejected'
    return {'status': status, 'reasons': reasons}


def validate_grade(value, ledger, assistance, initial_obstacles, coding):
    validate(value, grade_schema(ledger, assistance))
    if value['label'] != LABELS[value['level'] - 1]:
        raise ValueError('Student grade level/label mismatch')
    if sorted(row['dimension'] for row in value['profile']) != sorted(DIMENSIONS):
        raise ValueError('Rating must cover K/T/R/C exactly once')
    for row in value['profile']:
        if not set(row['evidence_claim_ids']) <= set(ledger):
            raise ValueError('Rating cites unseen evidence')
        if row['dimension'] == 'C' and not coding['available'] and row['score']:
            raise ValueError('Missing reference implementation requires unknown C')
    steps = {row['claim_id']: row for row in value['step_assessments']}
    if len(steps) != len(value['step_assessments']) or set(steps) != set(ledger):
        raise ValueError('Rating must account for every frozen claim')
    for key, row in ledger.items():
        expected = 'assisted' if row['effective_assistance_ids'] else 'independent'
        if steps[key]['status'] != row['status'] or steps[key]['origin'] != expected:
            raise ValueError('Rating changed claim status or assistance provenance')
    effects = [row['assistance_id'] for row in value['assistance_effects']]
    if len(set(effects)) != len(effects) or set(effects) != {row['id'] for row in assistance}:
        raise ValueError('Rating must account for every correction and hint')
    if not set(initial_obstacles) <= set(value['independent_obstacles']):
        raise ValueError('Rating omitted a frozen independent obstacle')
    return value


def grade_schema(ledger, assistance):
    schema = deepcopy(GRADE)
    for name, key, ids in [('step_assessments', 'claim_id', list(ledger)),
                           ('assistance_effects', 'assistance_id', [row['id'] for row in assistance])]:
        field = schema['properties'][name]
        field.update(minItems=len(ids), maxItems=len(ids))
        if ids:
            fields = field['items']['properties']
            fields[key] = {**fields[key], 'enum': ids}
    return schema


INSTRUCTIONS = {
'student': '''Submit one compact, meaningful exploration step. Every new substantive observation,
algorithm, proof and time/space claim goes in claims with a fresh rN_ ID. State actual evidence and
all logical dependencies, including earlier claims. Only ledger status correct is confirmed.
Treat incorrect, incomplete, blocked and disputed premises as unconfirmed. Repair them using new
claims, or dispute a Teacher check explicitly with a concrete justification. A Teacher counterexample
can be wrong. Do not accept it without checking its input and claimed outcomes.
Read every previous public check and correction. Cite the actual assistance_ids that contributed to
new work. Later success cannot change the original independent record. Independent new work remains
allowed when justified by its evidence. Do not write code or raw chain-of-thought.
A candidate requires your own full algorithm, necessary proofs and separate worst-case time/space
claims. Reference their IDs in solution. Never borrow omitted steps from the hidden reference.
Exploration uses state exploring and empty artifact IDs. Keep claims and explanations concise.''',
 'teacher': '''Check EVERY new substantive Student claim individually, including algorithm, proof,
conditions and worst-case complexity. claim_checks must cover every new claim and every challenged
prior check. Recheck affected earlier claims when warranted. Confirm only sufficient Student evidence.
Accept valid alternative routes. For errors give the precise issue and a concrete counterexample
when possible, or request the missing argument. Do not replace missing Student work with reference
reasoning. Counterexamples require input, Student outcome, actual outcome and an analytical
justification. Preserve unresolved disputes, including possibly mistaken Teacher challenges.
Record all information revealed by corrections and proof-gap feedback. Identify dependent claims
whose premises are wrong or unconfirmed under affected_claim_ids. A blocked conclusion requires a
fresh check. Combine these checks with at most one minimal optional hint in this single response.
No future hint plan or full reference solution. No hint after the final exploration turn.
For a candidate independently check route completeness, correctness, worst-case time AND space,
and explicitly attempt counterexamples against Student's actual route. none_found is only a search
outcome, never a proof. verified requires all four checks passed, all candidate claims confirmed,
and student_supplied_complete true. Otherwise use rejected or unverified. Exploring uses not_candidate.
All checks are visible to Student. Keep them targeted to Student's current work. No difficulty grade.
For a pure confirmation set information_disclosed to an empty string. Without a hint, use empty
message and zero strength. Keep reasons and criterion evidence to one short sentence each.''',
 'rate': '''Exploration is over. Rate difficulty from the entire frozen supervised trajectory, including
the last Teacher check. Do no new solving. Preserve EVERY claim's final status and its independent
or assisted origin. Address EVERY correction and hint exactly once under assistance_effects, using
its actual ID, including unsuccessful assistance and corrections of false candidate completion.
Copy all initial obstacle descriptions exactly. Explain K/T/R/C, independent discovery, failed
claims, corrected dependencies, unresolved proof and model limits. C uses numeric reference-code
metrics. No sum/average/max formula or count-to-level mapping. Give your own 1..8 Luogu rating.
Use compact explanations. No raw chain-of-thought or complete program.''',
 'rating_check': '''Check only whether Student's rating evidence matches the frozen supervised record.
Check statuses, independent/assisted attribution, omitted errors, corrections, hints and code metrics.
Do not substitute a new difficulty grade. Mark material factual issues and confidence explicitly.
The problem, coding_metrics and frozen_steps are exactly the Student-visible materials. The separate
trusted_reference_for_teacher_only includes code and editorial that Student has NEVER seen. A Student
statement that only numeric code metrics were visible is correct even when your private reference
contains full code. Assess evidence availability from the Student perspective.
The score belongs to Student. Do no further teaching, solving or hindsight-based rerating.'''
}


def prompt(task, context, rubric):
    return BASE + '\n' + INSTRUCTIONS[task] + '\n' + rubric + '\n\n' + json.dumps(context, ensure_ascii=False, indent=2)
