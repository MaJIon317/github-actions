"""Scope-isolated state, explicit task events and ephemeral runner checkpoints."""
import base64
import binascii
import json
import os
import re
import zlib

TASK_STATUSES = {'pending', 'running', 'success', 'failure', 'cancelled', 'skipped'}
ENV_STATUSES = {'deploying', 'deployed', 'failed', 'cancelled', 'skipped'}


def identity(context):
    return {key: str(context[key]) for key in ('repository', 'run_id', 'attempt')}


def encode_output(value):
    """Versioned transport for non-secret metadata; JSON delimiters may be masked by GitHub."""
    payload = json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    return 'ntf1_' + base64.urlsafe_b64encode(zlib.compress(payload)).decode('ascii').rstrip('=')


def decode_output(value):
    if not value:
        return {}
    if not value.startswith('ntf1_'):
        return json.loads(value)  # Existing callers may still supply JSON.
    try:
        encoded = value[5:]
        compressed = base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True)
        decoder = zlib.decompressobj()
        payload = decoder.decompress(compressed, 2 * 1024 * 1024)
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            raise ValueError('Invalid notification state transport')
        return json.loads(payload.decode('utf-8'))
    except (binascii.Error, zlib.error, UnicodeError) as error:
        raise ValueError('Invalid notification state transport') from error


def write_output(name, value, path=None):
    path = path or os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as output:
            serialized = (encode_output(value) if name in ('state', 'messages') else
                          json.dumps(value, separators=(',', ':'), ensure_ascii=True))
            output.write(name + '=' + serialized + '\n')


def load_checkpoint(path, context):
    if not path:
        return {}
    try:
        with open(path, encoding='utf-8') as source:
            saved = json.load(source)
        if saved.get('scope') == identity(context):
            return saved['data']
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}


def save_checkpoint(path, context, data):
    if path:
        temporary = path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as output:
            json.dump({'scope': identity(context), 'data': data}, output)
        os.replace(temporary, path)


def validate_config(config):
    if not isinstance(config.get('project'), str) or not config['project'].strip():
        raise ValueError('Project required')
    envs = config.get('environments')
    stages = config.get('stages')
    if not isinstance(envs, dict) or not envs or not isinstance(stages, list) or not stages:
        raise ValueError('Environments and stages required')
    for key, label in envs.items():
        if not re.fullmatch(r'[A-Za-z0-9_-]+', key) or not isinstance(label, str) or not label:
            raise ValueError('Invalid environment')
    names = set()
    for stage in stages:
        key = stage['id']
        if key in names or not re.fullmatch(r'[A-Za-z0-9_-]+', key):
            raise ValueError('Invalid stage ID')
        names.add(key)
        if stage.get('scope') not in ('shared', 'environment') or not isinstance(stage['label'], str):
            raise ValueError('Invalid stage')
    return config


def tasks(config):
    for stage in config['stages']:
        envs = list(config['environments']) if stage['scope'] == 'environment' else [None]
        for env in envs:
            yield stage['id'] + (':' + env if env else ''), stage, env


def new_state(config, context, previous=None):
    validate_config(config)
    # Config is included so changed stage plans cannot reuse incompatible task state.
    if (isinstance(previous, dict) and previous.get('scope') == identity(context)
            and previous.get('plan') == config):
        return json.loads(json.dumps(previous))
    return {'version': 1, 'scope': identity(context), 'plan': config,
            'tasks': {key: {'status': 'pending', **({'required': False} if env in
                      config.get('disabled_environments', []) else {})} for key, _, env in tasks(config)},
            'environments': {env: 'skipped' for env in config.get('disabled_environments', [])},
            'messages': {}, 'alerted': []}


def apply_events(state, events):
    for event in events:
        if 'result' in event:
            report_environment(state, event)
        elif 'stage' in event:
            key = event['stage'] + (':' + event['environment'] if event.get('environment') else '')
            status = event['status']
            if key not in state['tasks'] or status not in TASK_STATUSES:
                raise ValueError('Invalid task event')
            value = {'status': status, **({'required': False} if state['tasks'][key].get('required') is False else {})}
            if event.get('reason'):
                value['reason'] = str(event['reason']).replace('\n', ' ')[:160]
            if event.get('required') is False:
                value['required'] = False
            state['tasks'][key] = value
        else:
            env, status = event['environment'], event['status']
            if env not in state['plan']['environments'] or status not in ENV_STATUSES:
                raise ValueError('Invalid environment event')
            state['environments'][env] = status
    return state


def report_environment(state, event):
    """Reconcile a real step's outcome and optional observed task outputs."""
    env, result = event['environment'], event['result']
    if env not in state['plan']['environments'] or result not in ('success', 'failure', 'cancelled', 'skipped'):
        raise ValueError('Invalid environment result')
    keys = [(key, stage) for key, stage, owner in tasks(state['plan']) if owner == env]
    for key, stage in keys:
        observed = event.get('tasks', {}).get(stage['id'])
        if observed in TASK_STATUSES and state['tasks'][key]['status'] != 'success':
            apply_events(state, [{'stage': stage['id'], 'environment': env, 'status': observed}])
    if env in state['plan'].get('disabled_environments', []):
        state['environments'][env] = 'skipped'
        return
    if result == 'success':
        for key, _ in keys:
            state['tasks'][key]['status'] = 'success'
        state['environments'][env] = 'deployed'
        return
    if result in ('skipped', 'cancelled') and state['environments'].get(env) == 'deployed':
        return  # A completed checkpoint can survive missing cancelled-step outputs.
    candidates = [(key, stage) for key, stage in keys if state['tasks'][key]['status'] not in ('success', 'failure')]
    candidates.sort(key=lambda item: state['tasks'][item[0]]['status'] != 'running')
    if result == 'failure' and candidates:
        key, stage = candidates[0]
        state['tasks'][key].update(status='failure', reason=event.get('reason') or stage['label'] + ' failed')
    for key, _ in candidates:
        if state['tasks'][key]['status'] != 'failure':
            state['tasks'][key]['status'] = 'cancelled' if result == 'cancelled' else 'skipped'
    state['environments'][env] = {'failure': 'failed', 'cancelled': 'cancelled', 'skipped': 'skipped'}[result]
    if result == 'failure' and not candidates:
        state.setdefault('environment_reasons', {})[env] = event.get('reason') or 'Release finalization failed'


def finish(state, result):
    """Stop unreported work without erasing any confirmed successful task."""
    if result not in ('', 'success', 'failure', 'cancelled', 'skipped'):
        raise ValueError('Invalid pipeline result')
    shared_failed = any(value['status'] == 'failure' for key, value in state['tasks'].items() if ':' not in key)
    failed = shared_failed or 'failed' in state['environments'].values() or any(
        task['status'] == 'failure' for task in state['tasks'].values())
    for env in state['plan']['environments']:
        if state['environments'].get(env) == 'deployed' or env in state['plan'].get('disabled_environments', []):
            continue
        values = [state['tasks'][key]['status'] for key, _, owner in tasks(state['plan']) if owner == env]
        required = [state['tasks'][key]['status'] for key, _, owner in tasks(state['plan'])
                    if owner in (None, env) and state['tasks'][key].get('required', True)]
        if (required and all(value == 'success' for value in required)
                and result not in ('failure', 'cancelled')
                and state['environments'].get(env) not in ('failed', 'cancelled', 'skipped')):
            state['environments'][env] = 'deployed'
            continue
        if state['environments'].get(env) == 'failed' or 'failure' in values:
            failed = True
            continue
        outcome = ('cancelled' if result == 'cancelled' else
                   'failure' if result == 'failure' and not failed else 'skipped')
        report_environment(state, {'environment': env, 'result': outcome})
        if outcome == 'failure':
            failed = True
    if result == 'failure' and not failed:
        enabled = [env for env in state['plan']['environments'] if env not in state['plan'].get('disabled_environments', [])]
        if enabled:
            report_environment(state, {'environment': enabled[-1], 'result': 'failure',
                                      'reason': 'Pipeline finalization failed'})
