"""Connects the window (Windows) to the agent running inside WSL."""
import json
import subprocess
import sys
import tempfile
import threading

from common import NO_WINDOW, WINDOWS, AppError, resource
from i18n import _


def translate(error):
    """The agent sends [message code, values]. Errors from Linux itself arrive as text."""
    return _(error[0], **error[1]) if isinstance(error, list) else error


class Agent:
    """Talks to the process running inside WSL."""

    def __init__(self):
        loader = "exec(__import__('json').loads(__import__('sys').stdin.readline()))"
        if WINDOWS:
            command = ['wsl.exe', '-d', self._distro(), '-u', 'root', '-e', 'python3', '-u', '-c', loader]
            extra = {'creationflags': NO_WINDOW}
        else:
            command, extra = [sys.executable, '-u', '-c', loader], {}
        self.lock = threading.Lock()
        self.errors = tempfile.TemporaryFile()
        try:
            self.p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, **extra)
        except FileNotFoundError:
            raise AppError(_('wsl.missing'))
        with open(resource('wsl_agent.py'), encoding='utf-8') as f:
            self._send(f.read())
        r = self._receive()
        if not r['ok']:
            raise AppError(translate(r['error']))

    @staticmethod
    def _distro():
        try:
            r = subprocess.run(['wsl.exe', '-l', '-q'], capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=60)
        except FileNotFoundError:
            raise AppError(_('wsl.missing'))
        raw = r.stdout
        text = raw.decode('utf-16-le' if b'\0' in raw else 'utf-8', 'ignore')
        names = [n.strip('\ufeff\0 \r') for n in text.split('\n')]
        names = [n for n in names if n]
        for n in names:
            if n.lower().startswith('ubuntu'):
                return n
        raise AppError(_('wsl.ubuntu_missing', entries=', '.join(names) or _('wsl.nothing')))

    def _send(self, obj):
        try:
            self.p.stdin.write(json.dumps(obj).encode('ascii') + b'\n')
            self.p.stdin.flush()
        except OSError:
            raise AppError(_('wsl.closed') + self._details())

    def _details(self):
        try:
            self.errors.seek(0)
            b = self.errors.read()[-1500:]
            t = b.decode('utf-16-le' if b'\0' in b else 'utf-8', 'ignore').strip()
            return '\n\n' + t if t else ''
        except OSError:
            return ''

    def _receive(self, progress=None):
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise AppError(_('wsl.closed') + self._details())
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get('type') == 'progress':
                if progress:
                    progress(m['done'], m['total'], translate(m['text']))
            else:
                return m

    def request(self, op, *args, progress=None):
        with self.lock:
            self._send({'op': op, 'args': args})
            r = self._receive(progress)
        if not r['ok']:
            raise AppError(translate(r['error']))
        data = r['data']
        if isinstance(data, dict) and 'failures' in data:
            data['failures'] = ['%s: %s' % (name, translate(error)) for name, error in data['failures']]
        return data

    def shut_down(self):
        try:
            self.p.stdin.close()
            self.p.wait(30)
        except (OSError, subprocess.TimeoutExpired):
            pass
