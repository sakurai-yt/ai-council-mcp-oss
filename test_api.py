"""No network or credentials needed. Test both HTTP contracts and the stdio entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import ledger
import worker


class Tests(unittest.TestCase):
    def test_api(self):
        env = {'COUNCIL_MODE': 'live'}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ValueError):
                worker.policy()
        for v in worker.VENDORS:
            env[v.upper() + '_API_KEY'] = v + '-example'
            env[v.upper() + '_MODEL'] = 'test-model'
        with patch.dict(os.environ, env, clear=True), patch.object(worker, 'HTTPSConnection') as conn:
            for i, v in enumerate(worker.VENDORS):
                resp = conn.return_value.getresponse.return_value
                resp.status = 200
                part = {'type': 'text', 'text': 'ok'}
                resp.read.return_value = json.dumps([
                    dict(status='completed', output=[dict(type='message', content=[dict(type='output_text', text='ok')])]),
                    dict(stop_reason='end_turn', content=[part]),
                    dict(candidates=[dict(finishReason='STOP', content=dict(parts=[part]))])
                ][i]).encode()
                self.assertEqual(worker.request(v, 'JSON', 5), 'ok')
                self.assertEqual(conn.call_args.args[0], ('api.openai.com','api.anthropic.com',
                                                        'generativelanguage.googleapis.com')[i])
                method, path, body, headers = conn.return_value.request.call_args.args
                self.assertEqual(method, 'POST')
                self.assertEqual(path, ('/v1/responses','/v1/messages','/v1beta/models/test-model:generateContent')[i])
                self.assertIn(v+'-example', str(headers))
                self.assertNotIn('example', str(body))
                for other in set(worker.VENDORS)-{v}:
                    self.assertNotIn(other+'-example', str(headers))
                resp.status = 302
                with self.assertRaises(ValueError):
                    worker.request(v, 'JSON', 5)
            self.assertEqual(conn.return_value.request.call_count, 6)
            with self.assertRaises(ValueError):
                worker.parse('{"x":1,"x":2}')
            calls = []
            def reply(v, prompt, timeout):
                calls.append(v)
                data = json.loads(prompt)
                if 'references' in data:
                    self.assertNotIn('回答サンプル', prompt)
                    return json.dumps({k:'妥当' for k in data['references']})
                return json.dumps(dict(answer='回答サンプル', evidence=[2]))
            with tempfile.TemporaryDirectory() as tmp, patch.object(worker, 'request', side_effect=reply):
                db = ledger.Ledger(Path(tmp).resolve(), 'test')
                info = db.call('council_start', dict(request_id=str(uuid.uuid4()), text='\n架空の例', source='explicit_user_input'))
                db.thread.join(3)
                result = db.call('council_result', dict(job_id=info['job_id']))
                self.assertEqual(result['result']['reviewed_targets'], 6)
                self.assertEqual(calls, list(worker.VENDORS)*2)
                db.db.close()

    def test_demo(self):
        with tempfile.TemporaryDirectory() as home:
            env = {'HOME':home, 'PATH':os.environ['PATH']}
            with subprocess.Popen([sys.executable,'-IBS',str(ROOT/'service.py')], env=env,
                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE) as proc:
                try:
                    def rpc(method, params, notice=False):
                        msg = dict(jsonrpc='2.0', method=method, params=params)
                        if not notice:
                            msg['id'] = 1
                        proc.stdin.write(json.dumps(msg).encode()+b'\n')
                        proc.stdin.flush()
                        if not notice:
                            import select
                            self.assertTrue(select.select([proc.stdout], [], [], 8)[0])
                            return json.loads(proc.stdout.readline())['result']
                    rpc('initialize', dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='test',version='1')))
                    rpc('notifications/initialized', {}, True)
                    def call(name, **args):
                        return rpc('tools/call',dict(name='council_'+name, arguments=args))['structuredContent']
                    self.assertEqual(call('health')['mode'], 'demo')
                    job = call('start', text='架空の例', request_id=str(uuid.uuid4()),source='explicit_user_input')
                    for _ in range(50):
                        r = call('result', job_id=job['job_id'])
                        if 'result' in r:
                            break
                        time.sleep(.05)
                    self.assertEqual(r['result']['mode'], 'demo')
                    self.assertEqual(len(r['result']['answers']), 3)
                    proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=6), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()

if __name__ == '__main__':
    os.umask(0o077)
    unittest.main()
