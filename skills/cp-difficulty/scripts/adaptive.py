"""Bounded exploration and Teacher-owned ratings, reusing the supervised completion gate."""
from copy import deepcopy
import json
import unicodedata

from protocol import BASE, BOOL, DIMENSIONS, SHORT, SHORT_REQUIRED, array, digest, enum, obj, validate
from difficulty_scale import AXIS_MAX, BANDS, LEVELS, level_label, minimum_level, reference_range
import supervision as s
import knowledge

REVISION = 21
CORE_KEYS = ('profile', 'level', 'label', 'reason', 'cumulative_burden', 'capability_limits', 'uncertainties')
CORE_RATING = obj({key: deepcopy(s.GRADE['properties'][key]) for key in CORE_KEYS})
# Elicit evidence before each score, and the profile before the overall band.
# Only reorder the local copy. Historical six-point schemas stay unchanged.
_axis = CORE_RATING['properties']['profile']['items']['properties']
_axis['score']['maximum'] = AXIS_MAX
CORE_RATING['properties']['profile']['items'] = obj({
    key: _axis[key] for key in ('dimension', 'explanation', 'score', 'evidence_claim_ids')
})
CORE_RATING['properties'].update(level={'type': 'number', 'enum': list(LEVELS)},
                                 label=SHORT, cumulative_burden=SHORT, capability_limits=SHORT,
                                 uncertainties=array(SHORT_REQUIRED, 0, 8))
DRAFT_RATING = deepcopy(CORE_RATING)
DRAFT_RATING['properties'].update(ready=BOOL, level={'type': 'number', 'enum': [0, *LEVELS]},
    label=SHORT, reason=SHORT, cumulative_burden=SHORT, capability_limits=SHORT,
    uncertainties=array(SHORT_REQUIRED, 0, 8))
DRAFT_RATING['properties']['profile'].update(minItems=0)
DRAFT_RATING['properties']['required_knowledge'] = array(obj({'name': SHORT_REQUIRED, 'reason': SHORT_REQUIRED}))
DRAFT_RATING['required'] += ['ready', 'required_knowledge']
ATTEMPT = deepcopy(s.ATTEMPT)
ATTEMPT['properties']['provisional_rating'] = DRAFT_RATING
ATTEMPT['required'].append('provisional_rating')
REVIEW = deepcopy(s.REVIEW)
REVIEW['properties'].update(action=enum(['verified', 'continue', 'challenge', 'hint', 'stop']),
    feedback=SHORT)
REVIEW['required'] += ['action', 'feedback']
TEACHER_RATING = deepcopy(DRAFT_RATING)
TEACHER_RATING['properties'].update(
    reference_range=array({'type': 'number', 'enum': list(LEVELS)}, 0, 2),
    reference_override_reason=SHORT,
)
TEACHER_RATING['required'] += ['reference_range', 'reference_override_reason']
PRELIMINARY_RATING = deepcopy(TEACHER_RATING)
PRELIMINARY_RATING['properties']['profile']['items']['properties']['evidence_claim_ids'] = array(SHORT_REQUIRED, 0, 0)
PRELIMINARY = obj({'rating': PRELIMINARY_RATING, 'route': SHORT_REQUIRED,
    'expected_bottlenecks': array(SHORT_REQUIRED, 1, 8)})
BLIND = obj({'entry_point': SHORT_REQUIRED, 'possible_route': SHORT_REQUIRED,
    'obstacles': array(SHORT_REQUIRED, 0, 8), 'open_questions': array(SHORT_REQUIRED, 0, 8)})
STANDARD_FINAL = obj({'rating': PRELIMINARY_RATING, 'confidence': enum(['high', 'medium', 'low']),
    'route_status': enum(['sufficient', 'insufficient']), 'blind_comparison': SHORT_REQUIRED,
    'route_steps': array(obj({'step': SHORT_REQUIRED, 'difficulty': SHORT_REQUIRED}), 0, 8)})
DISCUSSION = obj({'difficulty_evidence': SHORT_REQUIRED, 'detours': SHORT_REQUIRED,
    'response_to_teacher': SHORT_REQUIRED})
FINAL_RATING = obj({'rating': TEACHER_RATING, 'rating_check': deepcopy(s.RATING_CHECK),
    'route_status': enum(['sufficient', 'insufficient']),
    'route_steps': array(obj({'step': SHORT_REQUIRED, 'difficulty': SHORT_REQUIRED,
        'student_evidence': SHORT_REQUIRED}), 1, 8),
    'student_summary': SHORT_REQUIRED, 'detour_assessment': SHORT_REQUIRED,
    'discussion_summary': SHORT_REQUIRED,
    'adjustment': enum(['raised', 'lowered', 'retained', 'unavailable']),
    'adjustment_reason': SHORT_REQUIRED})


def total_call_limit(config):
    if config.get('mode') == 'standard':
        cap = 2 * config['attempts']
        return min(config.get('max_total_calls') or cap, cap)
    return config.get('max_total_calls', 0) or 2 * config['max_rounds'] + 3


def progress_only(student):
    return {key: student[key] for key in s.ATTEMPT['properties']}


def validate_attempt(student, ledger, assistance, number):
    validate(student, ATTEMPT)
    s.validate_attempt(progress_only(student), ledger, assistance, number)
    return student


def student_rating(student, rounds, ledger, coding, catalog):
    for value in [student, *(step['student'] for step in reversed(rounds))]:
        rating = value['provisional_rating']
        grade = available_rating(rating, ledger, coding)
        if grade:
            resolved, correction = apply_knowledge(grade, rating, catalog)
            if not resolved['K']:
                continue
            if correction:
                low, high = reference_range({r['dimension']: r['score'] for r in grade['profile']})
                if low != high and not low <= grade['level'] <= high:
                    continue
                if low == high:
                    grade.update(level=low, label=level_label(low))
        if grade and not rating_issues(grade, ledger, coding) and not floor_issue(grade):
            return grade
    return None


def core_rating(value, ledger, coding):
    grade = {key: value[key] for key in CORE_KEYS}
    grade['profile'] = deepcopy(grade['profile'])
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


def floor_issue(grade):
    floor = minimum_level({row['dimension']: row['score'] for row in grade['profile']})
    if grade['level'] < floor:
        return f"综合评级低于已知分项要求的下限 {floor:g}。"


def available_rating(value, ledger, coding):
    if not value.get('ready', False):
        return None
    try:
        return core_rating(value, ledger, coding)
    except (ValueError, KeyError):
        return None


def apply_knowledge(grade, rating, catalog):
    resolved = knowledge.resolve(rating['required_knowledge'], catalog)
    row = next(r for r in grade['profile'] if r['dimension'] == 'K')
    original, score = row['score'], resolved['K']
    row['score'] = score
    if original == score:
        return resolved, {}
    row['explanation'] = '按满分路线必要知识查表取最高级。' if score else '必要知识未收录。'
    return resolved, {'K': {'original': original, 'corrected': score}}


def normalize_teacher_rating(rating, ledger, coding, catalog):
    """Resolve deterministic table mistakes without changing the accepted reply."""
    grade = available_rating(rating, ledger, coding)
    if not grade:
        return None, {}, ['Teacher尚未形成完整评分。']

    resolved, corrections = apply_knowledge(grade, rating, catalog)
    reference = {'knowledge': resolved, 'corrections': corrections}
    if not resolved['K']:
        issue = '必要知识未收录，K 待复核。' if catalog else '缺少共享算法目录，请配置 CPSCORE_CATALOG。'
        return None, reference, [issue + '、'.join(resolved['unmapped'])]
    scores = {row['dimension']: row['score'] for row in grade['profile']}
    expected = reference_range(scores)
    low, high = expected
    display = f'{low:g}' if low == high else f'{low:g}–{high:g}'
    stated_range = rating['reference_range']
    original_level = grade['level']
    reference['reference_range'] = expected
    issues = rating_issues(grade, ledger, coding)
    if stated_range != expected:
        corrections['reference_range'] = {'original': stated_range, 'corrected': expected}
    override_reason = rating['reference_override_reason'].strip()
    # A level the Teacher described as inside the table cannot be an intentional departure.
    if 'K' in corrections or (len(stated_range) == 2 and stated_range[0] <= original_level <= stated_range[1]):
        override_reason = ''
    if not low <= original_level <= high and not override_reason:
        if low == high:
            grade.update(level=low, label=level_label(low))
            corrections['level'] = {'original': original_level, 'corrected': low}
        else:
            issues.append(f'Teacher评级偏离组合参考区间 {display}，缺少调整理由，无法唯一校正。')
    if corrections:
        grade['reason'] = f'程序已校正查表结果，组合表参考档为 {display}。'
        if not low <= grade['level'] <= high and override_reason:
            grade['reason'] += f'教师给出的调整依据是{override_reason}'
    issue = floor_issue(grade)
    if issue:
        issues.append(issue)
    return grade, reference, issues


def validate_preliminary(value, coding, catalog):
    validate(value, PRELIMINARY)
    if value['rating']['ready']:
        _, reference, issues = normalize_teacher_rating(value['rating'], {}, coding, catalog)
        if issues and not reference.get('knowledge', {}).get('unmapped'):
            raise ValueError('Invalid independent Teacher preliminary rating: ' + ' '.join(issues))
    return value


def rating_adjustment(initial, final):
    if not initial or not final:
        return 'unavailable'
    if final['level'] > initial['level']:
        return 'raised'
    if final['level'] < initial['level']:
        return 'lowered'
    return 'retained'


def validate_final_rating(value, preliminary, ledger, coding, catalog):
    validate(value, FINAL_RATING)
    reported = available_rating(value['rating'], ledger, coding)
    if value['rating']['ready'] and not reported:
        raise ValueError('Teacher final rating requires a complete profile')
    grade, _, _ = normalize_teacher_rating(value['rating'], ledger, coding, catalog)
    initial, _, _ = normalize_teacher_rating(preliminary['rating'], {}, coding, catalog)
    directions = {rating_adjustment(initial, reported), rating_adjustment(initial, grade)}
    if value['adjustment'] not in directions:
        raise ValueError('Teacher adjustment disagrees with the frozen preliminary grade')
    return value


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
    hint_allowed = can_continue and len(old_hints) < max_hints and teacher['action'] == 'hint'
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


STUDENT = s.INSTRUCTIONS['student'] + '''
Also provide a provisional full-score rating using the rubric and what you independently tried.
Record uncertainty about the parts you did not finish. If the required fields genuinely cannot
be supplied, use ready=false with level 0 and explain the gap. Distinguish intrinsic obstacles
from time spent on a failed route of your own. No Teacher rating is available during exploration.
Do not repeat the statement or old claims. Preserve the provenance of corrections and hints.
'''
TEACHER = s.INSTRUCTIONS['teacher'] + '''
Choose action verified, continue, challenge, hint or stop. Continue requires a concrete direction;
challenge identifies a specific error or proof gap. Only a targeted correction or one permitted
hint can disclose new algorithm information. The Student has not seen the reference materials.
Stop when verified or when exploration has little value. For an unchanged candidate retain the
prior verdict unless important new evidence is available. Keep each check brief.
'''
BLIND_READ = '''
You are the Teacher seeing only a new problem statement. Record a concise, checkable first
observation grounded in the statement and a plausible approach, or say why none is apparent.
Identify concrete obstacles and outstanding proof or feasibility questions. Separate conjectures
from facts. A complete solution is optional. Do not rate the problem or predict scores.
Write in the language of the statement.
'''
STANDARD = '''
You are the sole Teacher. The frozen blind reading predates access to the references. Check
the proposed route against the statement, editorial, constraints and available implementation.
Compare what was discoverable on first reading with what only became apparent after reading
the solution. Discount avoidable detours. Evaluate the simplest supported full-score route
step by step, including discovery, proof, worst-case bounds and implementation. Explain the
four scores and why the final band fits better than its neighbors. No Student was run, so
leave every evidence_claim_ids array empty. If no reliable route is available, set
route_status=insufficient, ready=false and level=0 and explain the gap. Write in the language
of the statement.
'''
PREPARE = '''
Before the Student starts, independently rate the full-score difficulty. Use the complete problem,
reference solutions and code. Identify the simplest supported full-score route, its distinct
bottlenecks, and any material correctness or complexity uncertainty. Evaluate how someone seeing
the statement for the first time would discover each step. Reading the explanation can hide that
burden. Use the relative band anchors and all four axes. No Student claims or ratings exist yet,
so every evidence_claim_ids array must be empty. Put reference evidence into explanations and
expected_bottlenecks. If the grade cannot be supported, give ready=false and level 0 with the reason.
Keep this initial assessment brief.
'''
DISCUSS = '''
Exploration is over. The independent Teacher's preliminary level and axis scores are now visible
when available. Discuss your own earlier rating and what the Teacher may have missed in either
direction. Cite concrete discoveries, obstacles, hints or corrections. Identify time or complexity
that may have come from your choice of route rather than the problem. The private reference
solutions are still unavailable. Explain uncertainty, including easier routes you could not
confirm. Do not solve further, request hints or supply a new numeric rating.
'''
FINAL = '''
You alone decide the final grade. Compare your frozen preliminary evaluation with the Student's
blind evaluation, verified work, and response after seeing your preliminary scores. The Student's
agreement is irrelevant. Apply the rubric to the simplest supported full-score route, including
steps the Student did not reach or verify. For each major step explain its independent discovery
or derivation burden and what the trace actually establishes. Assess whether the Student took a
detour, chose an unnecessarily difficult implementation, or found a simpler verified route.
Discount avoidable work, and do not use an unfinished attempt as an automatic promotion. Hints
and corrections affect what the trace supports. Assess cases where the reference may seem easy
in hindsight, and avoid treating elegant presentation as evidence of easy discovery.
Give one final level and K/T/R/C profile. Explain why this band fits and why the plausible
neighboring bands fit less well. Say whether the preliminary level was raised, lowered or retained
and why. Use adjustment=unavailable if either rating is unavailable. Summarize the Student's
verified outcome, your own route assessment and the discussion.
Do not give a separate Student grade in the report text. Evidence_claim_ids may cite only actual
Student claim IDs from the supplied ledger. Put reference-only evidence in the explanations and
route_steps. Use route_status insufficient when
no sufficiently supported full-score route can be rated. Distinguish model evidence and actual
contestant difficulty. Write all final reasons and summaries in the language of the statement.
'''


REFERENCE_INSTRUCTIONS = """
For a ready Teacher rating, report the composition table result separately as reference_range
[min, max]. For a fully known K/T/R/C profile, use the same value for both ends. For each
unknown axis use 1 and 7 as the endpoints. Sort K, T and R for each lookup, preferring the row
qualified by the original K when present. Select the C column. Take the minimum and maximum over all endpoint combinations. Never override
an individual axis floor. The program checks this range against the rubric. If your overall
level is outside that range, explain the intentional departure in reference_override_reason
using concrete full-score-route evidence. A mismatch with an exact table level is corrected
when the reported rating does not express such a departure. Otherwise leave the override
field empty. Keep table lookup claims out of the free-text reason. If ready=false, leave both
reference fields empty.
"""


def prompt(task, context, rubric, catalog=None):
    if task == 'blind':
        return BASE + BLIND_READ + '\n\n' + json.dumps(context, ensure_ascii=False, indent=2)
    if task == 'standard':
        rubric = rubric.partition('## 监督轨迹与事后偏差')[0]
    instructions = {'standard': STANDARD, 'student': STUDENT, 'teacher': TEACHER, 'prepare': PREPARE,
                    'discussion': DISCUSS, 'final': FINAL}[task]
    if task in ('prepare', 'final', 'standard'):
        instructions += REFERENCE_INSTRUCTIONS
    if task in ('prepare', 'final', 'standard', 'student'):
        instructions += (
            "\nBefore choosing the overall band, apply ‘T 的判定’ in the T/R explanations "
            "(candidate before proof, remaining proof burden) and ‘C 的判定’ in C "
            "(necessary implementation under the limits). Keep it concise.\n"
        )
        instructions += knowledge.instructions(catalog)
    anchors = '\n'.join(f"{band['level']} {band['symbol']}档 · {band['anchor']}" for band in BANDS.values())
    return (BASE + '\n' + instructions + '\n' + rubric + '\n\n' + anchors
            + '\n\n' + json.dumps(context, ensure_ascii=False, indent=2))
