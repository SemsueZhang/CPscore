"""Early-exit and bounded adaptive scheduling through normal entry points."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adaptive as a
import supervision as s
import benchmark
from model_backend import read_json, save
from teacher_student import audit_case, default_config, run_case
from test_supervision import problem, attempt, review


def rating(context, student=None):
    ids = list(context.get('ledger', {}))
    if student:
        ids += [row['id'] for row in student['claims']]
    return {'ready': True, 'level': 3, 'label': '普及', 'reason': 'Actual discoveries, errors and assistance inform the provisional rating.',
        'profile': [{'dimension': key, 'score': 2 if key == 'C' else 3,
            'explanation': 'Observed evidence', 'evidence_claim_ids': ids[:1]} for key in 'KTRC'],
        'cumulative_burden': 'Original failures remain visible.', 'capability_limits': 'Finite model budget',
        'uncertainties': ['Simulation evidence only.']}


class Backend:
    def __init__(self, mode='valid', mutate=None):
        self.mode, self.mutate, self.requests = mode, mutate, []

    def identity(self):
        return {'backend': 'adaptive-test-double'}

    def generate(self, request, directory):
        self.requests.append(deepcopy(request))
        context = json.loads(request['prompt'].rsplit('\n\n', 1)[1])
        if request['schema'] == a.ATTEMPT:
            response = attempt(context, self.mode)
            if context['rating_only']:
                response.update(claims=[], review_responses=[], attempted_approaches=[], needs_hint=False,
                                solution=context['verified_solution'])
            if self.mode == 'gap' and context['round'] > 1:
                response['claims'][1]['evidence'] += ' Repaired the missing induction and boundary argument.'
            response['provisional_rating'] = rating(context, response)
        elif request['schema'] == a.REVIEW:
            fixture = {'student': context['student'], 'round': context['student_view']['round'],
                       'required_claim_ids': context['required_claim_ids'], 'hint_allowed': context['controller']['hint_allowed']}
            response = review(fixture, self.mode)
            passed = response['candidate_check']['status'] == 'verified'
            action = 'verified' if passed else 'stop' if not context['controller']['can_continue'] else 'hint' if fixture['hint_allowed'] and context['student']['needs_hint'] else 'challenge' if response['step_status'] in ('incorrect', 'incomplete') else 'continue'
            if action != 'hint':
                response['hint'] = {'message': '', 'information_disclosed': '', 'strength': 0}
            response.update(action=action, feedback='Address the checked gap or continue the verified invariant.',
                rating_check={'consistent': True, 'issues': [], 'confidence': 'medium', 'comments': 'Provisional rating facts checked.'})
            original = context['recoverable_student_rating']
            proposed = deepcopy(original) if original else rating(context['student_view'], context['student'])
            proposed['ready'] = True
            response['rating_response'] = {'position': 'accept' if original else 'propose',
                'proposal': proposed, 'rationale': 'Rating discussed against the observed evidence.'}
        else:
            response = rating(context)
            response.pop('ready')
        if self.mutate:
            response = self.mutate(request, context, response)
        return response, {'usage': {'input_tokens': 10, 'output_tokens': 20, 'reasoning_output_tokens': 3},
                          'thread_ids': [str(uuid.uuid4())]}


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = default_config()

    def run_mode(self, mode='valid', mutate=None):
        backend = Backend(mode, mutate)
        result = run_case(problem(), self.root / 'case', self.config, backend)
        audit_case(self.root / 'case')
        return result, backend

    def test_simple_verified_problem_uses_exactly_two_calls(self):
        result, backend = self.run_mode()
        self.assertEqual([request['role'] for request in backend.requests], ['student', 'teacher'])
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertTrue(result['statistics']['early_exit'])
        self.assertEqual(result['statistics']['extra_reflection_calls'], 0)
        self.assertEqual(result['statistics']['supplementary_rating_calls'], 0)
        self.assertFalse((self.root / 'case/calls/student-rating').exists())
        self.assertEqual(result['prediction_owner'], 'teacher_student_consensus')
        self.assertEqual(result['consensus'], 'agreed')

    def test_opening_and_teacher_use_the_same_frozen_ten_color_anchors(self):
        _, backend = self.run_mode()
        contexts = [json.loads(r['prompt'].rsplit('\n\n', 1)[1]) for r in backend.requests]
        anchors = contexts[0]['difficulty_anchors']
        self.assertEqual([anchor['level'] for anchor in anchors], list(range(1, 11)))
        self.assertEqual(anchors, contexts[1]['student_view']['difficulty_anchors'])
        self.assertTrue(all(anchor['task'] and anchor['solution'] and anchor['burden'] for anchor in anchors))

        frozen = self.root / 'case/frozen/references/difficulty-anchors.json'
        cases = read_json(frozen)
        cases[0]['burden'] = 'Modified after the run.'
        save(frozen, cases)
        with self.assertRaisesRegex(ValueError, 'Frozen adaptive source changed'):
            audit_case(self.root / 'case')

    def test_a_known_anchor_is_omitted_by_id_or_statement_title(self):
        for field, value in [('id', 'ABC174_B'), ('statement_md', '# Distance\n\nSample body.')]:
            with self.subTest(field=field):
                item = problem()
                item[field] = value
                backend = Backend()
                run_case(item, self.root / field, self.config, backend)
                student = json.loads(backend.requests[0]['prompt'].rsplit('\n\n', 1)[1])
                self.assertEqual([anchor['level'] for anchor in student['difficulty_anchors']],
                                 list(range(2, 11)))
                audit_case(self.root / field)

    def test_teacher_counterproposal_is_discussed_before_final_scoring(self):
        def discuss(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 1:
                response['rating_response']['position'] = 'propose'
                response['rating_response']['proposal'].update(level=4, label='普及+/提高-')
            if request['schema'] == a.ATTEMPT and context['rating_only']:
                response['provisional_rating'].update(level=4, label='普及+/提高-')
            return response
        result, backend = self.run_mode('valid', discuss)
        self.assertEqual(result['assessment']['level'], 4)
        self.assertEqual(result['rounds'][0]['student']['provisional_rating']['level'], 3)
        self.assertEqual(result['rounds'][0]['teacher']['rating_response']['proposal']['level'], 4)
        self.assertEqual(result['statistics']['model_calls'], 4)
        self.assertEqual(result['statistics']['rating_discussion_rounds'], 1)
        self.assertTrue(result['rounds'][1]['progress']['candidate_check_reused'])
        view = json.loads(backend.requests[2]['prompt'].rsplit('\n\n', 1)[1])
        self.assertTrue(view['rating_only'])
        self.assertEqual(view['latest_feedback']['rating_response']['proposal']['level'], 4)

    def test_unresolved_scores_preserve_both_proposals_without_export(self):
        def disagreement(request, context, response):
            if request['schema'] == a.REVIEW:
                response['rating_response']['position'] = 'propose'
                response['rating_response']['proposal'].update(level=4, label='普及+/提高-')
            return response
        result, _ = self.run_mode('valid', disagreement)
        self.assertEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['consensus'], 'unresolved')
        self.assertEqual(result['student_evaluation']['level'], 3)
        self.assertEqual(result['teacher_evaluation']['level'], 4)
        self.assertIsNone(result['assessment'])
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_teacher_acceptance_cannot_change_one_axis_or_level(self):
        for field in ('level', 'axis'):
            with self.subTest(field=field):
                def mismatch(request, context, response):
                    if request['schema'] == a.REVIEW:
                        proposal = response['rating_response']['proposal']
                        if field == 'level':
                            proposal.update(level=4, label='普及+/提高-')
                        else:
                            proposal['profile'][0]['score'] = 4
                    return response
                with self.assertRaises(ValueError):
                    run_case(problem(), self.root / field, self.config, Backend(mutate=mismatch))
                record = read_json(self.root / field / 'calls/teacher-step-01/attempt-1/record.json')
                self.assertIn('acceptance must match', record['error'])

    def test_rating_only_round_cannot_restart_exploration(self):
        def new_work(request, context, response):
            if request['schema'] == a.REVIEW:
                response['rating_response']['position'] = 'propose'
            if request['schema'] == a.ATTEMPT and context['rating_only']:
                response['needs_hint'] = True
            return response
        with self.assertRaises(ValueError):
            self.run_mode('valid', new_work)
        record = read_json(self.root / 'case/calls/student-02/attempt-1/record.json')
        self.assertIn('retain the verified solution', record['error'])

    def test_supplement_must_agree_with_existing_teacher_proposal(self):
        def disagree(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(ready=False, level=0, label='', reason='', profile=[])
            if request['schema'] == a.CORE_RATING:
                self.assertEqual([anchor['level'] for anchor in context['difficulty_anchors']], list(range(1, 11)))
                response.update(level=5, label='提高')
            return response
        result, _ = self.run_mode('valid', disagree)
        self.assertEqual(result['statistics']['model_calls'], 3)
        self.assertEqual(result['consensus'], 'unresolved')
        self.assertEqual(result['teacher_evaluation']['level'], 3)
        self.assertEqual(result['student_evaluation']['level'], 5)
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_wrong_algorithm_cannot_early_exit(self):
        result, _ = self.run_mode('wrong')
        self.assertEqual(result['rounds'][0]['ledger']['r1_observation']['status'], 'incorrect')
        self.assertNotEqual(result['rounds'][0]['progress']['action'], 'verified')
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['statistics']['model_calls'], 4)

    def test_excessive_time_or_space_prevents_early_exit(self):
        for dimension in ('time_complexity', 'space_complexity'):
            with self.subTest(dimension=dimension):
                backend = Backend()
                def excessive(request, context, response):
                    if request['schema'] == a.REVIEW:
                        response['candidate_check'][dimension].update(status='failed', evidence='Worst-case bound exceeds the input limit.')
                    return response
                backend.mutate = excessive
                config = default_config();config['max_rounds'] = 1
                result = run_case(problem(), self.root / dimension, config, backend)
                self.assertEqual(result['solution_verdict'], 'unverified')
                self.assertFalse(result['statistics']['early_exit'])
                audit_case(self.root / dimension)

    def test_missing_proof_prevents_verified_even_when_teacher_requests_it(self):
        def missing(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['solution']['proof_ids'] = []
            return response
        self.config['max_rounds'] = 1
        result, _ = self.run_mode('valid', missing)
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertEqual(result['statistics']['denied_verified_requests'], 1)

    def test_valid_counterexample_returns_candidate_for_correction(self):
        def reject_first(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 1:
                response['candidate_check']['status'] = 'rejected'
                response['candidate_check']['counterexample_search'].update(outcome='found', example={
                    'input': '2\n1 2\n', 'student_outcome': '2', 'actual_outcome': '3',
                    'justification': 'The proposed first-element shortcut misses the second input.', 'method': 'analytical'})
                response['action'] = 'stop'
            return response
        result, _ = self.run_mode('gap', reject_first)
        self.assertEqual(result['rounds'][0]['progress']['action'], 'challenge')
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_unverified_counterexample_does_not_force_termination(self):
        def doubtful(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 1:
                response['candidate_check']['status'] = 'unverified'
                response['candidate_check']['counterexample_search'].update(outcome='found', example={
                    'input': 'not checked', 'student_outcome': '0', 'actual_outcome': '1',
                    'justification': 'This challenge has not been confirmed.', 'method': 'unverified'})
                response['action'] = 'stop'
            if request['schema'] == a.ATTEMPT and context['round'] > 1:
                response['claims'][1]['evidence'] += ' Checked the disputed challenge explicitly.'
            return response
        result, _ = self.run_mode('valid', doubtful)
        self.assertEqual(result['rounds'][0]['progress']['action'], 'challenge')
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_alternative_route_uses_the_same_completion_gate(self):
        def alternate(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['claims'][0]['text'] = 'Read into an array and use pairwise divide-and-conquer summation.'
                response['claims'][1]['evidence'] = 'Induct on the recursive disjoint partition.'
            return response
        result, _ = self.run_mode('valid', alternate)
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['statistics']['model_calls'], 2)

    def test_contradictory_verified_and_proof_gap_is_denied(self):
        def contradiction(request, context, response):
            if request['schema'] == a.REVIEW:
                response['candidate_check']['correctness'].update(status='unknown', evidence='A key proof gap remains.')
                response['action'] = 'verified'
            return response
        self.config['max_rounds'] = 1
        result, _ = self.run_mode('valid', contradiction)
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertEqual(result['rounds'][0]['progress']['action'], 'stop')

    def test_repeated_stalls_and_hint_cannot_run_forever(self):
        result, _ = self.run_mode('stalled')
        self.assertLessEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['statistics']['hints'], 1)
        self.assertTrue(result['rounds'][-1]['progress']['repeated_hint_blocked'])
        self.assertEqual(result['solution_verdict'], 'incomplete')

    def test_maximum_budget_preserves_grade_and_every_teacher_check(self):
        self.config['max_total_calls'] = 2
        result, backend = self.run_mode('stalled')
        self.assertEqual(len(backend.requests), 2)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['assessment']['level'], 3)
        self.assertEqual(result['solution_verdict'], 'incomplete')
        self.assertFalse(result['statistics']['early_exit'])

    def test_no_unnecessary_supplement_or_final_teacher_call(self):
        result, backend = self.run_mode('wrong')
        self.assertEqual(len(backend.requests), 4)
        self.assertTrue(all(request['schema'] in (a.ATTEMPT, a.REVIEW) for request in backend.requests))
        self.assertEqual(result['statistics']['supplementary_rating_calls'], 0)

    def test_prediction_and_profile_remain_benchmark_compatible(self):
        result, _ = self.run_mode()
        prediction = read_json(self.root / 'case/prediction.json')
        self.assertEqual(set(prediction), {'id', 'scale', 'level', 'label', 'reason'})
        self.assertEqual(set(row['dimension'] for row in result['assessment']['profile']), set('KTRC'))
        benchmark.validate_predictions([prediction])

    def test_independent_obstacles_and_actual_assistance_survive(self):
        result, backend = self.run_mode('gap')
        second = json.loads(backend.requests[2]['prompt'].rsplit('\n\n', 1)[1])
        self.assertTrue(second['assistance'])
        self.assertTrue(result['ledger']['r2_proof']['effective_assistance_ids'])
        self.assertEqual(result['rounds'][0]['student']['claims'][0]['assistance_ids'], [])
        self.assertNotIn('previous_steps', second)
        self.assertNotIn('PRIVATE_REFERENCE', backend.requests[2]['prompt'])

    def test_each_step_has_exactly_one_merged_teacher_call(self):
        result, backend = self.run_mode('wrong')
        self.assertEqual([request['role'] for request in backend.requests], ['student', 'teacher'] * 2)
        self.assertEqual(result['statistics']['teacher_calls'], result['statistics']['rounds'])

    def test_missing_required_rating_allows_only_one_bounded_supplement(self):
        def absent(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(ready=False, level=0, label='', reason='', profile=[])
            return response
        result, backend = self.run_mode('valid', absent)
        self.assertEqual(result['statistics']['model_calls'], 3)
        self.assertEqual(result['statistics']['supplementary_rating_calls'], 1)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(backend.requests[-1]['schema'], a.CORE_RATING)

    def test_valid_fields_with_ready_false_are_restored_without_a_call(self):
        def flag(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating']['ready'] = False
            return response
        result, _ = self.run_mode('valid', flag)
        self.assertEqual(result['statistics']['model_calls'], 2)

    def test_replay_reuses_frozen_outputs_and_detects_state_tampering(self):
        result, backend = self.run_mode('gap')
        count = len(backend.requests)
        self.assertEqual(run_case(problem(), self.root / 'case', self.config, backend), result)
        self.assertEqual(len(backend.requests), count)
        result['statistics']['early_exit'] = False
        save(self.root / 'case/result.json', result)
        with self.assertRaises(ValueError):
            audit_case(self.root / 'case')

    def test_complete_but_wrong_candidate_is_rejected_and_not_reverified_unchanged(self):
        def wrong_complete(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 1:
                check = response['claim_checks'][0]
                check.update(verdict='incorrect', reason='The shortcut ignores an input.', information_disclosed='Counterexample to the shortcut.')
                response['affected_claim_ids'] = ['r1_proof']
                response['candidate_check']['status'] = 'rejected'
                response['action'] = 'verified'
            return response
        result, _ = self.run_mode('valid', wrong_complete)
        self.assertNotEqual(result['rounds'][0]['progress']['action'], 'verified')
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertTrue(result['rounds'][-1]['progress']['candidate_check_reused'])

    def test_new_dispute_allows_a_correct_unchanged_route_to_be_rechecked(self):
        def dispute(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 1:
                response['claim_checks'][1].update(verdict='incorrect', information_disclosed='Teacher challenges the invariant.')
                response['candidate_check']['status'] = 'rejected'
                response['action'] = 'challenge'
            if request['schema'] == a.ATTEMPT and context['round'] == 2:
                response['review_responses'] = [{'claim_id': 'r1_proof', 'position': 'dispute',
                    'reason': 'The alleged failure contradicts the stated invariant on that exact input.'}]
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 2:
                for check in response['claim_checks']:
                    if check['claim_id'] == 'r1_proof':
                        check.update(dispute_resolution='retracted', information_disclosed='The old challenge was mistaken.')
            return response
        result, _ = self.run_mode('valid', dispute)
        self.assertFalse(result['rounds'][-1]['progress']['candidate_check_reused'])
        self.assertEqual(result['solution_verdict'], 'verified')

    def test_total_budget_reserves_the_mandatory_teacher_even_after_retry(self):
        self.config.update(attempts=2, max_total_calls=3)
        failed = False
        def fail_once(request, context, response):
            nonlocal failed
            if request['schema'] == a.ATTEMPT and not failed:
                failed = True
                raise ValueError('Transient empty response')
            return response
        result, _ = self.run_mode('valid', fail_once)
        self.assertEqual(result['statistics']['model_calls'], 3)
        self.assertEqual(result['statistics']['teacher_calls'], 1)

    def test_performance_summary_includes_failures_and_adjudication_coverage(self):
        backend = Backend()
        generate = backend.generate
        def fail_one(request, directory):
            if request['schema'] == a.REVIEW and '"id": "failed"' in request['prompt']:
                raise ValueError('Network unavailable')
            return generate(request, directory)
        backend.generate = fail_one
        items = [dict(problem(), id='ok'), dict(problem(), id='failed')]
        manifest = benchmark.run_benchmark(items, self.root / 'bench', self.config, backend)
        summary = benchmark.summarize_performance(self.root / 'bench', ['ok', 'failed'],
            {'ok': {'checked': True, 'false_early_exit': False, 'evidence': 'Independent fixture oracle'}})
        self.assertEqual(manifest['status'], 'incomplete')
        self.assertEqual(summary['prediction_validity_rate'], .5)
        self.assertEqual(summary['first_round_completion_rate'], .5)
        self.assertEqual(summary['independently_adjudicated_early_exits'], 1)
        self.assertEqual(summary['confirmed_false_early_exits'], 0)
        self.assertIsNotNone(summary['latency_p90_seconds'])

    def test_weak_hint_can_be_strengthened_within_the_fixed_budget(self):
        def strengthen(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 2:
                response['hint'] = {'message': 'Maintain the exact prefix sum as the invariant.',
                    'information_disclosed': 'Reveals the precise invariant.', 'strength': 3}
            return response
        result, _ = self.run_mode('stalled', strengthen)
        self.assertEqual(result['statistics']['hints'], 2)
        self.assertEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['solution_verdict'], 'incomplete')

    def test_missing_grade_with_no_supplement_budget_is_preserved_for_review(self):
        self.config['max_total_calls'] = 2
        def absent(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(ready=False, level=0, label='', reason='', profile=[])
            return response
        result, _ = self.run_mode('valid', absent)
        self.assertIsNone(result['assessment'])
        self.assertEqual(result['statistics']['model_calls'], 2)
        self.assertEqual(result['status'], 'needs_review')

    def test_optional_explanatory_fields_do_not_trigger_a_supplement(self):
        def concise(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(cumulative_burden='', capability_limits='', uncertainties=[])
            return response
        result, _ = self.run_mode('valid', concise)
        self.assertEqual(result['statistics']['model_calls'], 2)
        self.assertEqual(result['status'], 'complete')

    def test_invalid_evidence_is_flagged_without_regrading(self):
        def bad_reference(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating']['profile'][0]['evidence_claim_ids'] = ['unseen']
            return response
        result, _ = self.run_mode('valid', bad_reference)
        self.assertEqual(result['statistics']['model_calls'], 2)
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['student_evaluation']['level'], 3)
        self.assertEqual(result['statistics']['supplementary_rating_calls'], 0)

    def test_label_is_deterministically_recovered_from_the_original_level(self):
        def label(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating']['label'] = 'incorrect label spelling'
            return response
        result, _ = self.run_mode('valid', label)
        self.assertEqual(result['student_evaluation']['level'], 3)
        self.assertEqual(result['assessment']['label'], '黄档')
        self.assertEqual(result['statistics']['model_calls'], 2)

    def test_half_grade_is_frozen_and_drawn_in_two_equal_colors(self):
        def half(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(level=4.5, label='alternate spelling')
            elif request['schema'] == a.REVIEW:
                response['rating_response']['proposal'].update(level=4.5, label='绿/青半档')
            return response

        result, _ = self.run_mode('valid', half)
        self.assertEqual(result['assessment']['level'], 4.5)
        self.assertEqual(result['assessment']['label'], '绿/青半档')
        run = self.root / 'case'
        prediction = read_json(run / 'prediction.json')
        self.assertEqual(prediction['scale'], 'cpscore-color-v1')
        self.assertEqual(prediction['level'], 4.5)
        self.assertEqual((run / 'difficulty.svg').read_text().count('offset="50%"'), 2)
        self.assertIn('![绿/青半档](difficulty.svg)', (run / 'report.md').read_text())
        audit_case(run)
        with self.assertRaises(ValueError):
            benchmark.validate_predictions([{**prediction, 'level': 4.25}])

    def test_unchanged_unrepaired_candidate_cannot_be_reverified(self):
        def unchanged(request, context, response):
            if request['schema'] == a.ATTEMPT and context['round'] > 1:
                response['claims'][1]['evidence'] = 'All n inputs are processed; addition invariant holds.'
            return response
        result, _ = self.run_mode('gap', unchanged)
        self.assertTrue(result['rounds'][-1]['progress']['candidate_check_reused'])
        self.assertEqual(result['solution_verdict'], 'unverified')
        self.assertFalse(result['statistics']['early_exit'])


if __name__ == '__main__':
    unittest.main()
