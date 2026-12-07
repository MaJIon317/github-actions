"""Local scenarios only: no subprocess, Docker, Git, app tests or deployment."""
import argparse
import json
import math
import os
import time
import uuid
from . import engine, state as model
from .telegram import send

SCENARIOS = ('success', 'tests-failure', 'build-failure', 'deployment-failure',
             'health-failure', 'partial', 'cancelled', 'skipped')


def default_config(project, environments):
    return {'project': project, 'environments': {env: env.replace('_', ' ').title() for env in environments},
            'stages': [{'id': key, 'label': label, 'scope': scope} for key, label, scope in (
                ('tests', 'Tests', 'shared'), ('build', 'Build', 'shared'),
                ('deployment', 'Deployment', 'environment'), ('health', 'Health check', 'environment'))]}


def frames(config, context, scenario):
    """Yield isolated snapshots of explicit stage completions; no time-based progress."""
    state = model.new_state(config, context)
    yield json.loads(json.dumps(state)), 'start'
    if scenario == 'skipped':
        model.apply_events(state, [{'environment': env, 'status': 'skipped'} for env in config['environments']])
        yield state, 'result'
        return
    if scenario == 'partial' and len(config['environments']) < 2:
        raise ValueError('Partial scenario requires two environments')
    stop_at = {'tests-failure': 'tests', 'build-failure': 'build',
               'deployment-failure': 'deployment', 'health-failure': 'health', 'partial': 'health'}.get(scenario)
    plan = [(key, stage, env) for key, stage, env in model.tasks(config) if env is None]
    for env in config['environments']:
        plan.extend((key, stage, owner) for key, stage, owner in model.tasks(config) if owner == env)
    for index, (key, stage, env) in enumerate(plan):
        event = {'stage': stage['id'], 'status': 'running'}
        if env:
            event['environment'] = env
        model.apply_events(state, [event])
        yield json.loads(json.dumps(state)), 'update'
        if scenario == 'cancelled' and index == len(plan) // 2:
            event['status'] = 'cancelled'
            model.apply_events(state, [event])
            for owner in config['environments']:
                if engine.statuses(config, state, [owner])[owner] != 'deployed':
                    state['environments'][owner] = 'cancelled'
            yield state, 'result'
            return
        fails = stage['id'] == stop_at
        if scenario == 'partial':
            fails = fails and env == list(config['environments'])[-1]
        if fails:
            event.update(status='failure', reason='Simulated stage failure')
            model.apply_events(state, [event])
            if env:
                for owner in list(config['environments'])[list(config['environments']).index(env) + 1:]:
                    state['environments'][owner] = 'skipped'
            yield state, 'result'
            return
        event['status'] = 'success'
        model.apply_events(state, [event])
        yield json.loads(json.dumps(state)), 'update' if index + 1 < len(plan) else 'result'


def parser(subparsers):
    parser = subparsers.add_parser('simulate', help='Local notification simulation; dry-run by default')
    parser.add_argument('--mode', choices=('dry-run', 'send'), default='dry-run')
    parser.add_argument('--project', default='Example')
    parser.add_argument('--environment', default='development,sandbox', help='Comma-separated environment IDs')
    parser.add_argument('--scenario', choices=SCENARIOS, default='success')
    parser.add_argument('--delay', type=float, default=0, help='Seconds between simulated events only')
    parser.add_argument('--config', help='Optional project/stage config JSON file')
    parser.add_argument('--test-recipient', help='Simulation-only recipient JSON file (required for send)')
    parser.add_argument('--actions-url', default='https://github.com')
    parser.set_defaults(handler=run)


def run(args, client=send):
    if not math.isfinite(args.delay) or not 0 <= args.delay <= 60:
        raise ValueError('Delay must be between zero and sixty seconds')
    envs = list(dict.fromkeys(env.strip() for env in args.environment.split(',') if env.strip()))
    if not envs:
        raise ValueError('Environment required')
    if args.config:
        with open(args.config, encoding='utf-8') as source:
            config = json.load(source)
        config['environments'] = {env: config['environments'][env] for env in envs}
    else:
        config = default_config(args.project, envs)
    model.validate_config(config)
    if args.scenario == 'partial' and len(envs) < 2:
        raise ValueError('Partial scenario requires two environments')
    needed = {'tests-failure': 'tests', 'build-failure': 'build', 'deployment-failure': 'deployment',
              'health-failure': 'health', 'partial': 'health'}.get(args.scenario)
    if needed and needed not in {stage['id'] for stage in config['stages']}:
        raise ValueError('Scenario stage is not configured')
    # Never read production bot/target variables or project secret files.
    token = os.environ.get('TELEGRAM_SIMULATION_BOT_TOKEN', '') if args.mode == 'send' else ''
    target = {'chat_id': 'dry-run'}
    if args.mode == 'send':
        if not token or not args.test_recipient:
            raise ValueError('Send mode requires simulation token and test recipient file')
        with open(args.test_recipient, encoding='utf-8') as source:
            test = json.load(source)
        if test.get('simulation') is not True or not isinstance(test.get('recipient'), dict):
            raise ValueError('Explicit simulation recipient required')
        target = test['recipient']
    targets = {env: [target] for env in envs}
    context = dict(project=config['project'], repository='local/simulation', run_id=uuid.uuid4().hex,
                   attempt='1', number='simulation', sha='0000000', url=args.actions_url, simulation=True)
    failed = False
    ids, alerted = {}, []
    previous_text = None
    for index, (state, phase) in enumerate(frames(config, context, args.scenario)):
        state['messages'], state['alerted'] = ids, alerted
        if index and args.delay:
            time.sleep(args.delay)
        if args.mode == 'dry-run':
            text = engine.message(config, context, state, envs)['text']
            if text != previous_text:
                print(text + '\n')
            previous_text = text
        else:
            failed |= bool(engine.notify(config, context, targets, state, phase, token, client))
    return int(failed)
