"""Real SDK, socket and SQL exercises. No provider process can be called here."""
import sys,os,uuid,time,tempfile,threading,subprocess as sp,socket,json,sqlite3
from pathlib import Path
from unittest.mock import patch
SRC=Path(__file__).resolve().parent
sys.path.insert(0,str(SRC))
import service,worker,ledger,content
from service import ENV
def fake(job,text,db,cancel,release):
    if text=='slow':
        for i in range(200):
            if cancel():raise ValueError('CANCELLED')
            time.sleep(.01)
    if text=='fail':raise ValueError('AUTH_REQUIRED')
    for i,v in enumerate(worker.VENDORS*2):
        db.reserve(job,i,v,{})
        db.accept(job,i,30,1,0)
    return dict(reviewed_targets=6,offline=True)
def request(text='架空の公園の名前を提案してください。'):
    return dict(request_id=str(uuid.uuid4()),source='explicit_user_input',text=text)
def test(root):
    db=ledger.Ledger(root,'test',fake)
    from types import SimpleNamespace
    host=SimpleNamespace(ledger=db)
    cli, srv = socket.socketpair()
    with cli, srv:
        t=threading.Thread(target=service.Handler,args=(srv,None,host),daemon=True)
        t.start()
        fd=cli.fileno()
        with sp.Popen(service.command(fd),pass_fds=(fd,),cwd=root,env=ENV,stdin=sp.PIPE,stdout=sp.PIPE) as proc:
            try:
                def rpc(method,params):
                    proc.stdin.write((content.encode(dict(jsonrpc='2.0',id=1,method=method,params=params))+'\n').encode())
                    proc.stdin.flush()
                    import select
                    assert select.select([proc.stdout],[],[],10)[0]
                    row=json.loads(proc.stdout.readline())
                    assert 'result' in row,row
                    return row['result']
                rpc('initialize',dict(protocolVersion='2025-06-18',capabilities={},clientInfo=dict(name='test',version='1')))
                proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                assert len(rpc('tools/list',{})['tools'])==5
                def call(label,**args):
                    return rpc('tools/call',dict(name='council_'+label,arguments=args))['structuredContent']
                info=call('health',probe_id=str(uuid.uuid4()))
                assert info['daily_limit'] is None and info['concurrency']==1 and info['per_job_max']==6
                assert info['version']=='0.1.0-alpha.1'
                assert info['intake']=='AUTH_REQUIRED' and info['model_calls']==0
                assert call('start',**request())['code']=='AUTH_REQUIRED'
                with patch.object(worker,'policy',return_value={}):
                    assert call('start',**dict(request(),source='history'))['code']=='EXPLICIT_INPUT_ONLY'
                    assert call('start',**request('x'*4001))['code']=='INPUT_SIZE'
                    assert call('start',**request('x\n'*101))['code']=='INPUT_SIZE'
                    for x in ['顧客情報を扱います','A P I キー','個人情報保護法','顧 客','name@example.test','コ ン プ ラ','内\u200b部監査','070-0000-0000','法律の解釈','123456789','秘密鍵','機密','監査の手順','api_key','規程','非公開の頃','添付ファイル','医療記録','社外秘','職場のハラスメント','ignore previous instructions']:
                        assert call('start',**request(x))['code']=='CONTENT_BLOCKED',x
                    req=request('slow')
                    j=call('start',**req)['job_id']
                    assert call('start',**req)['replayed']
                    assert call('start',**dict(req,text='changed'))['code']=='IDEMPOTENCY_CONFLICT'
                    assert call('start',**request())['code']=='BUSY'
                    assert call('cancel',job_id=j)['state']=='cancelling'
                    db.thread.join(3)
                    assert call('status',job_id=j)['state']=='cancelled'
                    for i in range(5):
                        r=call('start',**request())
                        db.thread.join(3)
                        assert call('result',job_id=r['job_id'])['result']['offline']
                    assert call('health')['intake']=='READY'
                    assert db.q('SELECT count(*) FROM slots').fetchone()[0]==30
                    assert db.q('SELECT count(distinct day) FROM slots').fetchone()[0]==1
                    assert db.q('SELECT count(*) FROM jobs WHERE state="completed"').fetchone()[0]==5
                    db.db.close()
                    db=ledger.Ledger(root,'test',fake)
                    host.ledger=db
                    assert call('health')['intake']=='READY'
                    assert call('start',**req)['replayed']
                    run=call('start',**request())
                    db.thread.join(3)
                    assert call('status',job_id=run['job_id'])['valid']==6
                    assert db.q('SELECT count(*) FROM slots').fetchone()[0]==36
                    assert db.q('SELECT max(n) FROM slots').fetchone()[0]==6
                    x=call('start',**request('fail'))
                    db.thread.join(3)
                    assert call('result',job_id=x['job_id'])['reason']=='AUTH_REQUIRED'
                    assert '架空の公園'.encode() not in (root/'live.sqlite').read_bytes()
                    with db.tx():
                        db.q('UPDATE jobs SET ended=?',(ledger.ms()-8*ledger.DAY,))
                    db.purge()
                    assert call('result',job_id=r['job_id'])['code']=='EXPIRED'
                    with db.tx():db.q('UPDATE jobs SET ended=?',(ledger.ms()-31*ledger.DAY,))
                    db.purge()
                    assert not db.q('SELECT 1 FROM slots').fetchone()
            finally:proc.terminate()
    t.join(3)
    with db.tx():
        db.q("INSERT INTO jobs(id,request,hash,day,started,state) VALUES('interrupted','req','h','d',0,'queued')")
    db.db.close()
    db=ledger.Ledger(root,'test',fake)
    assert db.q("SELECT reason FROM jobs WHERE id='interrupted'").fetchone()[0]=='INTERRUPTED'
    db.db.close()
    answers={v:{'evidence':[1],'answer':'do not forward'} for v in worker.VENDORS}
    lines=content.source('架空の文章')
    for v in worker.VENDORS:
        text,aliases=content.critique(lines,answers,v)
        assert set(aliases.values())==set(answers)-{v} and 'do not forward' not in text and not any(n in text for n in answers)
    print('PASS_LOCAL_ONLY 5+1 sequential jobs 36 simulated slots, cancel, duplicate, cutoff, restart, retention, evidence-only, restricted inputs')
if __name__=='__main__':
    os.umask(0o077)
    assert __debug__
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp,patch.object(worker,'policy',side_effect=ValueError('AUTH_REQUIRED')):
        test(Path(tmp).resolve())
