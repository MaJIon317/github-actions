import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from telegram_notify import cli, engine, rendering, routing, simulation, state, telegram
from telegram_notify.progress import calculate

CONTEXT = dict(repository='example/project', run_id='100', attempt='1', number='12', sha='a' * 40,
               project='Example', url='https://github.com/example/project/actions/runs/100', simulation=True)


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.config = simulation.default_config('Any Project', ['alpha', 'beta'])
        self.state = state.new_state(self.config, CONTEXT)

    def test_generic_custom_stages_and_environment_names(self):
        config = {'project': 'Static Site', 'environments': {'preview': 'Preview'},
                  'stages': [{'id': 'lint', 'label': 'Lint', 'scope': 'shared'},
                             {'id': 'publish', 'label': 'Publish', 'scope': 'environment'}]}
        value = state.new_state(config, CONTEXT)
        state.apply_events(value, [{'stage': 'lint', 'status': 'success'}])
        self.assertEqual(calculate(engine.visible_tasks(config, value, ['preview']))[1], 50)
        state.apply_events(value, [{'stage': 'publish', 'environment': 'preview', 'status': 'success'}])
        body = engine.message(config, CONTEXT, value, ['preview'])
        self.assertIn('Static Site · Deployed', body['text'])
        self.assertIn('100%', body['text'])

    def test_message_scoped_to_attempt_and_plan(self):
        self.state['messages'] = {'opaque': 10}
        self.assertEqual(state.new_state(self.config, dict(CONTEXT, attempt='2'), self.state)['messages'], {})
        self.assertEqual(state.new_state(dict(self.config, project='Other'), CONTEXT, self.state)['messages'], {})
        self.assertEqual(state.new_state(self.config, CONTEXT, self.state)['messages'], {'opaque': 10})

    def test_shared_tasks_count_once(self):
        state.apply_events(self.state, [{'stage': 'tests', 'status': 'success'},
                                       {'stage': 'build', 'status': 'success'}])
        bar, percent, tasks = calculate(engine.visible_tasks(self.config, self.state, ['alpha', 'beta']))
        self.assertEqual(percent, 33)
        self.assertEqual(len(bar), 20)
        self.assertEqual(len(tasks), 6)
        self.assertEqual(calculate(engine.visible_tasks(self.config, self.state, ['alpha']))[1], 50)

    def test_failed_or_skipped_tasks_never_increase_percentage(self):
        for status in ('failure', 'cancelled', 'skipped', 'running'):
            state.apply_events(self.state, [{'stage': 'tests', 'status': status}])
            self.assertEqual(calculate(engine.visible_tasks(self.config, self.state, ['alpha']))[1], 0)

    def test_explicit_deployed_cannot_hide_failed_or_unverified_tasks(self):
        state.apply_events(self.state, [{'environment': 'alpha', 'status': 'deployed'}])
        self.assertEqual(engine.statuses(self.config, self.state, ['alpha'])['alpha'], 'failed')
        state.apply_events(self.state, [{'stage': 'tests', 'status': 'failure'},
                                       {'environment': 'alpha', 'status': 'skipped'}])
        self.assertEqual(engine.statuses(self.config, self.state, ['alpha'])['alpha'], 'failed')

    def test_current_stage_prefers_actually_running_task(self):
        state.apply_events(self.state, [{'stage': 'tests', 'status': 'success'},
                                       {'stage': 'build', 'status': 'success'},
                                       {'stage': 'deployment', 'environment': 'alpha', 'status': 'success'},
                                       {'stage': 'health', 'environment': 'alpha', 'status': 'running'}])
        values = engine.statuses(self.config, self.state, ['alpha', 'beta'])
        self.assertIn('Running Alpha · Health check', engine.current(self.config, self.state, ['alpha', 'beta'], values))

    def test_route_same_chat_and_distinct_topics(self):
        receivers = routing.recipients({'alpha': [{'chat_id': 123}],
                                       'beta': [{'chat_id': '123'}, {'chat_id': 123, 'message_thread_id': 42}]},
                                      ['alpha', 'beta'])
        self.assertEqual(len(receivers), 2)
        self.assertEqual(receivers[0]['envs'], ['alpha', 'beta'])
        self.assertNotEqual(receivers[0]['key'], receivers[1]['key'])

    def test_invalid_topic_rejected(self):
        with self.assertRaises(ValueError):
            routing.recipients({'alpha': [{'chat_id': 123, 'message_thread_id': -1}]}, ['alpha'])

    def test_checkpoint_roundtrip_and_attempt_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'checkpoint')
            state.save_checkpoint(path, CONTEXT, self.state)
            self.assertEqual(state.load_checkpoint(path, CONTEXT), self.state)
            self.assertEqual(state.load_checkpoint(path, dict(CONTEXT, attempt='2')), {})

    def test_html_escaped_and_simulation_marker(self):
        config = dict(self.config, project='<Project & Team>')
        value = state.new_state(config, CONTEXT)
        text = engine.message(config, CONTEXT, value, ['alpha'])['text']
        self.assertIn('&lt;Project &amp; Team&gt;', text)
        self.assertIn('Simulation', text)


class SimulationTest(unittest.TestCase):
    def args(self, **overrides):
        value = dict(mode='dry-run', project='Example', environment='alpha,beta', scenario='success',
                     delay=0, config=None, test_recipient=None, actions_url='https://github.com')
        value.update(overrides)
        return argparse.Namespace(**value)

    def test_every_scenario_is_network_free_in_dry_run(self):
        with patch.object(telegram.urllib.request, 'urlopen', side_effect=AssertionError('Network forbidden')):
            for scenario in simulation.SCENARIOS:
                with self.subTest(scenario=scenario), contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(simulation.run(self.args(scenario=scenario)), 0)
                    self.assertIn('Simulation', output.getvalue())
                    if scenario == 'success':
                        self.assertIn('100%', output.getvalue())

    def test_outcomes_and_percentages(self):
        expected = {'success': ('deployed', 100), 'tests-failure': ('failed', 0),
                    'build-failure': ('failed', 16), 'deployment-failure': ('failed', 33),
                    'health-failure': ('failed', 50), 'partial': ('partial', 83),
                    'cancelled': ('cancelled', 50), 'skipped': ('skipped', 0)}
        config = simulation.default_config('Example', ['alpha', 'beta'])
        for scenario, (status, percent) in expected.items():
            with self.subTest(scenario=scenario):
                frames = list(simulation.frames(config, CONTEXT, scenario))
                final = frames[-1][0]
                self.assertEqual(rendering.overall(engine.statuses(config, final, ['alpha', 'beta']).values()), status)
                self.assertEqual(calculate(engine.visible_tasks(config, final, ['alpha', 'beta']))[1], percent)

    def test_production_secret_never_enables_real_send(self):
        with patch.dict(simulation.os.environ, {'TELEGRAM_DEPLOY_BOT_TOKEN': 'production-secret',
                        'TELEGRAM_DEPLOY_TARGETS': '{"production":[{"chat_id":"customer"}]}',
                        'TELEGRAM_SIMULATION_BOT_TOKEN': ''}), patch.object(telegram.urllib.request, 'urlopen') as api:
            with self.assertRaises(ValueError):
                simulation.run(self.args(mode='send'))
            api.assert_not_called()

    def test_live_simulation_requires_explicit_test_config(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(simulation.os.environ,
                {'TELEGRAM_SIMULATION_BOT_TOKEN': 'test-token'}):
            path = Path(directory) / 'test.json'
            path.write_text('{"recipient":{"chat_id":"test"}}')
            with self.assertRaises(ValueError):
                simulation.run(self.args(mode='send', test_recipient=str(path)))

    @patch.object(telegram.urllib.request, 'urlopen')
    def test_real_transport_send_then_edit_one_message(self, api):
        calls = []
        def response(request, **kwargs):
            method = request.full_url.rsplit('/', 1)[-1]
            body = json.loads(request.data)
            calls.append((method, body))
            result = MagicMock()
            result.__enter__.return_value.read.return_value = b'{"ok":true,"result":{"message_id":701}}'
            return result
        api.side_effect = response
        with tempfile.TemporaryDirectory() as directory, patch.dict(simulation.os.environ,
                {'TELEGRAM_SIMULATION_BOT_TOKEN': 'test-token', 'TELEGRAM_DEPLOY_BOT_TOKEN': 'customer-token'}):
            path = Path(directory) / 'test.json'
            path.write_text('{"simulation":true,"recipient":{"chat_id":"test-only","message_thread_id":42}}')
            self.assertEqual(simulation.run(self.args(mode='send', test_recipient=str(path))), 0)
        self.assertEqual(sum(method == 'sendMessage' for method, _ in calls), 1)
        self.assertGreater(len(calls), 5)
        for method, body in calls:
            self.assertEqual(body['chat_id'], 'test-only')
            self.assertIn('Simulation', body['text'])
            if method == 'editMessageText':
                self.assertEqual(body['message_id'], 701)
                self.assertNotIn('message_thread_id', body)
        self.assertIn('100%', calls[-1][1]['text'])

    def test_error_sends_exactly_one_additional_alert(self):
        calls = []
        def client(token, body, method='sendMessage'):
            calls.append((method, body))
            return {'message_id': 42}
        with tempfile.TemporaryDirectory() as directory, patch.dict(simulation.os.environ,
                {'TELEGRAM_SIMULATION_BOT_TOKEN': 'test-token'}):
            path = Path(directory) / 'test.json'
            path.write_text('{"simulation":true,"recipient":{"chat_id":"test"}}')
            self.assertEqual(simulation.run(self.args(mode='send', scenario='partial', test_recipient=str(path)), client), 0)
        self.assertEqual(sum(method == 'sendMessage' for method, _ in calls), 2)
        self.assertIn('Action required', calls[-1][1]['text'])
        self.assertIn('83%', calls[-1][1]['text'])

    def test_no_new_messages_on_edit_failure(self):
        calls = []
        def client(token, body, method='sendMessage'):
            calls.append(method)
            return {'message_id': 42} if method == 'sendMessage' else None
        with tempfile.TemporaryDirectory() as directory, patch.dict(simulation.os.environ,
                {'TELEGRAM_SIMULATION_BOT_TOKEN': 'test-token'}), contextlib.redirect_stdout(io.StringIO()):
            path = Path(directory) / 'test.json'
            path.write_text('{"simulation":true,"recipient":{"chat_id":"test"}}')
            self.assertEqual(simulation.run(self.args(mode='send', test_recipient=str(path)), client), 1)
        self.assertEqual(calls.count('sendMessage'), 1)

    def test_partial_requires_multiple_environments(self):
        with self.assertRaises(ValueError):
            simulation.run(self.args(environment='alpha', scenario='partial'))

    def test_invalid_delay_rejected(self):
        for delay in (-1, float('nan'), float('inf'), 61):
            with self.assertRaises(ValueError):
                simulation.run(self.args(delay=delay))

    def test_delay_only_between_simulated_events(self):
        with patch.object(simulation.time, 'sleep') as sleep, contextlib.redirect_stdout(io.StringIO()):
            simulation.run(self.args(delay=0.1, scenario='skipped'))
        sleep.assert_called_once_with(0.1)


class ActionTest(unittest.TestCase):
    def test_scoped_state_exports_no_token_or_raw_recipient(self):
        config = simulation.default_config('Reusable', ['preview'])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            env = dict(NOTIFY_CONFIG=json.dumps(config), NOTIFY_TARGETS='{"preview":[{"chat_id":"test-chat"}]}',
                       NOTIFY_TOKEN='secret-token', NOTIFY_STATE='{}', NOTIFY_EVENTS='[]',
                       GITHUB_REPOSITORY='example/repo', GITHUB_RUN_ID='1', GITHUB_RUN_ATTEMPT='1',
                       GITHUB_RUN_NUMBER='1', GITHUB_SHA='a' * 40, GITHUB_SERVER_URL='https://github.com',
                       GITHUB_OUTPUT=str(output))
            with patch.dict(cli.os.environ, env), patch.object(telegram.urllib.request, 'urlopen') as api:
                response = MagicMock()
                response.__enter__.return_value.read.return_value = b'{"ok":true,"result":{"message_id":7}}'
                api.return_value = response
                self.assertEqual(cli.main(['notify', '--operation', 'start']), 0)
            data = output.read_text()
            self.assertNotIn('test-chat', data)
            self.assertNotIn('secret-token', data)
            parsed = state.decode_output([line[6:] for line in data.splitlines() if line.startswith('state=')][-1])
            self.assertEqual(list(parsed['messages'].values()), [7])
            self.assertNotIn('secret-token', json.dumps(parsed))
            self.assertNotIn('test-chat', json.dumps(parsed))

    def test_invalid_config_error_does_not_leak_input(self):
        with patch.dict(cli.os.environ, {'NOTIFY_CONFIG': 'secret-malformed-value'}), contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(cli.main(['notify']), 1)
        self.assertNotIn('secret-malformed-value', log.getvalue())


class UniversalEventsTest(unittest.TestCase):
    def setUp(self):
        self.config = simulation.default_config('Any Project', ['alpha', 'beta'])
        self.value = state.new_state(self.config, CONTEXT)
        state.apply_events(self.value, [{'stage': 'tests', 'status': 'success'},
                                        {'stage': 'build', 'status': 'success'}])

    def test_environment_result_locates_running_failed_stage(self):
        state.apply_events(self.value, [{'stage': 'deployment', 'environment': 'alpha', 'status': 'success'},
                                        {'stage': 'health', 'environment': 'alpha', 'status': 'running'},
                                        {'environment': 'alpha', 'result': 'failure'},
                                        {'environment': 'beta', 'result': 'skipped'}])
        self.assertEqual(self.value['tasks']['deployment:alpha']['status'], 'success')
        self.assertEqual(self.value['tasks']['health:alpha']['status'], 'failure')
        self.assertEqual(calculate(engine.visible_tasks(self.config, self.value, ['alpha', 'beta']))[1], 50)

    def test_environment_outcome_recovers_actual_outputs(self):
        state.apply_events(self.value, [{'environment': 'alpha', 'result': 'failure',
                                        'tasks': {'deployment': 'success', 'health': 'running'}}])
        self.assertEqual(self.value['tasks']['health:alpha']['status'], 'failure')
        self.assertEqual(self.value['tasks']['deployment:alpha']['status'], 'success')

    def test_setup_failure_in_final_marks_first_environment_only(self):
        state.apply_events(self.value, [{'environment': env, 'result': 'skipped'} for env in ['alpha', 'beta']])
        state.finish(self.value, 'failure')
        self.assertEqual(self.value['environments'], {'alpha': 'failed', 'beta': 'skipped'})

    def test_final_success_can_complete_custom_single_stage_plan(self):
        config = {'project': 'Website', 'environments': {'preview': 'Preview'},
                  'stages': [{'id': 'publish', 'label': 'Publish', 'scope': 'environment'}]}
        value = state.new_state(config, CONTEXT)
        state.apply_events(value, [{'stage': 'publish', 'environment': 'preview', 'status': 'success'}])
        state.finish(value, '')
        self.assertEqual(engine.statuses(config, value, ['preview'])['preview'], 'deployed')

    def test_stage_outputs_cannot_regress_confirmed_success(self):
        state.apply_events(self.value, [{'stage': 'deployment', 'environment': 'alpha', 'status': 'success'},
                                        {'environment': 'alpha', 'result': 'cancelled',
                                         'tasks': {'deployment': 'running'}}])
        self.assertEqual(self.value['tasks']['deployment:alpha']['status'], 'success')

    def test_completed_checkpoint_survives_cancelled_step_outcome(self):
        state.apply_events(self.value, [{'environment': 'alpha', 'result': 'success'},
                                        {'environment': 'alpha', 'result': 'cancelled'}])
        self.assertEqual(self.value['environments']['alpha'], 'deployed')

    def test_disabled_tasks_remain_excluded_after_events(self):
        config = {**self.config, 'disabled_environments': ['beta']}
        value = state.new_state(config, CONTEXT)
        state.apply_events(value, [{'stage': 'deployment', 'environment': 'beta', 'status': 'skipped'}])
        self.assertIs(value['tasks']['deployment:beta']['required'], False)
        self.assertEqual(len(engine.visible_tasks(config, value, ['beta'])), 2)

    def test_finalization_failure_not_hidden_by_all_successful_tasks(self):
        state.apply_events(self.value, [{'environment': 'alpha', 'result': 'success'},
                                        {'environment': 'alpha', 'result': 'failure'}])
        state.finish(self.value, 'success')
        self.assertEqual(engine.statuses(self.config, self.value, ['alpha'])['alpha'], 'failed')


class OutputTransportTest(unittest.TestCase):
    def test_roundtrip_and_legacy_json(self):
        value = {'scope': state.identity(CONTEXT), 'plan': {'project': 'Example'},
                 'messages': {'opaque-hash': 701}, 'tasks': {'tests': {'status': 'success'}}}
        packed = state.encode_output(value)
        self.assertTrue(packed.startswith('ntf1_'))
        self.assertEqual(state.decode_output(packed), value)
        self.assertEqual(state.decode_output(json.dumps(value)), value)
        self.assertEqual(state.decode_output(''), {})

    def test_public_metadata_does_not_match_masked_json_delimiters(self):
        # A multiline JSON secret can register a standalone closing brace as a mask.
        value = state.new_state(simulation.default_config('Example', ['preview']), CONTEXT)
        value['messages'] = {'opaque-recipient-hash': 701}
        self.assertIn('}', json.dumps(value))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'outputs'
            state.write_output('state', value, str(output))
            raw = output.read_text().split('=', 1)[1].strip()
        for delimiter in '{}[]':
            self.assertNotIn(delimiter, raw)
        self.assertEqual(state.decode_output(raw), value)
        self.assertNotIn('token', value)
        self.assertNotIn('targets', value)

    def test_invalid_or_oversized_state_is_rejected(self):
        import base64
        import zlib
        huge = 'ntf1_' + base64.urlsafe_b64encode(zlib.compress(b' ' * (2 * 1024 * 1024 + 1))).decode()
        for value in ('ntf1_bad!', 'ntf1_', huge):
            with self.subTest(value=value[:30]), self.assertRaises(ValueError):
                state.decode_output(value)


if __name__ == '__main__':
    unittest.main()
