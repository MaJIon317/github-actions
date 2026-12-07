"""Universal JSON events for Composite Actions and synchronous stage callbacks."""
import argparse
import json
import os
from . import engine, runtime, simulation, state as model


def context_from_environment(config):
    return dict(project=config['project'], repository=os.environ['GITHUB_REPOSITORY'],
                run_id=os.environ['GITHUB_RUN_ID'], attempt=os.environ['GITHUB_RUN_ATTEMPT'],
                number=os.environ['GITHUB_RUN_NUMBER'], sha=os.environ['GITHUB_SHA'],
                url=os.environ['GITHUB_SERVER_URL'] + '/' + os.environ['GITHUB_REPOSITORY'] +
                '/actions/runs/' + os.environ['GITHUB_RUN_ID'])


def read_config():
    path = os.environ.get('NOTIFY_CONFIG_FILE', '')
    if path:
        with open(path, encoding='utf-8') as source:
            config = json.load(source)
    else:
        config = json.loads(os.environ['NOTIFY_CONFIG'])
    envs = json.loads(os.environ.get('NOTIFY_ENVIRONMENTS') or '[]')
    if envs:
        config['environments'] = {env: config['environments'][env] for env in envs}
    disabled = json.loads(os.environ.get('NOTIFY_DISABLED_ENVIRONMENTS') or '[]')
    if disabled:
        config['disabled_environments'] = [env for env in disabled if env in config['environments']]
    return model.validate_config(config)


def action(args):
    config = read_config()
    context = context_from_environment(config)
    path = os.environ.get('NOTIFY_CHECKPOINT_FILE', '')
    previous = model.decode_output(os.environ.get('NOTIFY_STATE') or '{}')
    saved = model.load_checkpoint(path, context)
    if saved.get('plan') == config:
        previous = saved
    previous_scope = previous.get('scope', {}) if isinstance(previous, dict) else {}
    current_scope = model.identity(context)
    new_attempt = (previous_scope.get('repository') == current_scope['repository']
                   and previous_scope.get('run_id') == current_scope['run_id']
                   and str(previous_scope.get('attempt', '')).isdigit()
                   and current_scope['attempt'].isdigit()
                   and int(previous_scope['attempt']) < int(current_scope['attempt']))
    state = model.new_state(config, context, previous)
    token = os.environ.get('NOTIFY_TOKEN', '')
    events = json.loads(os.environ.get('NOTIFY_EVENTS') or '[]')
    if args.stage:
        event = {'stage': args.stage, 'status': args.status}
        if args.environment:
            event['environment'] = args.environment
        events.append(event)
        if args.next_stage:
            events.append({**event, 'stage': args.next_stage, 'status': 'running'})
    if args.environment_status:
        events.append({'environment': args.environment, 'status': args.environment_status})
    for event in events:
        if token and 'reason' in event:
            event['reason'] = str(event['reason']).replace(token, '[redacted]')
    model.apply_events(state, events)
    if args.operation == 'final':
        model.finish(state, args.result or os.environ.get('NOTIFY_RESULT', ''))
    def checkpoint():
        model.save_checkpoint(path, context, state)
        model.write_output('state', state)
        model.write_output('messages', {**model.identity(context), 'messages': state['messages']})
    checkpoint()
    if args.operation == 'checkpoint':
        return 0
    if not token:
        print('::warning::Notification token missing; delivery skipped.')
        return 0
    targets = json.loads(os.environ.get('NOTIFY_TARGETS') or '{}')
    phase = {'start': 'start', 'ensure': 'start' if not state['messages'] else 'update',
             'update': 'start' if new_attempt else 'update', 'final': 'result'}[args.operation]
    failed = engine.notify(config, context, targets, state, phase, token, checkpoint=checkpoint)
    checkpoint()
    model.write_output('delivered', not failed)
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description='Portable GitHub Actions Telegram notifications')
    commands = parser.add_subparsers(dest='command', required=True)
    simulation.parser(commands)
    prepare = commands.add_parser('prepare-runtime', help='Prepare callbacks from the installed Action version')
    prepare.set_defaults(handler=runtime.command)
    notify = commands.add_parser('notify')
    notify.add_argument('--operation', choices=('start', 'ensure', 'update', 'checkpoint', 'final'), default='update')
    notify.add_argument('--stage')
    notify.add_argument('--status', choices=sorted(model.TASK_STATUSES))
    notify.add_argument('--environment')
    notify.add_argument('--environment-status', choices=sorted(model.ENV_STATUSES))
    notify.add_argument('--next-stage')
    notify.add_argument('--result', choices=('success', 'failure', 'cancelled', 'skipped'))
    notify.set_defaults(handler=action)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        print('Notification configuration or delivery failed. No deployment operations were performed.')
        return 1
