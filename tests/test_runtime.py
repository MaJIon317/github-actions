"""Runtime preparation uses only the installed Action, never application files or network."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from telegram_notify import cli, runtime

ROOT = Path(__file__).resolve().parents[1]


class RuntimeTest(unittest.TestCase):
    def test_self_contained_cli_works_outside_the_action_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            info = runtime.prepare(ROOT, directory, 'a' * 40, 'owner/notifications')
            env = dict(os.environ, PYTHONPATH='', PYTHONDONTWRITEBYTECODE='1')
            process = subprocess.run([sys.executable, info['cli-path'], 'simulate', '--mode', 'dry-run',
                                      '--environment', 'preview', '--scenario', 'success', '--delay', '0'],
                                     cwd=directory, env=env, capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn('100%', process.stdout)
            self.assertIn('Simulation', process.stdout)
            meta = json.loads((Path(info['runtime-path']) / 'runtime.json').read_text())
            self.assertEqual(meta, {'repository': 'owner/notifications', 'action_ref': 'a' * 40})

    def test_only_python_runtime_is_copied(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns('__pycache__', '.git'))
            (source / '.env').write_text('FAKE_SECRET=do-not-package')
            (source / 'telegram_notify' / 'recipient.local.json').write_text('private fixture')
            outputs = Path(directory) / 'runtime'
            info = runtime.prepare(source, outputs)
            copied = Path(info['runtime-path'])
            self.assertFalse((copied / '.env').exists())
            self.assertFalse((copied / 'tests').exists())
            self.assertFalse((copied / 'telegram_notify/recipient.local.json').exists())
            for path in (source / 'telegram_notify').rglob('*.py'):
                self.assertEqual(path.read_bytes(), (copied / path.relative_to(source)).read_bytes())

    def test_outputs_are_plain_paths_not_json_quoted(self):
        with tempfile.TemporaryDirectory(prefix='runtime test ') as directory:
            output = Path(directory) / 'outputs'
            with patch.dict(os.environ, {'NOTIFY_ACTION_PATH': str(ROOT), 'RUNNER_TEMP': directory,
                            'NOTIFY_ACTION_REF': 'b' * 40, 'NOTIFY_ACTION_REPOSITORY': 'owner/action',
                            'GITHUB_OUTPUT': str(output), 'NOTIFY_TOKEN': '', 'NOTIFY_CONFIG': '{}'}):
                self.assertEqual(cli.main(['prepare-runtime']), 0)
            values = dict(line.split('=', 1) for line in output.read_text().splitlines())
            self.assertEqual(values['action-ref'], 'b' * 40)
            self.assertTrue(Path(values['cli-path']).is_file())
            self.assertEqual(values['module-path'], str(ROOT))

    def test_distinct_preparations_do_not_reuse_old_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            first = runtime.prepare(ROOT, directory, 'a' * 40)
            second = runtime.prepare(ROOT, directory, 'b' * 40)
            self.assertNotEqual(first['cli-path'], second['cli-path'])
            self.assertEqual(first['action-ref'], 'a' * 40)
            self.assertEqual(second['action-ref'], 'b' * 40)

    def test_missing_source_and_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                runtime.prepare(directory, directory)
            source = Path(directory) / 'source'
            source.mkdir()
            (source / 'telegram_notify').mkdir()
            (source / 'telegram_notify/__init__.py').touch()
            (source / 'cli.py').symlink_to(ROOT / 'cli.py')
            with self.assertRaises(ValueError):
                runtime.prepare(source, Path(directory) / 'out')
            self.assertEqual(list((Path(directory) / 'out').iterdir()), [])

    def test_action_and_prepared_callback_edit_the_same_message(self):
        with tempfile.TemporaryDirectory() as directory:
            info = runtime.prepare(ROOT, directory, 'a' * 40)
            mock = Path(directory) / 'mock'
            mock.mkdir()
            (mock / 'sitecustomize.py').write_text(
                'import json,os,urllib.request\n'
                'class Response:\n'
                ' def __enter__(self): return self\n'
                ' def __exit__(self,*args): pass\n'
                ' def read(self): return b\'{"ok":true,"result":{"message_id":707}}\'\n'
                'def fake(request,**kwargs):\n'
                ' with open(os.environ["MOCK_LOG"],"a") as log: '
                'log.write(json.dumps({"method":request.full_url.rsplit("/",1)[-1],"body":json.loads(request.data)})+"\\n")\n'
                ' return Response()\n'
                'urllib.request.urlopen=fake\n')
            output, log = Path(directory) / 'outputs', Path(directory) / 'api'
            config = {'project': 'Example', 'environments': {'preview': 'Preview'},
                      'stages': [{'id': 'publish', 'label': 'Publish', 'scope': 'environment'}]}
            env = dict(os.environ, PYTHONPATH=str(mock), PYTHONDONTWRITEBYTECODE='1', MOCK_LOG=str(log),
                       GITHUB_OUTPUT=str(output), NOTIFY_CONFIG=json.dumps(config), NOTIFY_CONFIG_FILE='',
                       NOTIFY_ENVIRONMENTS='[]', NOTIFY_DISABLED_ENVIRONMENTS='[]', NOTIFY_EVENTS='[]',
                       NOTIFY_STATE='{}', NOTIFY_CHECKPOINT_FILE='', NOTIFY_TOKEN='fake-token',
                       NOTIFY_TARGETS='{"preview":[{"chat_id":"test"}]}', NOTIFY_RESULT='',
                       GITHUB_REPOSITORY='example/repo', GITHUB_RUN_ID='1', GITHUB_RUN_ATTEMPT='1',
                       GITHUB_RUN_NUMBER='1', GITHUB_SHA='a' * 40, GITHUB_SERVER_URL='https://github.com')
            start = subprocess.run([sys.executable, str(ROOT / 'cli.py'), 'notify', '--operation', 'start'],
                                   cwd=directory, env=env, capture_output=True, text=True)
            self.assertEqual(start.returncode, 0, start.stdout + start.stderr)
            value = [line.split('=', 1)[1] for line in output.read_text().splitlines() if line.startswith('state=')][-1]
            env['NOTIFY_STATE'] = value
            callback = subprocess.run([sys.executable, info['cli-path'], 'notify', '--operation', 'update',
                                       '--environment', 'preview', '--stage', 'publish', '--status', 'success'],
                                      cwd=directory, env=env, capture_output=True, text=True)
            self.assertEqual(callback.returncode, 0, callback.stdout + callback.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([call['method'] for call in calls], ['sendMessage', 'editMessageText'])
            self.assertEqual(calls[-1]['body']['message_id'], 707)
            self.assertIn('100%', calls[-1]['body']['text'])


if __name__ == '__main__':
    unittest.main()
