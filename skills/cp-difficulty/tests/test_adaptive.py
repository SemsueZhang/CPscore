"""Early-exit and bounded adaptive scheduling through normal entry points."""
from copy import deepcopy
from itertools import product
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
        'required_knowledge': [{'name': '线段树', 'reason': 'Synthetic K3 fixture'}],
        'profile': [{'dimension': key, 'score': 3 if key == 'K' else 2,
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
            response.update(action=action, feedback='Address the checked gap or continue the verified invariant.')
        elif request['schema'] == a.PRELIMINARY:
            response = {'rating': rating(context), 'route': 'PRIVATE_ROUTE: iterate over the input.',
                        'expected_bottlenecks': ['Maintain an exact sum.']}
        elif request['schema'] == a.DISCUSSION:
            response = {'difficulty_evidence': 'The exact prefix proof was checked.',
                        'detours': 'A sorting detour would be avoidable.',
                        'response_to_teacher': 'The preliminary assessment fits the trace.'}
        elif request['schema'] == a.FINAL_RATING:
            response = {'rating': rating(context), 'rating_check': {'consistent': True, 'issues': [],
                        'confidence': 'medium', 'comments': 'Checked the simplest route and the trace.'},
                        'route_status': 'sufficient', 'route_steps': [{'step': 'Read and sum',
                        'difficulty': 'Basic invariant.', 'student_evidence': 'Prefix sum was observed.'}],
                        'student_summary': 'Verified the invariant in the trace.',
                        'detour_assessment': 'Sorting is an avoidable detour.',
                        'discussion_summary': 'Compared the reported bottlenecks with the reference.',
                        'adjustment': 'retained',
                        'adjustment_reason': 'The simplest full route supports the preliminary grade.'}
        else:
            raise AssertionError('Unexpected schema')
        if request['schema'] in (a.PRELIMINARY, a.FINAL_RATING):
            response['rating'].update(reference_range=[3, 3], reference_override_reason='')
        if self.mutate:
            response = self.mutate(request, context, response)
        return response, {'usage': {'input_tokens': 10, 'output_tokens': 20, 'reasoning_output_tokens': 3},
                          'thread_ids': [str(uuid.uuid4())]}


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = default_config('deep')

    def run_mode(self, mode='valid', mutate=None):
        backend = Backend(mode, mutate)
        result = run_case(problem(), self.root / 'case', self.config, backend)
        audit_case(self.root / 'case')
        return result, backend

    def test_verified_case_keeps_blind_exploration_and_one_final_rating(self):
        result, backend = self.run_mode()
        self.assertEqual([req['schema'] for req in backend.requests],
                         [a.PRELIMINARY, a.ATTEMPT, a.REVIEW, a.DISCUSSION, a.FINAL_RATING])
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertTrue(result['statistics']['early_exit'])
        self.assertEqual(result['prediction_owner'], 'teacher')
        for request in (backend.requests[1], backend.requests[2], backend.requests[3]):
            self.assertNotIn('PRIVATE_ROUTE', request['prompt'])
        self.assertNotIn('teacher_preliminary_scores', backend.requests[1]['prompt'])
        self.assertNotIn('provisional_rating', backend.requests[2]['prompt'])
        self.assertNotIn('PRIVATE_REFERENCE', backend.requests[3]['prompt'])
        self.assertIn('teacher_preliminary_scores', backend.requests[3]['prompt'])
        self.assertIn('PRIVATE_ROUTE', backend.requests[4]['prompt'])
        initial = json.loads(backend.requests[0]['prompt'].rsplit('\n\n', 1)[1])
        final = json.loads(backend.requests[4]['prompt'].rsplit('\n\n', 1)[1])
        self.assertTrue(initial['confirmed_experience'])
        self.assertEqual(final['confirmed_experience'], initial['confirmed_experience'])

    def test_axis_criteria_reach_all_deep_ratings_without_case_anchors(self):
        _, backend = self.run_mode()
        for req in backend.requests:
            if req['schema'] not in (a.PRELIMINARY, a.ATTEMPT, a.FINAL_RATING):
                continue
            self.assertIn('### T 的判定', req['prompt'])
            self.assertIn('### C 的判定', req['prompt'])
            self.assertIn('‘T 的判定’ in the T/R explanations', req['prompt'])
            self.assertIn('‘C 的判定’ in C', req['prompt'])
            for lower in range(3, 7):
                self.assertIn(f'T{lower} 与 T{lower + 1}', req['prompt'])
            for source in ('P6776', 'P11436'):
                self.assertNotIn(source, req['prompt'])

    def test_rating_schema_asks_for_evidence_then_axes_then_overall_band(self):
        for schema, field in ((a.STANDARD_FINAL, 'rating'), (a.PRELIMINARY, 'rating'),
                              (a.ATTEMPT, 'provisional_rating'), (a.FINAL_RATING, 'rating')):
            grade = schema['properties'][field]
            axis = grade['properties']['profile']['items']
            for node, earlier, later in ((grade, 'profile', 'level'), (axis, 'explanation', 'score')):
                order = list(node['properties'])
                self.assertLess(order.index(earlier), order.index(later))
                self.assertEqual(node['required'], order)
            self.assertEqual(set(axis['properties']), set(s.GRADE['properties']['profile']['items']['properties']))

    def test_changed_route_recomputes_k_in_deep_discussion_and_final(self):
        def alter(request, context, response):
            if request['schema'] in (a.PRELIMINARY, a.ATTEMPT):
                grade = response.get('rating', response.get('provisional_rating'))
                grade['required_knowledge'][0]['name'] = '可持久化线段树'
            if request['schema'] == a.DISCUSSION:
                for key in ('teacher_preliminary_scores', 'student_blind_rating'):
                    self.assertEqual(context[key]['profile'][0]['score'], 5)
                    self.assertEqual(context[key]['level'], 6)
            if request['schema'] == a.FINAL_RATING:
                response['adjustment'] = 'lowered'
            return response
        result, _ = self.run_mode(mutate=alter)
        self.assertEqual(result['rating_check']['preliminary_knowledge']['K'], 5)
        self.assertEqual(result['rating_check']['knowledge']['K'], 3)
        self.assertEqual(result['teacher_preliminary']['rating']['profile'][0]['score'], 3)
        self.assertEqual(result['assessment']['level'], 3)

    def test_teacher_can_raise_or_lower_rating_without_student_agreement(self):
        for level, direction in ((4, 'raised'), (2, 'lowered')):
            with self.subTest(direction=direction):
                def disagree(request, context, response):
                    if request['schema'] == a.FINAL_RATING:
                        self.assertEqual(context['student_blind_rating']['level'], 3)
                        self.assertEqual(context['teacher_preliminary']['rating']['level'], 3)
                        self.assertIn('detours', context['discussion'])
                        if direction == 'lowered':
                            response['rating']['profile'][0]['score'] = 2
                            response['rating']['required_knowledge'][0]['name'] = '并查集'
                        response['rating']['level'] = level
                        response['rating']['reference_override_reason'] = (
                            'The full route requires one additional nonstandard invariant.'
                            if direction == 'raised' else 'The statement directly supplies the only invariant.')
                        response['adjustment'] = direction
                    return response
                run = self.root / direction
                result = run_case(problem(), run, self.config, Backend(mutate=disagree))
                audit_case(run)
                self.assertEqual(read_json(run / 'prediction.json')['level'], level)
                report = (run / 'report.md').read_text()
                self.assertIn(f'Teacher 最终评级为 {level}', report)
                self.assertNotIn('Student 评级为', report)

    def test_reference_table_uses_the_right_axes_and_unknown_endpoints(self):
        for values, expected in (
            ((1, 1, 1, 1), [1, 1]),
            ((2, 3, 2, 3), [4, 4]),
            ((1, 3, 3, 2), [4, 4]),
            ((1, 4, 3, 2), [4.5, 4.5]),
            ((1, 4, 3, 3), [5, 5]),
            ((2, 4, 3, 2), [5, 5]),
            ((4, 3, 3, 2), [5, 5]),
            ((3, 4, 3, 2), [5.5, 5.5]),
            ((5, 3, 3, 2), [6, 6]),
            ((3, 5, 3, 2), [6.5, 6.5]),
            ((5, 4, 3, 3), [6.5, 6.5]),
            ((3, 4, 5, 3), [7, 7]),
            ((3, 5, 4, 3), [7, 7]),
            ((6, 3, 3, 3), [7, 7]),
            ((3, 6, 3, 3), [7.5, 7.5]),
            ((3, 6, 5, 4), [8, 8]),
            ((2, 3, 3, 4), [4.5, 4.5]),
            ((3, 4, 4, 3), [5.5, 5.5]),
            ((3, 5, 4, 4), [7, 7]),
            ((3, 5, 5, 4), [7.5, 7.5]),
            ((3, 5, 6, 4), [8, 8]),
            ((3, 5, 5, 5), [8, 8]),
            ((4, 5, 5, 4), [7.5, 7.5]),
            ((3, 5, 6, 0), [7.5, 8.5]),
            ((3, 6, 5, 0), [7.5, 8.5]),
            ((3, 4, 4, 0), [5, 8]),
            ((3, 4, 5, 0), [6.5, 8]),
            ((0, 0, 0, 0), [1, 10]),
            ((7, 7, 7, 7), [10, 10]),
        ):
            with self.subTest(values=values):
                self.assertEqual(a.reference_range(dict(zip('KTRC', values))), expected)

    def test_discovery_and_proof_calibration_keeps_original_knowledge_axis(self):
        for r, level in enumerate((7, 7, 7, 7.5, 7.5, 8, 8.5), start=1):
            self.assertEqual(a.reference_range(dict(K=1, T=6, R=r, C=2)), [level, level])
        for k, c in ((1, 2), (1, 3), (2, 2), (2, 3), (3, 2)):
            self.assertEqual(a.reference_range(dict(K=k, T=6, R=4, C=c)), [7.5, 7.5])
            self.assertEqual(a.reference_range(dict(K=6, T=k, R=4, C=c)), [7, 7])
        self.assertEqual(a.reference_range(dict(K=6, T=1, R=5, C=2)), [7, 7])
        self.assertEqual(a.reference_range(dict(K=6, T=1, R=6, C=2)), [7.5, 7.5])

    def test_black_silver_boundary_preserves_neighboring_profiles(self):
        for k in (3, 4):
            for t, r, c, expected in (
                (6, 5, 4, 8), (6, 5, 5, 8.5), (5, 6, 5, 8.5),
                (6, 5, 6, 8.5), (6, 6, 5, 9),
            ):
                profile = dict(K=k, T=t, R=r, C=c)
                self.assertEqual(a.reference_range(profile), [expected, expected], profile)
            self.assertEqual(a.reference_range(dict(K=6, T=k, R=5, C=5)), [8, 8])
            self.assertEqual(a.reference_range(dict(K=6, T=k, R=6, C=5)), [8.5, 8.5])

    def test_complete_table_is_monotone_symmetric_and_respects_floors(self):
        floors = (0, 1, 2, 3, 4, 6, 7, 8)
        coding = (0, 1, 1.5, 2, 3, 4, 5.5, 7)
        seen = set()
        for k, t, r, c in product(range(1, 8), repeat=4):
            profile = dict(K=k, T=t, R=r, C=c)
            low, high = a.reference_range(profile)
            seen.add(low)
            self.assertEqual(low, high)
            self.assertEqual(low, a.reference_range(dict(K=k, T=r, R=t, C=c))[0], profile)
            if k > t:
                swapped = a.reference_range(dict(K=t, T=k, R=r, C=c))[0]
                self.assertTrue(0 <= swapped - low <= 0.5, profile)
            floor = max(floors[k], floors[t], floors[r], coding[c])
            self.assertEqual(a.minimum_level(profile), floor)
            self.assertGreaterEqual(low, floor)
            for axis, score in profile.items():
                if score < 7:
                    higher = dict(profile, **{axis: score + 1})
                    self.assertLessEqual(low, a.reference_range(higher)[0], (profile, axis))
        self.assertEqual(seen, set(a.LEVELS))

    def test_unknown_ranges_cover_exactly_all_completions(self):
        bounds = {}
        for values in product(range(1, 8), repeat=4):
            level = a.reference_range(dict(zip('KTRC', values)))[0]
            for partial in product(*[(0, value) for value in values]):
                lo, hi = bounds.get(partial, (level, level))
                bounds[partial] = min(lo, level), max(hi, level)
        self.assertEqual(len(bounds), 8 ** 4)
        for partial, expected in bounds.items():
            self.assertEqual(a.reference_range(dict(zip('KTRC', partial))), list(expected), partial)

    def test_seventh_grade_in_teacher_student_discussion_and_report(self):
        def highest(request, context, response):
            if request['schema'] in (a.PRELIMINARY, a.ATTEMPT, a.FINAL_RATING):
                grade = response.get('rating', response.get('provisional_rating'))
                for row in grade['profile']:
                    row['score'] = 7
                grade['required_knowledge'][0]['name'] = '一般图最大权匹配'
                grade['level'] = 10
                if 'reference_range' in grade:
                    grade['reference_range'] = [10, 10]
            if request['schema'] == a.DISCUSSION:
                for key in ('student_blind_rating', 'teacher_preliminary_scores'):
                    self.assertEqual([row['score'] for row in context[key]['profile']], [7] * 4)
            return response

        result, _ = self.run_mode(mutate=highest)
        self.assertEqual(result['dialogue_policy_revision'], 21)
        self.assertEqual(result['assessment']['level'], 10)
        self.assertIn('七级判断', (self.root / 'case/report.md').read_text())
        self.assertEqual(s.GRADE['properties']['profile']['items']['properties']['score']['maximum'], 6)
        for invalid in (-1, 8, 2.5, True):
            with self.assertRaises(ValueError):
                a.reference_range(dict(K=1, T=1, R=1, C=invalid))
            grade = rating({})
            grade['profile'][0]['score'] = invalid
            with self.assertRaises(ValueError):
                a.validate(grade, a.DRAFT_RATING)

    def test_override_cannot_bypass_individual_floors(self):
        for axis in 'KTRC':
            grade = rating({})
            grade['profile']['KTRC'.index(axis)]['score'] = 7
            if axis == 'K':
                grade['required_knowledge'][0]['name'] = '一般图最大权匹配'
            grade.update(level=6.5, reference_range=[], reference_override_reason='A shorter proof.')
            with self.assertRaisesRegex(ValueError, '下限'):
                a.validate_preliminary(dict(rating=grade, route='route', expected_bottlenecks=['step']),
                                       {'available': True}, a.knowledge.load_catalog())
            self.assertIsNone(a.student_rating({'provisional_rating': grade}, [], {}, {'available': True}, a.knowledge.load_catalog()))

        def below_floor(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                grade = response['rating']
                grade['profile'][1]['score'] = 7
                grade.update(level=7.5, reference_override_reason='Short implementation.')
                response['adjustment'] = 'raised'
            return response

        result, _ = self.run_mode(mutate=below_floor)
        self.assertEqual(result['status'], 'needs_review')
        self.assertTrue(any('下限' in issue for issue in result['rating_check']['issues']))
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_misread_exact_reference_is_corrected_in_both_phases_and_exported(self):
        def misread(request, context, response):
            if request['schema'] in (a.PRELIMINARY, a.FINAL_RATING):
                grade = response['rating']
                for row, score in zip(grade['profile'], (3, 5, 5, 4)):
                    row['score'] = score
                grade.update(level=8, reference_range=[8, 8], reason='查表为 8',
                             reference_override_reason='This level follows the table.')
            if request['schema'] == a.DISCUSSION:
                self.assertEqual(context['teacher_preliminary_scores']['level'], 7.5)
            if request['schema'] == a.FINAL_RATING:
                initial = context['teacher_preliminary']['rating']
                self.assertEqual(initial['level'], 7.5)
                self.assertEqual(initial['reference_range'], [7.5, 7.5])
                response['adjustment'] = 'raised'
                response['adjustment_reason'] = '查表为 8，因此上调。'
            return response

        result, backend = self.run_mode(mutate=misread)
        self.assertEqual(len(backend.requests), 5)
        self.assertEqual(result['teacher_preliminary']['rating']['level'], 8)
        self.assertEqual(result['teacher_final']['rating']['level'], 8)
        self.assertEqual(result['assessment']['level'], 7.5)
        self.assertEqual(result['rating_check']['adjustment'], 'retained')
        change = {'original': 8, 'corrected': 7.5}
        self.assertEqual(result['rating_check']['preliminary_corrections']['level'], change)
        self.assertEqual(result['rating_check']['corrections']['level'], change)
        prediction = read_json(self.root / 'case/prediction.json')
        self.assertEqual(prediction['level'], 7.5)
        self.assertEqual(prediction['label'], '紫/黑半档')
        report = (self.root / 'case/report.md').read_text()
        self.assertIn('自动校正后的最终评级为 7.5', report)
        self.assertNotIn('查表为 8', report)

    def test_inexact_reference_range_cannot_select_an_unexplained_outlier(self):
        def ambiguous(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                grade = response['rating']
                for row, score in zip(grade['profile'], (3, 6, 5, 0)):
                    row['score'] = score
                grade.update(level=9, reference_range=[9, 9])
                response['adjustment'] = 'raised'
            return response

        result, _ = self.run_mode(mutate=ambiguous)
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['rating_check']['reference_range'], [7.5, 8.5])
        self.assertTrue(any('无法唯一校正' in issue for issue in result['rating_check']['issues']))
        self.assertNotIn('level', result['rating_check']['corrections'])
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_missing_implementation_preserves_the_route_based_choice(self):
        def unknown_c(request, context, response):
            for key in ('rating', 'provisional_rating'):
                if key not in response:
                    continue
                grade = response[key]
                for row, score in zip(grade['profile'], (3, 4, 5, 0)):
                    row['score'] = score
                grade['level'] = 7
                if key == 'rating':
                    grade['reference_range'] = [6.5, 8]
            return response

        item = problem()
        del item['solutions'][0]['std']
        run = self.root / 'no-std'
        result = run_case(item, run, self.config, Backend(mutate=unknown_c))
        audit_case(run)
        self.assertEqual(result['rating_check']['reference_range'], [6.5, 8])
        self.assertEqual(result['assessment']['profile'][-1]['score'], 0)
        self.assertEqual(read_json(run / 'prediction.json')['level'], 7)

    def test_teacher_adjustment_must_match_frozen_preliminary(self):
        def invalid(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                response['rating'].update(level=4,
                    reference_override_reason='The full route needs another invariant.')
            return response
        with self.assertRaises(ValueError):
            self.run_mode('valid', invalid)
        record = read_json(self.root / 'case/calls/teacher-final-rating/attempt-1/record.json')
        self.assertIn('disagrees with the frozen preliminary', record['error'])

    def test_wrong_algorithm_cannot_early_exit(self):
        result, _ = self.run_mode('wrong')
        self.assertEqual(result['rounds'][0]['ledger']['r1_observation']['status'], 'incorrect')
        self.assertNotEqual(result['rounds'][0]['progress']['action'], 'verified')
        self.assertEqual(result['solution_verdict'], 'verified')
        self.assertEqual(result['statistics']['model_calls'], 7)

    def test_excessive_time_or_space_prevents_early_exit(self):
        for dimension in ('time_complexity', 'space_complexity'):
            with self.subTest(dimension=dimension):
                backend = Backend()
                def excessive(request, context, response):
                    if request['schema'] == a.REVIEW:
                        response['candidate_check'][dimension].update(status='failed', evidence='Worst-case bound exceeds the input limit.')
                    return response
                backend.mutate = excessive
                config = default_config('deep');config['max_rounds'] = 1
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
        self.assertEqual(result['statistics']['model_calls'], 5)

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
        self.assertLessEqual(result['statistics']['model_calls'], 9)
        self.assertEqual(result['statistics']['hints'], 1)
        self.assertTrue(result['rounds'][-1]['progress']['repeated_hint_blocked'])
        self.assertEqual(result['solution_verdict'], 'incomplete')

    def test_maximum_budget_preserves_grade_and_every_teacher_check(self):
        self.config['max_total_calls'] = 5
        result, backend = self.run_mode('stalled')
        self.assertEqual(len(backend.requests), 5)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['assessment']['level'], 3)
        self.assertEqual(result['solution_verdict'], 'incomplete')
        self.assertFalse(result['statistics']['early_exit'])

    def test_prediction_and_profile_remain_benchmark_compatible(self):
        result, _ = self.run_mode()
        prediction = read_json(self.root / 'case/prediction.json')
        self.assertEqual(set(prediction), {'id', 'scale', 'level', 'label', 'reason'})
        self.assertEqual(set(row['dimension'] for row in result['assessment']['profile']), set('KTRC'))
        benchmark.validate_predictions([prediction])

    def test_independent_obstacles_and_actual_assistance_survive(self):
        result, backend = self.run_mode('gap')
        second = json.loads(backend.requests[3]['prompt'].rsplit('\n\n', 1)[1])
        self.assertTrue(second['assistance'])
        self.assertTrue(result['ledger']['r2_proof']['effective_assistance_ids'])
        self.assertEqual(result['rounds'][0]['student']['claims'][0]['assistance_ids'], [])
        self.assertNotIn('previous_steps', second)
        self.assertNotIn('PRIVATE_REFERENCE', backend.requests[3]['prompt'])

    def test_each_step_has_exactly_one_teacher_check(self):
        result, backend = self.run_mode('wrong')
        self.assertEqual([req['schema'] for req in backend.requests[1:-2]], [a.ATTEMPT, a.REVIEW] * 2)
        self.assertEqual(result['statistics']['teacher_calls'], result['statistics']['rounds'] + 2)

    def test_interrupted_student_round_keeps_checked_work_and_final_review(self):
        def fail_second_round(request, context, response):
            if request['schema'] == a.ATTEMPT and context['round'] == 2:
                raise ValueError('Output budget reached')
            if request['schema'] == a.FINAL_RATING:
                self.assertEqual(context['exploration_interruption']['round'], 2)
            return response
        result, _ = self.run_mode('stalled', fail_second_round)
        self.assertEqual(result['stop_reason'], 'exploration_call_failed')
        self.assertEqual(result['statistics']['rounds'], 1)
        self.assertEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['status'], 'complete')

    def test_exhausted_retry_slots_keep_checked_rounds_and_final_phases(self):
        self.config.update(attempts=2, max_total_calls=7)

        def fail_second_round(request, context, response):
            if request['schema'] == a.ATTEMPT and context['round'] == 2:
                raise ValueError('Transient failure, retry slots are reserved')
            return response

        result, backend = self.run_mode('stalled', fail_second_round)
        self.assertEqual(result['exploration_interruption']['phase'], 'student-02')
        self.assertEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['status'], 'complete')
        count = len(backend.requests)
        self.assertEqual(run_case(problem(), self.root / 'case', self.config, backend), result)
        self.assertEqual(len(backend.requests), count)

    def test_failed_teacher_check_excludes_the_unchecked_student_round(self):
        def fail_second_check(request, context, response):
            if request['schema'] == a.REVIEW and context['student_view']['round'] == 2:
                raise ValueError('Teacher transport failed')
            if request['schema'] == a.FINAL_RATING:
                self.assertEqual(context['exploration_interruption']['role'], 'teacher')
                self.assertEqual(len(context['student_rounds']), 1)
            return response

        result, _ = self.run_mode('stalled', fail_second_check)
        self.assertEqual(result['exploration_interruption']['phase'], 'teacher-step-02')
        self.assertTrue((self.root / 'case/snapshots/student-02.json').is_file())
        self.assertFalse((self.root / 'case/snapshots/checked-02.json').exists())
        self.assertEqual(result['status'], 'complete')

    def test_grading_phases_retry_within_the_total_budget(self):
        self.config.update(attempts=2, max_total_calls=8)
        failed = []

        def fail_each_phase(request, context, response):
            schema = request['schema']
            if schema in (a.PRELIMINARY, a.DISCUSSION, a.FINAL_RATING) and schema not in failed:
                failed.append(schema)
                raise ValueError('Transient grading outage')
            return response

        result, _ = self.run_mode('valid', fail_each_phase)
        self.assertEqual(failed, [a.PRELIMINARY, a.DISCUSSION, a.FINAL_RATING])
        self.assertEqual(result['statistics']['model_calls'], 8)
        self.assertEqual(result['status'], 'complete')

    def test_audit_orders_double_digit_attempts_numerically(self):
        self.config.update(max_rounds=1, attempts=10, max_total_calls=14)
        failures = 0

        def fail_nine_times(request, context, response):
            nonlocal failures
            if request['schema'] == a.PRELIMINARY and failures < 9:
                failures += 1
                raise ValueError('Transient grading outage')
            return response

        result, _ = self.run_mode('valid', fail_nine_times)
        self.assertEqual(failures, 9)
        self.assertEqual(result['statistics']['model_calls'], 14)

    def test_unready_teacher_rating_cannot_be_exported(self):
        def unavailable(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                response['rating']['ready'] = False
                response['adjustment'] = 'unavailable'
            return response

        result, _ = self.run_mode('valid', unavailable)
        self.assertIsNone(result['assessment'])
        self.assertEqual(result['status'], 'needs_review')
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_recovers_completed_transport_with_unrecorded_duration(self):
        backend = Backend()
        generate = backend.generate

        def crash_after_student_response(request, directory):
            response, transport = generate(request, directory)
            if request['schema'] == a.ATTEMPT:
                save(directory / 'response.json', response)
                save(directory / 'transport.json', dict(transport, exit_code=0, turn_completed=True, tool_types=[]))
                raise KeyboardInterrupt
            return response, transport

        backend.generate = crash_after_student_response
        run = self.root / 'case'
        with self.assertRaises(KeyboardInterrupt):
            run_case(problem(), run, self.config, backend)
        record_path = run / 'calls/student-01/attempt-1/record.json'
        record = read_json(record_path)
        del record['elapsed_seconds'], record['finished_unix']
        save(record_path, record)
        backend.generate = generate
        result = run_case(problem(), run, self.config, backend)
        audit_case(run)
        self.assertTrue(read_json(record_path)['recovered_after_interruption'])
        self.assertEqual(result['statistics']['performance']['calls_without_duration'], 1)
        self.assertEqual(result['statistics']['model_calls'], 5)
        self.assertEqual(result['status'], 'complete')

    def test_audit_checks_report_status_and_graphic(self):
        self.run_mode()
        root = self.root / 'case'
        for filename in ('report.md', 'status.json', 'difficulty.svg'):
            with self.subTest(filename=filename):
                path = root / filename
                original = path.read_bytes()
                path.write_bytes(b'{}')
                with self.assertRaises(ValueError):
                    audit_case(root)
                path.write_bytes(original)
        audit_case(root)

    def test_missing_student_rating_does_not_block_teacher_final(self):
        def absent(request, context, response):
            if request['schema'] == a.ATTEMPT:
                response['provisional_rating'].update(ready=False, level=0, label='', reason='', profile=[])
            elif request['schema'] == a.DISCUSSION:
                self.assertIsNone(context['student_blind_rating'])
            return response
        result, _ = self.run_mode('valid', absent)
        self.assertEqual(result['statistics']['model_calls'], 5)
        self.assertEqual(result['status'], 'complete')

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
        self.config.update(attempts=2, max_total_calls=6)
        failed = False
        def fail_once(request, context, response):
            nonlocal failed
            if request['schema'] == a.ATTEMPT and not failed:
                failed = True
                raise ValueError('Transient empty response')
            return response
        result, _ = self.run_mode('valid', fail_once)
        self.assertEqual(result['statistics']['model_calls'], 6)
        self.assertEqual(result['statistics']['teacher_calls'], 3)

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
        self.assertEqual(result['statistics']['model_calls'], 9)
        self.assertEqual(result['solution_verdict'], 'incomplete')

    def test_insufficient_reference_route_prevents_export(self):
        def absent(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                response['route_status'] = 'insufficient'
            return response
        result, _ = self.run_mode('valid', absent)
        self.assertIsNone(result['assessment'])
        self.assertEqual(result['status'], 'needs_review')
        self.assertFalse((self.root / 'case/prediction.json').exists())

    def test_invalid_final_evidence_is_flagged_without_regrading(self):
        def bad_reference(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                response['rating']['profile'][0]['evidence_claim_ids'] = ['unseen']
            return response
        result, _ = self.run_mode('valid', bad_reference)
        self.assertEqual(result['statistics']['model_calls'], 5)
        self.assertEqual(result['status'], 'needs_review')
        self.assertIsNone(result['assessment'])

    def test_half_grade_is_frozen_and_drawn_in_two_equal_colors(self):
        def half(request, context, response):
            if request['schema'] == a.FINAL_RATING:
                grade = response['rating']
                for row, score in zip(grade['profile'], (3, 5, 5, 4)):
                    row['score'] = score
                grade.update(level=7.5, label='alternate spelling', reference_range=[7.5, 7.5])
                response['adjustment'] = 'raised'
            return response

        result, _ = self.run_mode('valid', half)
        self.assertEqual(result['assessment']['level'], 7.5)
        self.assertEqual(result['assessment']['label'], '紫/黑半档')
        run = self.root / 'case'
        prediction = read_json(run / 'prediction.json')
        self.assertEqual(prediction['scale'], 'cpscore-color-v1')
        self.assertEqual(prediction['level'], 7.5)
        self.assertEqual((run / 'difficulty.svg').read_text().count('offset="50%"'), 2)
        self.assertIn('![紫/黑半档](difficulty.svg)', (run / 'report.md').read_text())
        audit_case(run)
        with self.assertRaises(ValueError):
            benchmark.validate_predictions([{**prediction, 'level': 7.25}])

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
