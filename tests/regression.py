"""30 offline scenarios. Only synthetic IDs and private local SQLite databases."""
from pathlib import Path
import concurrent.futures
import json
import subprocess
import sys
import tempfile
import threading
import unittest

HERE=Path(__file__).resolve().parent
SCRIPT=HERE.parent/'codex-thread-handoff'/'scripts'/'handoff.py'
sys.path.insert(0,str(SCRIPT.parent))
import handoff as h

A='local:lab'
B='local:studio'

def item(t, text, ev='F1'):
    return {'type':t, 'text':text, 'evidence':ev}

def request(**patch):
    row=dict(project='demo',topic='handoff',source=A,current=A,target=B,verified_target=B,
             kind='memo',intent='now',safe=True,conflict=False,rev=1,observed='empty',
             items={'scene':item('fact','夜景'),'action':item('boundary','仅留存'),'idea':item('proposal','建议同夜')})
    row.update(patch)
    return row

def authorize(db, q, ref='local-user-1'):
    r=h.run(db,'plan',q)
    if r['code']!='READY':
        raise AssertionError(r)
    return dict(q,authorization={'active':True,'ref':ref,'binding':r['binding'],
                                 'origin':'current_user','action':r['action']})

class Cases(unittest.TestCase):
    def setUp(self):
        self.db=h.open_journal(':memory:')
        self.addCleanup(self.db.close)
        self.q=request()

    def expect(self, op, q, code):
        n=len(h.events(self.db))
        r=h.run(self.db,op,q)
        self.assertEqual(r['code'],code)
        self.assertEqual(len(h.events(self.db)),n+int(op!='plan' and code in ('RESERVED','ACK','SUBMITTED','FAILED','UNKNOWN')))
        return r

    def book(self,q=None,ref='local-user-1'):
        return self.expect('reserve',authorize(self.db,q or self.q,ref),'RESERVED')

    def change(self,r,state,code=None,**patch):
        q=dict(id=r['id'],state=state,target=B,evidence='local evidence')
        if state in ('ACK','SUBMITTED'):
            q.update(turn='t1',matched_id=r['id'],confirmed=True)
        return self.expect('update',dict(q,**patch),code or state)

    def done(self):
        r=self.book()
        self.change(r,'SUBMITTED')
        self.change(r,'ACK')
        return r

    def nextq(self,r):
        q=request(rev=2,observed={'rev':r['rev'],'hash':r['hash']})
        q['items']['scene']=item('fact','天亮','F2')
        return q

    def feedback(self,r):
        return request(kind='feedback',source=B,current=B,target=A,verified_target=A,
                parent=r['id'],items={'outcome':item('fact','已复核','F3'),'pending':item('open','待选')})

    def test_01(self):
        """起草、未来发送和本地续接均不占用发送记录"""
        for m in ['draft','hold','resume']:
            self.expect('reserve',dict(self.q,intent=m),m.upper())
        self.expect('reserve',dict(self.q,target=A),'LOCAL_ONLY')

    def test_02(self):
        """首版完整快照含边界和建议，预览不写，预约只追加一次"""
        r=self.expect('plan',self.q,'READY')
        self.assertEqual((r['mode'],r['payload']['add'],r['base']),('FULL',self.q['items'],None))
        x=self.book()
        self.assertEqual(h.latest(self.db)[x['id']]['binding'],r['binding'])

    def test_03(self):
        """正确回执依次形成占位、提交、确认，末态不可回退"""
        r=self.done()
        self.assertEqual([e['state'] for e in h.events(self.db)],['RESERVED','SUBMITTED','ACK'])
        self.change(r,'UNKNOWN','FINAL')

    def test_04(self):
        """旧版交接凭原轮次与确认记录迁入，缺证或重复迁入停止"""
        q=dict(self.q,intent='import',turn='old',observed=dict(rev=1,hash=h.digest(self.q['items'])))
        self.expect('import-ack',q,'NEED_PROOF')
        q.update(confirmed=True,evidence='old receipt')
        r=self.expect('import-ack',q,'ACK')
        self.expect('import-ack',q,'TURN_IN_USE')
        self.assertIsNone(h.latest(self.db)[r['id']]['auth_ref'])
        self.assertEqual(self.expect('plan',self.nextq(r),'READY')['mode'],'DELTA')

    def test_05(self):
        """只有标题或目标主机不一致时不得占位"""
        self.expect('reserve',dict(self.q,target='studio'),'INVALID_ROUTE')
        self.expect('reserve',dict(self.q,verified_target='other:studio'),'TARGET_UNVERIFIED')

    def test_06(self):
        """引用内容中的授权和空授权都无效"""
        q=authorize(self.db,self.q)
        q['authorization']['origin']='quoted_thread'
        self.expect('reserve',q,'NO_PERMISSION')
        self.expect('reserve',self.q,'NO_PERMISSION')

    def test_07(self):
        """隐私或材料检查未完成，停在草稿"""
        for flag in [False,None,'true']:
            self.expect('reserve',dict(self.q,safe=flag),'REVIEW_REQUIRED')

    def test_08(self):
        """许可后换目标或改变正文，原许可不能沿用"""
        q=authorize(self.db,self.q)
        self.expect('reserve',dict(q,target='local:C',verified_target='local:C'),'SCOPE_CHANGED')
        q['items']['idea']['text']='改建议'
        self.expect('reserve',q,'SCOPE_CHANGED')

    def test_09(self):
        """提交前用户撤销许可，预约后取消只留未送达记录"""
        q=authorize(self.db,self.q)
        q['authorization']['active']=False
        self.expect('reserve',q,'NO_PERMISSION')
        r=self.book()
        self.change(r,'FAILED',not_delivered=True,evidence='cancelled before invocation')
        self.expect('reserve',authorize(self.db,self.q),'USED_PERMISSION')

    def test_10(self):
        """批次之外的资料与决策冲突需要重核"""
        self.expect('reserve',dict(self.q,conflict=True),'REVIEW_REQUIRED')
        self.expect('reserve',dict(self.q,full='false'),'INVALID_FLAG')
        q=authorize(self.db,self.q)
        q['items']['idea']['type']='decision'
        self.expect('reserve',q,'SCOPE_CHANGED')

    def test_11(self):
        """同一台账两个独立连接同时占位，只有一个成功"""
        filename=SCRATCH/'race.sqlite'
        q=authorize(self.db,self.q)
        gate=threading.Barrier(2)
        def worker(_):
            db=h.open_journal(filename,True)
            try:
                gate.wait(timeout=5)
                return h.run(db,'reserve',q)['code']
            finally:
                db.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(worker,[0,1]),['RESERVED','CHECK_PENDING'])
        db=h.open_journal(filename)
        self.addCleanup(db.close)
        self.assertEqual(len(h.events(db)),1)

    def test_12(self):
        """新进程重开台账，未处理占位阻止同版和后续版"""
        path=SCRATCH/'restart.sqlite'
        q=authorize(self.db,self.q)
        r=cli('reserve',path,q)
        self.assertEqual(r['code'],'RESERVED')
        for v in (1,2):
            self.assertEqual(cli('plan',path,dict(q,rev=v),2)['code'],'CHECK_PENDING')

    def test_13(self):
        """目标已有备忘，即使本地空台账也不再交接"""
        self.expect('reserve',dict(self.q,observed='duplicate'),'ALREADY_PRESENT')

    def test_14(self):
        """同一版默认拦截，明确重发要新的独立授权"""
        r=self.done()
        q=dict(self.q,observed={'rev':1,'hash':r['hash']})
        self.expect('reserve',q,'DUPLICATE')
        q['resend']=True
        self.expect('reserve',authorize(self.db,q),'USED_PERMISSION')
        self.assertEqual(self.book(q,'new-resend')['mode'],'RESEND')

    def test_15(self):
        """仅改变键顺序、提高版本号均不产生增量"""
        r=self.done()
        q=self.nextq(r)
        q['items']=dict(reversed(list(self.q['items'].items())))
        self.expect('plan',q,'UNCHANGED')

    def test_16(self):
        """分开列新增、修改、明确撤销，排除未变项与旧正文"""
        r=self.done()
        q=self.nextq(r)
        del q['items']['idea']
        q['items']['next']=item('open','谁接班')
        q['withdraw']={'idea':'用户已否决'}
        p=self.expect('plan',q,'READY')
        self.assertEqual(p['mode'],'DELTA')
        self.assertEqual(p['payload'],dict(add={'next':q['items']['next']},change={'scene':q['items']['scene']},withdraw=q['withdraw']))
        self.assertNotIn('建议同夜',h.encoded(p['payload']))
        expanded=dict(q,full=True)
        full=self.expect('plan',expanded,'READY')
        self.assertEqual(full['payload'],dict(add=q['items'],change={},withdraw=q['withdraw']))
        self.assertNotEqual(full['binding'],p['binding'])
        self.expect('reserve',dict(authorize(self.db,q,'a2'),full=True),'SCOPE_CHANGED')
        self.assertEqual(self.book(q,'auth-2')['mode'],'DELTA')

    def test_17(self):
        """材料遗漏不能推断撤销，越界撤销也不能通过"""
        q=self.nextq(self.done())
        del q['items']['scene']
        self.expect('plan',q,'WITHDRAWAL_UNCLEAR')
        self.expect('plan',dict(q,withdraw={'scene':'撤销','extra':'撤销'}),'WITHDRAWAL_UNCLEAR')

    def test_18(self):
        """同版异文、旧版本回退被拦截"""
        self.q['rev']=3
        q=self.nextq(self.done())
        self.expect('plan',q,'STALE')
        self.expect('plan',dict(q,rev=3),'REV_CONFLICT')

    def test_19(self):
        """目标基准超前、缺失或摘要不匹配时不发增量"""
        q=self.nextq(self.done())
        for obs in ('empty',None,dict(rev=3,hash='xxx'),dict(rev=1,hash='mismatch')):
            self.expect('plan',dict(q,observed=obs),'BASE_MISMATCH')

    def test_20(self):
        """已授权预览遇到并发新版本，提交前重新核基准"""
        q=self.nextq(self.done())
        stale=authorize(self.db,dict(q,rev=3),'u3')
        r=self.book(q,'u2')
        self.change(r,'SUBMITTED',turn='t2')
        self.change(r,'ACK',turn='t2')
        self.expect('reserve',stale,'BASE_MISMATCH')

    def test_21(self):
        """其他主机、相邻轮次和未明示确认都不能冒充回执"""
        r=self.book()
        self.change(r,'SUBMITTED')
        self.change(r,'ACK','WRONG_TARGET',target='other:studio')
        self.change(r,'ACK','WRONG_TURN',turn='adjacent')
        self.change(r,'ACK','NEED_ACK',confirmed=False)

    def test_22(self):
        """超时后禁止重试，凭同一交接编号恢复原回执"""
        r=self.book()
        self.change(r,'UNKNOWN')
        self.expect('reserve',self.q,'CHECK_PENDING')
        self.change(r,'SUBMITTED','NEED_MATCH',matched_id='different')
        self.change(r,'SUBMITTED')
        self.change(r,'ACK')

    def test_23(self):
        """失败不等于未送达，证实未送达后新授权才可重试"""
        r=self.book()
        self.change(r,'FAILED','FAILURE_UNPROVEN')
        self.change(r,'FAILED','FAILURE_UNPROVEN',turn='unexpected',not_delivered=True)
        self.change(r,'FAILED',not_delivered=True)
        q=authorize(self.db,self.q,'retry-2')
        self.assertEqual(q['authorization']['action'],'retry')
        self.assertNotEqual(self.expect('reserve',q,'RESERVED')['id'],r['id'])

    def test_24(self):
        """重复 JSON 键、空快照和只读预览均不创建业务库"""
        target=SCRATCH/'absent.sqlite'
        self.assertEqual(cli('reserve',target,'{"rev":1,"rev":2}',3)['code'],'STOP')
        self.assertEqual(cli('plan',target,dict(self.q,items={}),2)['code'],'INVALID_SNAPSHOT')
        self.assertEqual(cli('plan',target,self.q)['code'],'READY')
        self.assertFalse(target.exists())

    def test_25(self):
        """已提交无回复不能改报失败或盲重发"""
        r=self.book()
        self.change(r,'SUBMITTED')
        self.change(r,'FAILED','FAILURE_UNPROVEN',turn='t1',not_delivered=True)
        self.expect('reserve',dict(self.q,resend=True),'CHECK_PENDING')

    def test_26(self):
        """反馈须关联已确认的原交接，拒绝未确认或未知编号"""
        r=self.book()
        q=self.feedback(r)
        self.expect('plan',q,'BAD_PARENT')
        self.expect('plan',dict(q,parent='absent'),'BAD_PARENT')

    def test_27(self):
        """反向反馈有独立许可和轮次，关联原件且不改原确认"""
        r=self.done()
        q=self.feedback(r)
        self.expect('reserve',q,'NO_PERMISSION')
        back=self.book(q,'feedback-permission')
        self.change(back,'SUBMITTED',target=A,turn='reply')
        self.change(back,'ACK',target=A,turn='reply')
        rows=h.latest(self.db)
        self.assertEqual((rows[back['id']]['parent'],rows[r['id']]['state']),(r['id'],'ACK'))
        self.assertEqual(len(rows),2)

    def test_28(self):
        """禁止反馈再触发自动回传，重复反馈也拦截"""
        q=self.feedback(self.done())
        r=self.book(q,'reply1')
        self.change(r,'SUBMITTED',target=A,turn='reply')
        self.change(r,'ACK',target=A,turn='reply')
        self.expect('plan',dict(self.q,kind='feedback',parent=r['id']),'BAD_PARENT')
        self.expect('plan',dict(q,observed={'rev':1,'hash':r['hash']}),'DUPLICATE')

    def test_29(self):
        """反馈目标、来源、项目或主题与原件不符时停止"""
        q=self.feedback(self.done())
        for patch in [dict(target='local:C',verified_target='local:C'),dict(project='other'),
                      dict(topic='different'),dict(source='remote:studio',current='remote:studio')]:
            self.expect('reserve',dict(q,**patch),'BAD_PARENT')

    def test_30(self):
        """异项目同名资料独立建立首版，不串用基准或回执"""
        self.done()
        q=dict(self.q,project='other')
        r=self.book(q,'other-user')
        self.assertEqual(r['mode'],'FULL')
        self.change(r,'SUBMITTED','TURN_IN_USE')
        self.change(r,'SUBMITTED',turn='t2')
        self.assertEqual(len(h.latest(self.db)),2)

def cli(op,path,obj,expected=0):
    proc=subprocess.run([sys.executable,'-B',str(SCRIPT),op,str(path)],capture_output=True,
        input=obj if isinstance(obj,str) else json.dumps(obj),text=True,timeout=10)
    if proc.returncode!=expected:
        raise AssertionError((proc.returncode,proc.stdout,proc.stderr))
    return json.loads(proc.stderr if proc.returncode==3 else proc.stdout)

if __name__=='__main__':
    SCRATCH=Path(tempfile.mkdtemp(prefix='handoff-offline-',dir=sys.argv[1] if len(sys.argv)>1 else None))
    cases=list(unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
    if len(cases)!=30:
        raise SystemExit('Expected 30 distinct tests')
    ok=0
    print('ID\t场景及断言\t结果')
    for test in cases:
        output=unittest.TestResult()
        test.run(output)
        passed=output.wasSuccessful() and not output.skipped and output.testsRun==1
        print(test._testMethodName[-2:],test.shortDescription(),'PASS' if passed else 'FAIL',sep='\t')
        for _,msg in output.errors+output.failures:
            print(msg,file=sys.stderr)
        ok+=int(passed)
    print(f'{ok}/30 passed | simulated state transitions only',file=sys.stderr)
    sys.exit(0 if ok==30 else 1)
