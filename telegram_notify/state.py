"""Scope-isolated state, explicit task events and ephemeral runner checkpoints."""
import json
import os
import re

TASK_STATUSES = {'pending', 'running', 'success', 'failure', 'cancelled', 'skipped'}
ENV_STATUSES = {'deploying', 'deployed', 'failed', 'cancelled', 'skipped'}


def identity(context):
    return {key: str(context[key]) for key in ('repository', 'run_id', 'attempt')}


def write_output(name, value, path=None):
    path = path or os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as output:
            output.write(name + '=' + json.dumps(value, separators=(',', ':'), ensure_ascii=True) + '\n')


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
            'tasks': {key: {'status': 'pending'} for key, _, _ in tasks(config)},
            'environments': {}, 'messages': {}, 'alerted': []}


def apply_events(state, events):
    for event in events:
        if 'stage' in event:
            key = event['stage'] + (':' + event['environment'] if event.get('environment') else '')
            status = event['status']
            if key not in state['tasks'] or status not in TASK_STATUSES:
                raise ValueError('Invalid task event')
            value = {'status': status}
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
