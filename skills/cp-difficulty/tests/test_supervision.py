"""Deterministic supervised-step regressions, including adversarial Teacher checks."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import supervision as s
from model_backend import read_json, save
from protocol import LABELS, validate
from teacher_student import audit_case, default_config, run_case


def problem():
    return {'id': 'supervised-sum', 'statement_md': 'Sum n signed integers. 1<=n<=1000, |a_i|<=1000.',
        'solutions': [{'method_id': 'm', 'editorial_md': 'PRIVATE_REFERENCE. Accumulate all numbers.',
            'std': {'language': 'cpp17', 'interface': 'stdin_stdout',
                    'code': '#include <iostream>\nint main(){int n,x,z=0;std::cin>>n;while(n--){std::cin>>x;z+=x;}std::cout<<z;}'}}]}


def no_example():
    return {'input': '', 'student_outcome': '', 'actual_outcome': '', 'justification': '', 'method': 'none'}


def claim(number, name, kind='observation', dependencies=(), assistance=()):
    return {'id': f'r{number}_{name}', 'kind': kind, 'text': kind + ' for signed sum',
        'evidence': 'All n inputs are processed; addition invariant holds.',
        'depends_on': list(dependencies), 'assistance_ids': list(assistance)}


def attempt(context, mode):
    n = context['round']
    claims, responses = [], []
    solution = {'state': 'exploring', 'algorithm_id': '', 'proof_ids': [], 'time_id': '', 'space_id': ''}
    if mode in ('wrong', 'dispute', 'unresolved') and n == 1:
        claims = [claim(n, 'observation')]
        if mode == 'wrong':
            claims += [claim(n, 'dependent', 'proof', [claims[0]['id']])]
    elif mode != 'stalled':
        assistance = [row['id'] for row in context['assistance']]
        dependency = ['r1_observation'] if mode == 'unresolved' else []
        claims = [claim(n, 'algorithm', 'algorithm', dependency, assistance),
                  claim(n, 'proof', 'proof', [f'r{n}_algorithm'], assistance),
                  claim(n, 'time', 'time_complexity', (), assistance),
                  claim(n, 'space', 'space_complexity', (), assistance)]
        solution = {'state': 'candidate', 'algorithm_id': claims[0]['id'], 'proof_ids': [claims[1]['id']],
                    'time_id': claims[2]['id'], 'space_id': claims[3]['id']}
    if n > 1 and mode in ('wrong', 'dispute', 'unresolved'):
        responses = [{'claim_id': 'r1_observation', 'position': 'accept' if mode == 'wrong' else 'dispute',
                      'reason': 'Check the actual outcomes; the alleged counterexample is invalid.'}]
    return {'current_goal': 'Check the signed-sum invariant', 'attempted_approaches': [],
        'claims': claims, 'review_responses': responses, 'solution': solution,
        'unresolved_obstacles': [] if solution['state'] == 'candidate' else [
            {'dimension': 'R', 'description': 'The full argument is not established.'}],
        'needs_hint': solution['state'] != 'candidate', 'progress_after_assistance': 'Earlier errors are retained.'}


def review(context, mode):
    student, n = context['student'], context['round']
    checks = []
    for key in context['required_claim_ids']:
        verdict = 'correct'
        resolution = 'none'
        if n == 1 and key == 'r1_observation' and mode in ('wrong', 'dispute', 'unresolved'):
            verdict = 'incorrect'
        if n > 1 and key == 'r1_observation':
            verdict = 'incorrect' if mode == 'unresolved' else 'correct'
            resolution = 'unresolved' if mode == 'unresolved' else 'retracted'
        if mode == 'gap' and n == 1 and key.endswith('_proof'):
            verdict = 'incomplete'
        checks.append({'claim_id': key, 'verdict': verdict, 'reason': 'Specific check of ' + key,
            'counterexample': no_example(), 'information_disclosed': '' if verdict == 'correct' and resolution == 'none' else 'The claimed premise or proof is insufficient.',
            'dispute_resolution': resolution})
    if mode in ('dispute', 'unresolved') and n == 1:
        checks[0]['counterexample'] = {'input': '2\n-1 1\n', 'student_outcome': '0', 'actual_outcome': '1',
            'justification': 'Teacher mistakenly counts a nonzero final sum.', 'method': 'analytical'}
    candidate = student['solution']['state'] == 'candidate'
    passed = candidate and not (mode == 'gap' and n == 1) and mode != 'unresolved'
    criterion = {'status': 'passed' if passed else 'unknown', 'evidence': 'Student proof supplied' if passed else 'Missing Student justification'}
    verification = {'status': ('verified' if passed else 'unverified') if candidate else 'not_candidate',
        **{key: deepcopy(criterion) for key in ('completeness', 'correctness', 'time_complexity', 'space_complexity')},
        'counterexample_search': {'attempted': candidate, 'targets': 'negative inputs, n=1, extreme values' if candidate else '',
            'outcome': 'none_found' if candidate else 'inconclusive', 'example': no_example()},
        'student_supplied_complete': passed}
    if candidate:
        step_status = 'candidate_complete'
    elif not student['claims']:
        step_status = 'stalled'
    else:
        step_status = 'incorrect' if any(row['verdict'] == 'incorrect' for row in checks) else 'correct'
    affected = ['r1_dependent'] if mode == 'wrong' and n == 1 else []
    if mode == 'unresolved' and n > 1:
        affected = [f'r{n}_algorithm', f'r{n}_proof']
    hint = {'message': '', 'information_disclosed': '', 'strength': 0}
    if context['hint_allowed'] and not passed:
        hint = {'message': 'Check a processed-prefix invariant.', 'information_disclosed': 'Suggests the invariant direction.', 'strength': 1}
    return {'step_status': step_status, 'claim_checks': checks, 'affected_claim_ids': affected,
        'candidate_check': verification, 'hint': hint}


def grade(context):
    return {'level': 3, 'label': LABELS[2], 'reason': 'Frozen failures, corrections and remaining gaps inform the rating.',
        'profile': [{'dimension': d, 'score': 2 if d == 'C' else 3, 'explanation': 'Frozen process evidence',
                     'evidence_claim_ids': list(context['ledger'])[:1]} for d in 'KTRC'],
        'step_assessments': [{'claim_id': key, 'status': row['status'],
            'origin': 'assisted' if row['effective_assistance_ids'] else 'independent',
            'explanation': 'Original status and assistance preserved.'} for key, row in context['ledger'].items()],
        'assistance_effects': [{'assistance_id': row['id'], 'information_received': row['information_disclosed'],
            'effect_on_difficulty': 'Discovery and corrected reasoning remain part of the burden.'} for row in context['assistance']],
        'independent_obstacles': [row['description'] for row in context['frozen_steps'][0]['student']['unresolved_obstacles']],
        'cumulative_burden': 'Errors and rechecks retained', 'capability_limits': 'Finite model budget',
        'uncertainties': ['A simulated trajectory is not a human pass rate.']}


class Backend:
    def __init__(self, mode='valid', mutate=None):
        self.mode, self.mutate, self.requests = mode, mutate, []

    def identity(self):
        return {'backend': 'supervised-test-double'}

    def generate(self, request, directory):
        self.requests.append(deepcopy(request))
        context = json.loads(request['prompt'].rsplit('\n\n', 1)[1])
        if request['schema'] == s.ATTEMPT:
            response = attempt(context, self.mode)
        elif request['schema'] == s.REVIEW:
            response = review(context, self.mode)
        elif request['role'] == 'student':
            response = grade(context)
        else:
            response = {'consistent': True, 'issues': [], 'confidence': 'medium', 'comments': 'Evidence checked; Student grade retained.'}
        if self.mutate:
            response = self.mutate(request, context, response)
        return response, {'usage': {'input_tokens': 10, 'output_tokens': 20}, 'thread_ids': [str(uuid.uuid4())]}


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        historical = patch('teacher_student.DIALOGUE_POLICY_REVISION', 5)
        historical.start()
        self.addCleanup(historical.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = default_config()

    def run_mode(self, mode='valid', mutate=None):
        backend = Backend(mode, mutate)
        result = run_case(problem(), self.root / 'case', self.config, backend)
        audit_case(self.root / 'case')
        return result, backend

    def test_every_student_step_is_checked_before_the_next(self):
        result, backend = self.run_mode('wrong')
        self.assertEqual([r['role'] for r in backend.requests], ['student', 'teacher'] * 3)
        second = json.loads(backend.requests[2]['prompt'].rsplit('\n\n', 1)[1])
        self.assertEqual(second['ledger']['r1_observation']['status'], 'incorrect')
        self.assertEqual(second['previous_steps'][0]['teacher']['claim_checks'][0]['verdict'], 'incorrect')
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_missing_one_of_multiple_claim_checks_stops_advancement(self):
        def omit(request, context, response):
            if request['schema'] == s.REVIEW:
                response['claim_checks'].pop()
            return response
        backend = Backend('wrong', omit)
        with self.assertRaises(ValueError):
            run_case(problem(), self.root / 'case', self.config, backend)
        self.assertEqual(len(backend.requests), 2)
        self.assertFalse((self.root / 'case/result.json').exists())

    def test_false_observation_blocks_its_dependent_proof(self):
        result, _ = self.run_mode('wrong')
        self.assertEqual(result['rounds'][0]['ledger']['r1_dependent']['status'], 'blocked')
        self.assertEqual(result['ledger']['r1_observation']['status'], 'incorrect')
        self.assertEqual(result['ledger']['r1_dependent']['status'], 'blocked')

    def test_proof_gap_requires_repair_and_new_candidate_validation(self):
        result, backend = self.run_mode('gap')
        first = result['rounds'][0]
        self.assertEqual(first['ledger']['r1_proof']['status'], 'incomplete')
        self.assertEqual(first['verification']['status'], 'unverified')
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['statistics']['rounds'], 2)
        self.assertTrue(result['ledger']['r2_proof']['effective_assistance_ids'])

    def test_alternative_correct_route_can_verify_without_student_code(self):
        result, _ = self.run_mode('valid')
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['statistics']['rounds'], 1)
        self.assertNotIn('code', result['rounds'][0]['student'])

    def test_candidate_requires_completeness_proof_both_costs_and_challenge(self):
        def omit_search(request, context, response):
            if request['schema'] == s.REVIEW:
                response['candidate_check']['counterexample_search']['attempted'] = False
            return response
        self.config['max_rounds'] = 1
        result, _ = self.run_mode('valid', omit_search)
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['prediction_owner'], 'student')

    def test_teacher_cannot_fill_in_missing_student_proof(self):
        context = {'round': 1, 'ledger': {}, 'assistance': []}
        student = attempt(context, 'valid')
        student['solution']['proof_ids'] = ['teacher_reference_proof']
        with self.assertRaises(ValueError):
            s.validate_attempt(student, {}, [], 1)

    def test_wrong_teacher_counterexample_can_be_challenged_and_retracted(self):
        result, _ = self.run_mode('dispute')
        row = result['ledger']['r1_observation']
        self.assertEqual(row['checks'][0]['verdict'], 'incorrect')
        self.assertEqual(row['checks'][1]['dispute_resolution'], 'retracted')
        self.assertEqual(row['status'], 'correct')
        self.assertTrue(result['assistance'][0]['counterexample']['input'])

    def test_unresolved_teacher_dispute_stays_unconfirmed(self):
        result, _ = self.run_mode('unresolved')
        self.assertEqual(result['ledger']['r1_observation']['status'], 'disputed')
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertEqual(result['ledger']['r3_proof']['status'], 'blocked')

    def test_assistance_and_initial_failures_survive_later_success(self):
        result, _ = self.run_mode('wrong')
        self.assertEqual(result['rounds'][0]['student']['claims'][0]['assistance_ids'], [])
        self.assertTrue(result['ledger']['r2_algorithm']['effective_assistance_ids'])
        self.assertEqual(len(result['student_evaluation']['assistance_effects']), len(result['assistance']))
        self.assertTrue(result['student_evaluation']['independent_obstacles'])

    def test_budget_exhaustion_still_reaches_frozen_rating(self):
        result, backend = self.run_mode('stalled')
        self.assertEqual(result['statistics']['rounds'], 3)
        self.assertEqual(result['statistics']['model_calls'], 8)
        self.assertEqual(result['stop_reason'], 'exploration_budget_exhausted')
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(backend.requests[-2]['schema']['required'], s.GRADE['required'])

    def test_final_student_rating_reads_the_last_teacher_correction(self):
        self.config['max_rounds'] = 1
        result, backend = self.run_mode('gap')
        context = json.loads(backend.requests[-2]['prompt'].rsplit('\n\n', 1)[1])
        self.assertEqual(context['ledger']['r1_proof']['status'], 'incomplete')
        self.assertIn('C1_r1_proof', [row['assistance_id'] for row in result['student_evaluation']['assistance_effects']])

    def test_final_teacher_only_checks_facts_and_cannot_replace_grade(self):
        def flag(request, context, response):
            if request['schema'] == s.RATING_CHECK:
                response.update(consistent=False, issues=['A factual attribution needs review.'], confidence='low')
            return response
        result, _ = self.run_mode('valid', flag)
        self.assertEqual(result['assessment']['level'], result['student_evaluation']['level'])
        self.assertEqual(result['status'], 'needs_review')
        self.assertFalse((self.root / 'case/prediction.json').exists())
        with self.assertRaises(ValueError):
            validate({'consistent': True, 'issues': [], 'confidence': 'high', 'comments': 'ok', 'level': 8}, s.RATING_CHECK)

    def test_retries_consume_exploration_budget_and_reserve_final_checks(self):
        self.config['attempts'] = 2
        failed = False
        def fail_once(request, context, response):
            nonlocal failed
            if request['schema'] == s.ATTEMPT and not failed:
                failed = True
                raise ValueError('Transient transport failure')
            return response
        result, _ = self.run_mode('stalled', fail_once)
        self.assertEqual(result['statistics']['rounds'], 2)
        self.assertEqual(result['statistics']['student_calls'], 4)
        self.assertLessEqual(result['statistics']['teacher_calls'], 4)

    def test_replay_adds_no_calls_and_detects_tampered_ledger(self):
        result, backend = self.run_mode('valid')
        count = len(backend.requests)
        replay = run_case(problem(), self.root / 'case', self.config, backend)
        self.assertEqual(replay, result)
        self.assertEqual(len(backend.requests), count)
        result['ledger']['r1_proof']['status'] = 'incorrect'
        save(self.root / 'case/result.json', result)
        with self.assertRaises(ValueError):
            audit_case(self.root / 'case')

    def test_student_context_excludes_reference_and_all_unreleased_material(self):
        _, backend = self.run_mode('wrong')
        for request in backend.requests:
            if request['role'] == 'student':
                self.assertNotIn('PRIVATE_REFERENCE', request['prompt'])
                self.assertNotIn(problem()['solutions'][0]['std']['code'], request['prompt'])
                self.assertNotIn('"solutions"', request['prompt'])

    def test_candidate_cannot_verify_with_unknown_worst_case_space(self):
        def omit_space(request, context, response):
            if request['schema'] == s.REVIEW:
                response['candidate_check']['space_complexity']['status'] = 'unknown'
            return response
        self.config['max_rounds'] = 1
        result, _ = self.run_mode('valid', omit_space)
        self.assertEqual(result['solution_verdict'], 'unverified')

    def test_empty_counterexample_cannot_reject_a_candidate(self):
        def fake_example(request, context, response):
            if request['schema'] == s.REVIEW:
                response['candidate_check']['counterexample_search']['outcome'] = 'found'
            return response
        backend = Backend('valid', fake_example)
        with self.assertRaises(ValueError):
            run_case(problem(), self.root / 'case', self.config, backend)
        self.assertEqual(len(backend.requests), 2)

    def test_assistance_provenance_is_inherited_through_dependencies(self):
        ledger = {'r1_a': {'claim': claim(1, 'a', assistance=['H0']), 'round': 1,
            'status': 'correct', 'disputed': False, 'checks': [], 'effective_assistance_ids': ['H0']}}
        student = attempt({'round': 2, 'ledger': ledger, 'assistance': []}, 'valid')
        student['claims'][0]['depends_on'] = ['r1_a']
        pending = s.pending_ledger(ledger, student, 2)
        self.assertEqual(pending['r2_proof']['effective_assistance_ids'], ['H0'])
        self.assertEqual(student['claims'][1]['assistance_ids'], [])

    def test_rating_schema_keeps_other_fields_free_of_id_enums(self):
        schema = s.grade_schema({'r1_a': {}}, [{'id': 'H1'}])
        self.assertNotIn('enum', schema['properties']['reason'])
        self.assertEqual(schema['properties']['step_assessments']['minItems'], 1)
        self.assertEqual(schema['properties']['assistance_effects']['maxItems'], 1)

    def test_no_hint_note_does_not_create_a_hint(self):
        def note(request, context, response):
            if request['schema'] == s.REVIEW:
                response['hint']['information_disclosed'] = 'No hint was released.'
            return response
        result, _ = self.run_mode('valid', note)
        self.assertEqual(result['statistics']['hints'], 0)
        self.assertEqual(result['statistics']['corrections'], 0)

    def test_step_check_and_final_check_have_distinct_performance_phases(self):
        from model_backend import performance_stage
        self.assertEqual(performance_stage('teacher-step-01'), 'teacher_hint')
        self.assertEqual(performance_stage('teacher-rating-check'), 'teacher_final_review')

    def test_candidate_proof_can_include_a_proved_supporting_observation(self):
        def include_bound(request, context, response):
            if request['schema'] == s.ATTEMPT:
                response['claims'].append(claim(1, 'bound'))
                response['solution']['proof_ids'].append('r1_bound')
            return response
        result, _ = self.run_mode('valid', include_bound)
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_reconfirmed_old_proof_keeps_its_correction_provenance(self):
        def recheck_old(request, context, response):
            if request['schema'] == s.REVIEW and context['round'] == 2:
                check = deepcopy(response['claim_checks'][1])
                check.update(claim_id='r1_proof', verdict='correct', dispute_resolution='none')
                response['claim_checks'].append(check)
            return response
        result, _ = self.run_mode('gap', recheck_old)
        row = result['ledger']['r1_proof']
        self.assertEqual(row['status'], 'correct')
        self.assertEqual(row['claim']['assistance_ids'], [])
        self.assertIn('C1_r1_proof', row['effective_assistance_ids'])
        assessment = next(row for row in result['student_evaluation']['step_assessments'] if row['claim_id'] == 'r1_proof')
        self.assertEqual(assessment['origin'], 'assisted')

    def test_final_teacher_receives_explicit_student_and_private_material_views(self):
        _, backend = self.run_mode('valid')
        context = json.loads(backend.requests[-1]['prompt'].rsplit('\n\n', 1)[1])
        self.assertNotIn('solutions', context['problem'])
        self.assertIn('solutions', context['trusted_reference_for_teacher_only'])

    def test_teacher_confidence_in_a_fact_issue_is_preserved_without_replacing_grade(self):
        def flag(request, context, response):
            if request['schema'] == s.RATING_CHECK:
                response.update(consistent=False, issues=['Disputed attribution'], confidence='high')
            return response
        result, _ = self.run_mode('valid', flag)
        self.assertEqual(result['rating_check']['confidence'], 'high')
        self.assertEqual(result['rating_confidence'], 'low')
        self.assertEqual(result['assessment']['level'], 3)

    def test_invalid_candidate_can_be_reported_as_incomplete_after_the_gate(self):
        def incomplete(request, context, response):
            if request['schema'] == s.REVIEW and context['round'] == 1:
                response['step_status'] = 'incomplete'
            return response
        result, _ = self.run_mode('gap', incomplete)
        self.assertEqual(result['rounds'][0]['verification']['status'], 'unverified')
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_unique_claim_ids_do_not_require_a_cosmetic_round_prefix(self):
        student = attempt({'round': 1, 'ledger': {}, 'assistance': []}, 'stalled')
        student['claims'] = [claim(1, 'a')]
        student['claims'][0]['id'] = 'R1-observation'
        s.validate_attempt(student, {}, [], 1)

    def test_missing_candidate_proof_is_checked_by_teacher_and_cannot_verify(self):
        def missing(request, context, response):
            if request['schema'] == s.ATTEMPT:
                response['solution']['proof_ids'] = []
            return response
        self.config['max_rounds'] = 1
        result, backend = self.run_mode('valid', missing)
        self.assertEqual(len(backend.requests), 4)
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertIn('Missing Student proof artifact', result['rounds'][0]['verification']['reasons'])
        self.assertEqual(result['status'], 'complete')

    def test_correction_disclosure_can_use_the_actual_feedback_when_metadata_is_empty(self):
        def empty_metadata(request, context, response):
            if request['schema'] == s.REVIEW:
                for check in response['claim_checks']:
                    check['information_disclosed'] = ''
                response['hint']['information_disclosed'] = ''
            return response
        result, _ = self.run_mode('gap', empty_metadata)
        correction = next(row for row in result['assistance'] if row['id'] == 'C1_r1_proof')
        self.assertEqual(correction['information_disclosed'], correction['text'])
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_teacher_can_check_subassertions_without_creating_student_claims(self):
        def split(request, context, response):
            if request['schema'] == s.REVIEW and context['round'] == 1:
                sub = deepcopy(response['claim_checks'][0])
                sub['claim_id'] += '.supporting_argument'
                response['claim_checks'].append(sub)
            return response
        result, _ = self.run_mode('wrong', split)
        self.assertNotIn('r1_observation.supporting_argument', result['ledger'])
        self.assertEqual(len(result['ledger']['r1_observation']['checks']), 2)
        self.assertEqual(result['ledger']['r1_observation']['status'], 'incorrect')

    def test_subassertion_check_counts_toward_parent_coverage(self):
        def split(request, context, response):
            if request['schema'] == s.REVIEW:
                response['claim_checks'][0]['claim_id'] += '.route'
            return response
        result, _ = self.run_mode('valid', split)
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_affected_subassertion_flags_map_to_the_student_parent(self):
        def subflag(request, context, response):
            if request['schema'] == s.REVIEW and context['round'] == 1:
                response['affected_claim_ids'] = ['r1_dependent.argument']
            return response
        result, _ = self.run_mode('wrong', subflag)
        self.assertEqual(result['ledger']['r1_dependent']['status'], 'blocked')

    def test_configurable_exploration_limit_is_finite_and_checked_each_round(self):
        self.config['max_rounds'] = 4
        result, backend = self.run_mode('stalled')
        self.assertEqual(result['statistics']['rounds'], 4)
        self.assertEqual(len(backend.requests), 10)
        self.assertEqual(result['statistics']['teacher_calls'], 5)


if __name__ == '__main__':
    unittest.main()
