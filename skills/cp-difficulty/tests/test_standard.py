"""Two-stage Teacher evaluation through single, batch and audit entry points."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adaptive as a
import benchmark
from model_backend import ExhaustedAttempts, read_json, save, transport_failure
import teacher_student as runner
from test_adaptive import Backend, problem, rating


class TeacherBackend(Backend):
    def generate(self, request, directory):
        self.requests.append(request)
        phase = directory.parent.name
        if phase == 'teacher-blind':
            response = dict(entry_point='Prefix invariant', possible_route='Accumulate in order',
                            obstacles=[], open_questions=['Check overflow'])
        elif phase == 'teacher-final-rating':
            response = dict(rating=dict(rating({}), reference_range=[3, 3], reference_override_reason=''),
                confidence='medium', route_status='sufficient', blind_comparison='Overflow excluded.',
                route_steps=[dict(step='Accumulate', difficulty='Short proof')])
        else:
            raise AssertionError(phase)
        if self.mutate:
            self.mutate(response)
        return response, dict(thread_ids=[phase], usage={'input_tokens': 9, 'output_tokens': 4})


class StandardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.case = self.root / 'standard'
        self.backend = TeacherBackend()

    def run_standard(self, config=None, item=None):
        result = runner.run_case(item or problem(), self.case, config, self.backend)
        self.assertEqual(runner.audit_case(self.case)['status'], 'pass')
        return result

    def test_two_fresh_sessions_and_resume(self):
        result = self.run_standard()
        blind, final = self.backend.requests
        self.assertEqual([r['role'] for r in self.backend.requests], ['teacher', 'teacher'])
        self.assertEqual((blind['schema'], final['schema']), (a.BLIND, a.STANDARD_FINAL))
        self.assertEqual(json.loads(blind['prompt'].rsplit('\n\n', 1)[1]), runner.student_material(problem()))
        for private in ['PRIVATE_REFERENCE', 'iostream', 'coding_metrics', 'confirmed_experience',
                        'supervised-sum', '组合参考档', 'CPscore']:
            self.assertNotIn(private, blind['prompt'])
        context = json.loads(final['prompt'].rsplit('\n\n', 1)[1])
        self.assertEqual(context['problem'], problem())
        self.assertTrue(context['confirmed_experience'])
        self.assertEqual(context['blind_reading'], read_json(self.case / 'teacher-blind.json'))
        self.assertEqual(context['blind_reading'], result['teacher_blind'])
        self.assertIn('全组合参考档', final['prompt'])
        self.assertNotIn('监督轨迹与事后偏差', final['prompt'])
        self.assertEqual(result['config']['mode'], 'standard')
        self.assertEqual(result['solution_verdict'], 'not_attempted')
        self.assertEqual(result['statistics']['student_calls'], 0)
        self.assertEqual(result['statistics']['rating_discussion_rounds'], 0)
        self.assertEqual(result['statistics']['performance']['stages']['teacher_prepare']['calls'], 1)
        self.assertEqual(result['statistics']['usage']['input_tokens'], 18)
        self.assertIn('Overflow excluded.', (self.case / 'report.md').read_text())
        self.assertEqual(self.run_standard({'teacher': runner.default_config()['teacher']}), result)
        with self.assertRaisesRegex(ValueError, 'Resume refused'):
            self.run_standard({'mode': 'deep'})
        self.assertEqual(len(self.backend.requests), 2)

    def test_reused_session_blocks_publication(self):
        generate = self.backend.generate
        def reused(*args):
            response, transport = generate(*args)
            return response, dict(transport, thread_ids=['same'])
        self.backend.generate = reused
        with self.assertRaisesRegex(ValueError, 'reused'):
            self.run_standard()
        self.assertFalse((self.case / 'prediction.json').exists())

    def test_audit_rejects_tampering(self):
        self.run_standard()
        for path, key, replacement in [
            ('teacher-blind.json', 'entry_point', 'changed'),
            ('calls/teacher-final-rating/request.json', 'prompt', 'changed'),
            ('calls/teacher-final-rating/attempt-1/record.json', 'thread_ids', ['teacher-blind']),
            ('calls/teacher-final-rating/attempt-1/record.json', 'started_unix', 0),
            ('result.json', 'rounds', [{}]),
        ]:
            with self.subTest(path=path):
                original = read_json(self.case / path)
                save(self.case / path, dict(original, **{key: replacement}))
                with self.assertRaises(ValueError):
                    runner.audit_case(self.case)
                save(self.case / path, original)

    def test_unsupported_rating_is_not_published(self):
        for kind in ('unready', 'route', 'evidence', 'floor', 'missing_std'):
            with self.subTest(kind=kind):
                self.case = self.root / kind
                item = problem()
                if kind == 'missing_std':
                    del item['solutions'][0]['std']
                def invalidate(response):
                    if 'rating' not in response:
                        return
                    if kind == 'unready':
                        response['rating'].update(ready=False, level=0)
                    elif kind == 'route':
                        response['route_status'] = 'insufficient'
                    elif kind == 'evidence':
                        response['route_steps'] = []
                    elif kind == 'floor':
                        response['rating'].update(level=1, reference_override_reason='Easy')
                self.backend.mutate = invalidate
                result = self.run_standard(item=item)
                self.assertEqual(result['status'], 'needs_review')
                self.assertIsNone(result['assessment'])
                self.assertFalse((self.case / 'prediction.json').exists())

    def test_missing_program_can_use_unknown_c(self):
        item = problem()
        del item['solutions'][0]['std']
        def unknown(response):
            if 'rating' in response:
                response['rating']['profile'][-1]['score'] = 0
        self.backend.mutate = unknown
        self.assertEqual(self.run_standard(item=item)['status'], 'complete')

    def test_table_correction_preserves_raw_response(self):
        def misread(response):
            if 'rating' in response:
                response['rating'].update(level=5, reference_range=[5, 5])
        self.backend.mutate = misread
        result = self.run_standard()
        self.assertEqual(result['teacher_final']['rating']['level'], 5)
        self.assertEqual(result['assessment']['level'], 3)
        self.assertEqual(read_json(self.case / 'prediction.json')['level'], 3)

    def test_attempt_limit_reserves_final_and_does_not_reset(self):
        def fail_first(response):
            if len(self.backend.requests) == 1:
                raise ValueError('Simulated failure')
        self.backend.mutate = fail_first
        config = dict(attempts=3, max_total_calls=2)
        for _ in range(2):
            with self.assertRaisesRegex(ExhaustedAttempts, 'teacher-blind'):
                self.run_standard(config)
        self.assertEqual(len(self.backend.requests), 1)
        self.assertFalse((self.case / 'prediction.json').exists())
        self.backend.requests.clear()
        self.case = self.root / 'retry'
        self.assertEqual(self.run_standard(dict(attempts=3, max_total_calls=3))['statistics']['teacher_calls'], 3)

    def test_modes_and_performance(self):
        self.run_standard()
        other = self.root / 'deep'
        runner.run_case(problem(), other, {'mode': 'deep'}, Backend())
        for paths in [(self.case, other), (other, self.case)]:
            comparison = benchmark.compare_performance(*paths)
            self.assertEqual(sorted(b['total'] for b in comparison['call_budget_contracts']), [2, 9])
            self.assertFalse(comparison['models_and_materials_and_budgets_matched'])
        for invalid in ({'mode': 'quick'}, {'mode': 'deep', 'max_total_calls': 4}, {'max_total_calls': 1}):
            with self.assertRaises(ValueError):
                runner.validate_config(invalid)

    def test_cli_and_batch_mode_selection(self):
        source = self.root / 'problem.json'
        source.write_text(json.dumps(problem()))
        config = self.root / 'config.json'
        save(config, {'mode': 'standard'})
        batch = self.root / 'batch'
        with patch('model_backend.CodexBackend', return_value=self.backend), redirect_stdout(io.StringIO()):
            with patch.object(sys, 'argv', ['single', '--input', str(source), '--out', str(self.case)]):
                self.assertEqual(runner.main(), 0)
            with patch.object(sys, 'argv', ['batch', 'run', '--inputs', str(source), '--out', str(batch)]):
                self.assertEqual(benchmark.main(), 0)
        self.assertEqual(read_json(batch / 'run.json')['config']['mode'], 'standard')
        deep = self.root / 'deep'
        with patch('model_backend.CodexBackend', return_value=Backend()), redirect_stdout(io.StringIO()):
            with patch.object(sys, 'argv', ['batch', 'run', '--inputs', str(source), '--out', str(deep),
                                           '--config', str(config), '--mode', 'deep']):
                self.assertEqual(benchmark.main(), 0)
        self.assertEqual(read_json(deep / 'run.json')['config']['mode'], 'deep')

    def test_diagnostics_survive_failure_and_do_not_disclose_logs(self):
        warning = 'WARNING: PATH aliases: Operation not permitted'
        self.assertNotIn('permission denied', transport_failure({}, warning, 90))
        self.assertIn('after thread.started', transport_failure({'thread_ids': ['a']}, '', 90))
        error = 'Error: failed to initialize in-process app-server client: Operation not permitted SECRET'
        def fail(response):
            raise ValueError(transport_failure({'exit_code': 1}, error))
        self.backend.mutate = fail
        manifest = benchmark.run_benchmark([problem()], self.root, {}, self.backend)
        message = manifest['failures'][problem()['id']]
        for text in ['teacher-blind', 'before thread.started', 'app-server initialization', 'permission denied']:
            self.assertIn(text, message)
        self.assertNotIn('SECRET', message)
