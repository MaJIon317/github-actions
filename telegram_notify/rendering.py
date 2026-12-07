"""The single message template used by Actions, adapters and simulations."""
import html
from .progress import calculate

STATUSES = {
    'deploying': ('🟡', 'Deploying'), 'deployed': ('🟢', 'Deployed'),
    'partial': ('🟠', 'Partially deployed'), 'failed': ('🔴', 'Deployment failed'),
    'cancelled': ('⚪', 'Cancelled'), 'skipped': ('⚪', 'Skipped'),
}


def overall(statuses):
    statuses = set(statuses)
    if 'deploying' in statuses:
        return 'deploying'
    if statuses == {'deployed'}:
        return 'deployed'
    if 'deployed' in statuses:
        return 'partial'
    for value in ('failed', 'cancelled'):
        if value in statuses:
            return value
    return 'skipped'


def render(context, environments, statuses, tasks, current, alert=False):
    icon, title = STATUSES[overall(statuses.values())]
    title = icon + ' ' + context['project'] + ' · ' + title
    if context.get('simulation'):
        title += ' · Simulation'
    lines = ['<b>' + html.escape(title) + '</b>', '']
    if len(set(statuses.values())) == 1:
        lines.append(' · '.join(html.escape(label) for label in environments.values()))
    else:
        for env, label in environments.items():
            value = 'Failed' if statuses[env] == 'failed' else STATUSES[statuses[env]][1]
            lines.append(html.escape(label) + ' · ' + value)
    bar, percent, tasks = calculate(tasks)
    lines.extend(['', '<code>' + bar + '</code> <b>' + str(percent) + '%</b>', ''])
    if 'failed' in statuses.values():
        symbols = {'success': '✓', 'failure': '✕'}
        lines.extend(symbols.get(value, '–') + ' ' + html.escape(label) for label, value in tasks)
        lines.append('')
    lines.append(html.escape(current))
    if alert:
        lines.extend(['', 'Action required'])
    footer = 'Run #' + str(context['number'])
    if str(context['attempt']) != '1':
        footer += ' · attempt ' + str(context['attempt'])
    lines.extend(['', html.escape(footer) + ' · <code>' + html.escape(context['sha'][:7]) + '</code>'])
    return {'text': '\n'.join(lines), 'parse_mode': 'HTML',
            'link_preview_options': {'is_disabled': True},
            'reply_markup': {'inline_keyboard': [[{'text': 'GitHub Actions', 'url': context['url']}]]}}
