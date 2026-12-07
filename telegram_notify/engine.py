"""Project-neutral integration of state, progress, rendering and delivery."""
from . import delivery, rendering, routing, state as model


def visible_tasks(config, state, envs):
    result = []
    for key, stage, env in model.tasks(config):
        if env and env not in envs:
            continue
        value = state['tasks'][key]
        if value.get('required', True):
            prefix = config['environments'][env] + ' ' if env and len(envs) > 1 else ''
            result.append((prefix + stage['label'], value['status']))
    return result


def statuses(config, state, envs):
    result = {}
    for env in envs:
        explicit = state['environments'].get(env)
        values = [state['tasks'][key]['status'] for key, _, owner in model.tasks(config)
                  if owner in (None, env) and state['tasks'][key].get('required', True)]
        if 'failure' in values:
            result[env] = 'failed'
        elif 'cancelled' in values:
            result[env] = 'cancelled'
        elif explicit:
            result[env] = ('failed' if explicit == 'deployed' and not (values and all(
                value == 'success' for value in values)) else explicit)
        elif values and all(value == 'success' for value in values):
            result[env] = 'deployed'
        elif values and all(value in ('success', 'skipped') for value in values) and 'skipped' in values:
            result[env] = 'skipped'
        else:
            result[env] = 'deploying'
    return result


def current(config, state, envs, values):
    if 'failed' in values.values():
        for key, stage, env in model.tasks(config):
            task = state['tasks'][key]
            if env in (None, *envs) and task['status'] == 'failure':
                prefix = config['environments'][env] + ' · ' if env else ''
                return 'Stopped — ' + prefix + stage['label'] + ': ' + task.get('reason', 'Stage failed')
        reasons = state.get('environment_reasons', {})
        for env in envs:
            if values[env] == 'failed' and env in reasons:
                return 'Stopped — ' + config['environments'][env] + ': ' + reasons[env]
        return 'Stopped — update failed'
    if 'cancelled' in values.values():
        return 'Stopped — workflow cancelled'
    status = rendering.overall(values.values())
    if status == 'deployed':
        return '✓ All checks passed'
    if status == 'skipped':
        return 'Update skipped'
    pending = list(model.tasks(config))
    pending.sort(key=lambda item: state['tasks'][item[0]]['status'] != 'running')
    for key, stage, env in pending:
        task = state['tasks'][key]
        if env in (None, *envs) and task['status'] not in ('success', 'skipped') and task.get('required', True):
            label = (config['environments'][env] + ' · ' if env else '') + stage['label']
            return ('Running ' if task['status'] == 'running' else 'Waiting for ') + label + '…'
    return 'Finalizing update…'


def message(config, context, state, envs, alert=False):
    values = statuses(config, state, envs)
    return rendering.render({**context, 'project': config['project']},
                            {env: config['environments'][env] for env in envs}, values,
                            visible_tasks(config, state, envs), current(config, state, envs, values), alert)


def notify(config, context, targets, state, phase, token='', client=delivery.send, checkpoint=None):
    receivers = routing.recipients(targets, list(config['environments']))
    def view(envs):
        body = message(config, context, state, envs)
        failed = 'failed' in statuses(config, state, envs).values()
        return body, message(config, context, state, envs, True) if failed else None
    return delivery.dispatch(token, receivers, view, phase, state['messages'], client,
                             checkpoint, state['alerted'])
