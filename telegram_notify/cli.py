"""CLI and Composite Action entry point. Inputs are JSON, never shell code."""
import argparse
import json
import os
from . import engine, simulation, state as model


def action(args):
    config = json.loads(os.environ['NOTIFY_CONFIG'])
    targets = json.loads(os.environ['NOTIFY_TARGETS'])
    events = json.loads(os.environ.get('NOTIFY_EVENTS', '[]'))
    token = os.environ.get('NOTIFY_TOKEN', '')
    previous = json.loads(os.environ.get('NOTIFY_STATE') or '{}')
    context = dict(project=config['project'], repository=os.environ['GITHUB_REPOSITORY'],
                   run_id=os.environ['GITHUB_RUN_ID'], attempt=os.environ['GITHUB_RUN_ATTEMPT'],
                   number=os.environ['GITHUB_RUN_NUMBER'], sha=os.environ['GITHUB_SHA'],
                   url=os.environ['GITHUB_SERVER_URL'] + '/' + os.environ['GITHUB_REPOSITORY'] +
                   '/actions/runs/' + os.environ['GITHUB_RUN_ID'])
    state = model.new_state(config, context, previous)
    # Reasons must be curated summaries, never raw command output. Redact the known API credential too.
    for event in events:
        if token and 'reason' in event:
            event['reason'] = str(event['reason']).replace(token, '[redacted]')
    model.apply_events(state, events)
    def checkpoint():
        model.write_output('state', state)
        model.write_output('messages', {**model.identity(context), 'messages': state['messages']})
    checkpoint()
    if not token:
        print('::warning::Notification token missing; delivery skipped.')
        return 0
    phase = {'start': 'start', 'update': 'update', 'final': 'result'}[args.operation]
    failed = engine.notify(config, context, targets, state, phase, token, checkpoint=checkpoint)
    checkpoint()
    model.write_output('delivered', not failed)
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description='Portable GitHub Actions Telegram notifications')
    commands = parser.add_subparsers(dest='command', required=True)
    simulation.parser(commands)
    notify = commands.add_parser('notify')
    notify.add_argument('--operation', choices=('start', 'update', 'final'), default='update')
    notify.set_defaults(handler=action)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        print('Notification configuration or delivery failed. No deployment operations were performed.')
        return 1
