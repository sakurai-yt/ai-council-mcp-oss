"""Local admission and event journal. Original request text stays in worker memory."""
from contextlib import contextmanager
from datetime import datetime
import os,sqlite3,time,uuid,json,hashlib,threading
from pathlib import Path
import worker, content
from worker import require,VENDORS,JST
DAY=86400000
def ms():return time.time_ns()//1000000
def day():return datetime.now(JST).date().isoformat()
def uid(value):
    require(type(value) is str and len(value)==36 and str(uuid.UUID(value,version=4))==value.lower(),'INVALID_INPUT')
    return value.lower()
def digest(s):return hashlib.sha256(s.encode()).hexdigest()
SCHEMA="""
PRAGMA foreign_keys=ON;
PRAGMA trusted_schema=OFF;
PRAGMA secure_delete=ON;
PRAGMA synchronous=FULL;
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,request TEXT NOT NULL UNIQUE,hash TEXT NOT NULL,
 day TEXT NOT NULL,started INTEGER NOT NULL,ended INTEGER,state TEXT NOT NULL,reason TEXT,cancel INTEGER,report TEXT,digest TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS only_one ON jobs((1)) WHERE ended IS NULL;
CREATE TABLE IF NOT EXISTS slots(job TEXT REFERENCES jobs(id) ON DELETE CASCADE,n INTEGER CHECK(n BETWEEN 1 AND 6),
 provider TEXT,day TEXT,started INTEGER,ended INTEGER,outcome TEXT,checks TEXT,ms INTEGER,allowed INTEGER,denied INTEGER,
 PRIMARY KEY(job,n));
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,job TEXT REFERENCES jobs(id) ON DELETE CASCADE,at INTEGER,event TEXT);
CREATE TABLE IF NOT EXISTS probes(id TEXT PRIMARY KEY,at INTEGER);
"""
class Ledger:
    def __init__(self,root,release,runner=worker.run):
        self.root=root
        self.release=release
        self.runner=runner
        self.lock=threading.RLock()
        self.end_at=0
        self.thread=None
        self.stopping=False
        path=root/'live.sqlite'
        if os.path.lexists(path):
            st=path.lstat()
            require(st.st_nlink==1 and path.resolve()==path and st.st_uid==os.getuid() and not st.st_mode&0o077,'STORAGE')
        self.db=sqlite3.connect(path,check_same_thread=False,timeout=2.5)
        self.db.row_factory=sqlite3.Row
        self.q=self.db.execute
        self.db.executescript(SCHEMA)
        require(self.q('PRAGMA integrity_check').fetchone()[0]=='ok' and not self.q('PRAGMA foreign_key_check').fetchall(),'LEDGER')
        with self.tx():
            for j in self.q('SELECT id FROM jobs WHERE ended IS NULL').fetchall():
                self.finish(j[0],'failed','INTERRUPTED')
        self.purge()
    @contextmanager
    def tx(self):
        with self.lock,self.db:
            self.q('BEGIN IMMEDIATE')
            yield
    def purge(self):
        with self.tx():
            self.q('UPDATE jobs SET report=NULL,digest=NULL WHERE report IS NOT NULL AND ended<=?',(ms()-7*DAY,))
            self.q('DELETE FROM jobs WHERE ended IS NOT NULL AND ended<=?',(ms()-30*DAY,))
            self.q('DELETE FROM probes WHERE at<=?',(ms()-30*DAY,))
    def event(self,j,label):
        self.q('INSERT INTO events(job,at,event) VALUES(?,?,?)',(j,ms(),label))
    def ready(self):
        if self.stopping or os.path.lexists(self.root/'STOP'):return 'STOPPED'
        try:worker.policy()
        except Exception:return 'AUTH_REQUIRED'
        if self.q('SELECT 1 FROM jobs WHERE ended IS NULL').fetchone():return 'BUSY'
        return 'READY'
    def active(self,job):
        row=self.q('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
        return (row and row['ended'] is None and row['cancel'] is None and not self.stopping and
            row['started']<=ms()<row['started']+900000 and time.monotonic()<self.end_at and
            not os.path.lexists(self.root/'STOP'))
    def cancelled(self,job):
        with self.lock:return not self.active(job)
    def reserve(self,job,i,v,proof):
        with self.tx():
            require(self.active(job),'CANCELLED')
            require(0<=i<6 and VENDORS[i%3]==v,'OUT_OF_ORDER')
            prior=self.q('SELECT provider,outcome FROM slots WHERE job=? ORDER BY n',(job,)).fetchall()
            require([tuple(x) for x in prior]==[(provider,'valid') for provider in (VENDORS*2)[:i]],'OUT_OF_ORDER')
            self.q("INSERT INTO slots VALUES(?,?,?,?,?,NULL,'dispatching',?,NULL,NULL,NULL)",(job,i+1,v,day(),ms(),content.encode(proof)))
            self.q('UPDATE jobs SET state=? WHERE id=?',('independent' if i<3 else 'critique',job))
            self.event(job,'dispatch')
            return self.end_at-time.monotonic()
    def accept(self,job,i,elapsed,allowed,denied):
        with self.tx():
            require(self.active(job) and elapsed<120000 and allowed>0,'INTERRUPTED')
            require(self.q("""UPDATE slots SET outcome='valid',ended=?,ms=?,allowed=?,denied=?
              WHERE job=? AND n=? AND outcome='dispatching'""",(ms(),elapsed,allowed,denied,job,i+1)).rowcount==1,'LEDGER')
            self.event(job,'valid')
    def finish(self,j,state,error=None,report=None):
        if state=='completed':
            require(self.active(j) and report['reviewed_targets']==6 and self.q(
                "SELECT COUNT(*) FROM slots WHERE job=? AND outcome='valid'",(j,)).fetchone()[0]==6,'INCOMPLETE')
        saved=content.encode(report) if report else None
        self.q("UPDATE slots SET ended=?,outcome='interrupted' WHERE job=? AND ended IS NULL",(ms(),j))
        require(self.q("UPDATE jobs SET ended=?,state=?,reason=?,report=?,digest=? WHERE id=? AND ended IS NULL",
            (ms(),state,error,saved,digest(saved) if saved else None,j)).rowcount==1,'LEDGER')
        self.event(j,state)
    def execute(self,j,text):
        try:
            with self.tx():
                require(self.active(j),'CANCELLED')
                self.q("UPDATE jobs SET state='checking' WHERE id=?",(j,))
            result=self.runner(j,text,self,lambda:self.cancelled(j),self.release)
            with self.tx():self.finish(j,'completed',report=result)
        except Exception as e:
            reason=str(e) if str(e) in {'PROVIDER_ERROR','QUOTA_LIMIT','CANCELLED','CONTENT_BLOCKED','LOCAL_CHECK_UNAVAILABLE',
                 'INVALID_OUTPUT','AUTH_REQUIRED','PROFILE_CHANGED','INPUT_SIZE',
                 'ISOLATION_FAILURE','ACCOUNT_MISMATCH','STORAGE','RELEASE','AUTH_WINDOW','AUTH_UNVERIFIED',
                 'DEADLINE','INTERRUPTED','CHECK_CHANGED'} else 'VERIFICATION_FAILED'
            with self.tx():
                cancelled=self.q('SELECT cancel FROM jobs WHERE id=?',(j,)).fetchone()[0]
                if time.monotonic()>=self.end_at:reason='DEADLINE'
                self.finish(j,'cancelled' if cancelled else 'failed','CANCELLED' if cancelled else reason)
    def call(self,name,args):
        require(type(args) is dict,'INVALID_INPUT')
        new_job=None
        with self.tx():
            if name=='council_health':
                require(set(args)<={'probe_id'},'INVALID_INPUT')
                if args:
                    probe=uid(args['probe_id'])
                    self.q('INSERT OR IGNORE INTO probes VALUES(?,?)',(probe,ms()))
                return dict(service='AI Council MCP',version='0.1.0-alpha.1',day_jst=day(),intake=self.ready(),
                   mode=worker.mode(),
                   daily_limit=None,concurrency=1,per_job_max=6,model_calls=0,**args)
            require(name in ('council_start','council_status','council_cancel','council_result'),'INVALID_INPUT')
            start=name=='council_start'
            if start:
                require(set(args)=={'request_id','text','source'} and args['source']=='explicit_user_input','EXPLICIT_INPUT_ONLY')
                request=uid(args['request_id'])
                text=content.static(args['text'])
                key=digest(request+'\n'+text)
                row=self.q('SELECT * FROM jobs WHERE request=?',(request,)).fetchone()
                if row:require(row['hash']==key,'IDEMPOTENCY_CONFLICT')
                else:
                    reason=self.ready()
                    require(reason=='READY',reason)
                    job=str(uuid.uuid4())
                    self.q("INSERT INTO jobs(id,request,hash,day,started,state) VALUES(?,?,?,?,?,'queued')",
                           (job,request,key,day(),ms()))
                    self.event(job,'accepted')
                    self.end_at=time.monotonic()+900
                    new_job=job
                    row=self.q('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
            else:
                require(set(args)=={'job_id'},'INVALID_INPUT')
                job=uid(args['job_id'])
                row=self.q('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
                if not row:return dict(code='NOT_FOUND')
            job=row['id']
            state=row['state']
            if name=='council_cancel' and row['ended'] is None and not row['cancel']:
                self.q("UPDATE jobs SET state='cancelling',cancel=? WHERE id=?",(ms(),job))
                self.event(job,'cancel_requested')
                state='cancelling'
            counts=self.q("SELECT COUNT(*),coalesce(sum(outcome='valid'),0) FROM slots WHERE job=?",(job,)).fetchone()
            result=dict(mode=worker.mode(),job_id=job,state=state,dispatches=counts[0],valid=counts[1])
            if start:result['replayed']=not new_job
            if row['reason']:result['reason']=row['reason']
            if name=='council_result' and state=='completed':
                require(row['report'] and ms()-row['ended']<7*DAY,'EXPIRED')
                require(counts[1]==6 and digest(row['report'])==row['digest'],'LEDGER')
                result['result']=json.loads(row['report'])
            if name in ('council_result','council_status'):
                label='result_read' if 'result' in result else 'status_read'
                if not self.q('SELECT 1 FROM events WHERE job=? AND event=?',(job,label)).fetchone():self.event(job,label)
        if new_job:
            self.thread=threading.Thread(target=self.execute,args=(job,text),daemon=True)
            self.thread.start()
        return result
