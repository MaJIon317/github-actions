"""Prepare callbacks from this Action's own files, without checkout or ref parsing."""
import json
import os
from pathlib import Path
import shutil
import tempfile


def prepare(action_root, runner_temp, action_ref='', repository=''):
    source = Path(action_root).resolve()
    if not (source / 'cli.py').is_file() or not (source / 'telegram_notify/__init__.py').is_file():
        raise ValueError('Incomplete notification Action')
    root = Path(runner_temp).resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix='telegram-runtime-', dir=root))
    try:
        files = [source / 'cli.py', *sorted((source / 'telegram_notify').rglob('*.py'))]
        for path in files:
            if path.is_symlink():
                raise ValueError('Runtime source must contain regular Python files')
            target = destination / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        (destination / 'runtime.json').write_text(json.dumps({
            'repository': repository, 'action_ref': action_ref,
        }, separators=(',', ':')), encoding='utf-8')
        return {'cli-path': str(destination / 'cli.py'), 'runtime-path': str(destination),
                'module-path': str(source), 'action-ref': action_ref}
    except (OSError, ValueError):
        shutil.rmtree(destination)
        raise


def command(_args):
    result = prepare(os.environ.get('NOTIFY_ACTION_PATH') or Path(__file__).resolve().parents[1],
                     os.environ.get('RUNNER_TEMP') or tempfile.gettempdir(),
                     os.environ.get('NOTIFY_ACTION_REF', ''), os.environ.get('NOTIFY_ACTION_REPOSITORY', ''))
    if any('\n' in value or '\r' in value for value in result.values()):
        raise ValueError('Invalid runtime output')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            for key, value in result.items():
                output.write(key + '=' + value + '\n')
    return 0
