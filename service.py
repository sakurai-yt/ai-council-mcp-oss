"""One private stdio session per process."""
import os, sys, socket, socketserver, subprocess, shutil
from pathlib import Path
SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))
import worker, ledger, content

ENV = {'PATH':'/usr/bin:/bin'}
def command(fd):
    node = shutil.which('node')
    if not node:
        raise RuntimeError('Node.js is required')
    return [node, '--permission', *['--allow-fs-read='+str(SRC/name)
            for name in ('server.mjs','node_modules','package.json')],
            str(SRC/'server.mjs'), str(fd)]

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            line=self.rfile.readline(28001)
            if not line or not line.endswith(b'\n') or len(line)>28000:return
            try:
                data=worker.parse(line.decode())
                result=self.server.ledger.call(data['name'],data['args'])
            except Exception as exc:
                reason=str(exc)
                result={'code':reason if reason in ('CONTENT_BLOCKED','EXPLICIT_INPUT_ONLY','INPUT_SIZE','BUSY',
                  'AUTH_REQUIRED','EXPIRED','IDEMPOTENCY_CONFLICT','STOPPED','LEDGER') else 'INVALID_INPUT'}
            self.wfile.write(content.encode(result).encode()+b'\n')
            del line,result
            data=None


def main():
    import fcntl
    os.umask(0o077)
    root = Path.home().resolve() / '.ai-council-mcp-oss'
    root.mkdir(mode=0o700, exist_ok=True)
    if root.resolve() != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise RuntimeError('Private state directory required')
    root = root / ('live' if worker.mode() == 'live' else 'demo')
    root.mkdir(mode=0o700, exist_ok=True)
    if root.resolve() != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise RuntimeError('Private state directory required')
    with (root/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = ledger.Ledger(root, '0.1.0')
        remote, local = socket.socketpair()
        with remote, local:
            with subprocess.Popen(command(remote.fileno()), pass_fds=(remote.fileno(),),
                                  env=ENV, cwd=SRC) as child:
                remote.close()
                try:
                    from types import SimpleNamespace
                    Handler(local, None, SimpleNamespace(ledger=db))
                finally:
                    db.stopping = True
                    local.close()
                    if child.poll() is None:
                        try:
                            child.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            child.terminate()
                    if db.thread:
                        db.thread.join(2)
                    if not db.thread or not db.thread.is_alive():
                        db.db.close()
                return child.wait()

if __name__ == '__main__':
    sys.exit(main())
