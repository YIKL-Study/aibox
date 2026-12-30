"""Run each command in its own real CLI process, as an external client would."""
import json
import os
import subprocess
import sys


class SessionClient:
    def __init__(self, root, project=None):
        self.env = dict(os.environ, APPDATA=str(root), LOCALAPPDATA=str(root), PYTHONUTF8='1')
        opts = ['--project', str(project)] if project else ['--log-dir', str(root / '会话日志')]
        result = self.command('start', *opts)
        assert result['ok'], result.get('error', 'session start failed')
        self.info = result['data']
        self.key = self.info['session_id']

    def command(self, *args, stdin=None):
        proc = subprocess.run([sys.executable, '-m', 'aibox', 'session', *args],
                              input=stdin, env=self.env, capture_output=True, timeout=70)
        assert proc.returncode in (0, 1) and proc.stdout, proc.stderr
        result = json.loads(proc.stdout)
        assert result['ok'] == (proc.returncode == 0)
        return result

    def call(self, name, params):
        return self.command('call', self.key, name, '--stdin',
                            stdin=json.dumps(params, ensure_ascii=False).encode('utf-8'))

    def guide(self, topic):
        return self.command('guide', topic)['data']

    def tools(self):
        return set(self.command('tools')['data'])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        result = self.command('stop', self.key)
        assert result['ok'], result.get('error', 'session stop failed')
        assert result['data']['stopped']
