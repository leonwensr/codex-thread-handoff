"""Additional regression tests 31–50 for v0.2.1, using only local synthetic data."""
import copy
import json
import subprocess
import sys
import unittest
import regression as base
from regression import h,request,authorize,item,A,B

class Patch(unittest.TestCase):
    def setUp(self):
        self.db=h.open_journal(':memory:')
        self.addCleanup(self.db.close)
        self.q=request()
    def preview(self,q):
        return h.run(self.db,'plan',q)
    def send_fixture(self,q,tag):
        r=h.run(self.db,'reserve',authorize(self.db,q,tag))
        self.assertEqual(r['code'],'RESERVED')
        u=dict(id=r['id'],matched_id=r['id'],turn=tag,target=q['target'],evidence='fixture',confirmed=True)
        for state in ('SUBMITTED','ACK'):
            self.assertEqual(h.run(self.db,'update',dict(u,state=state))['code'],state)
        return r['packet']
    def feedback(self):
        a=self.send_fixture(self.q,'fixture')
        return request(kind='feedback',parent=a['id'],source=B,current=B,target=A,verified_target=A,
                       items={'result':item('proposal','建议调整安排，尚未采纳、未执行。')})
    def pair(self,full=False):
        a=self.send_fixture(self.q,'first')
        q=request(rev=2,observed={'rev':1,'hash':a['hash']},full=full,withdraw={'idea':'D3'})
        q['items'].pop('idea')
        q['items']['scene']=item('fact','新场地')
        q['items']['time']=item('open','几点出发？')
        return a,self.send_fixture(q,'second'),q['items']
    def check(self,packets,code,prior=None):
        before=copy.deepcopy(packets)
        res=h.verify({'packets':packets,'prior':prior})
        self.assertEqual(res['code'],code)
        self.assertEqual(packets,before)
        if code!='VERIFIED':
            self.assertNotIn('snapshot',res)
        return res
    def test_31(self):
        """question 错误给出条目路径和六种合法类型，未占位"""
        self.q['items']['access']=item('question','保密样本')
        r=h.run(self.db,'reserve',self.q)
        self.assertEqual((r['code'],r['path']),('INVALID_ITEM','items.access.type'))
        self.assertEqual(set(r['allowed']),{'open','resource','fact','decision','proposal','boundary'})
        self.assertNotIn('保密样本',h.encoded(r))
        self.assertFalse(h.events(self.db))
    def test_32(self):
        """六类同存，待确认项 open 可直接预览"""
        self.q['items']={k:item(k,k) for k in ('fact','open','decision','proposal','boundary','resource')}
        self.assertEqual(self.preview(self.q)['code'],'READY')
    def test_33(self):
        """事项缺证据时精确指向 evidence"""
        del self.q['items']['scene']['evidence']
        self.assertEqual(self.preview(self.q)['path'],'items.scene.evidence')
    def test_34(self):
        """错误类型不能被脚本自动提升为已确认决定"""
        self.q['items']['scene']['type']='Decision'
        self.assertEqual(self.preview(self.q)['code'],'INVALID_ITEM')
        self.assertEqual(self.q['items']['scene']['type'],'Decision')
    def test_35(self):
        """接收端能定位到错误增量包的类型字段"""
        a,b,_=self.pair()
        b['payload']['add']['time']['type']='question'
        self.assertEqual(self.check([a,b],'INVALID_ITEM')['path'],'packets[1].payload.add.time.type')
    def test_36(self):
        """只读命令从实收首包和增量重算，未使用数据库"""
        a,b,items=self.pair()
        proc=subprocess.run([sys.executable,'-B',str(base.SCRIPT),'verify'],text=True,
            input=json.dumps(dict(packets=[a,b])),capture_output=True,check=True)
        out=json.loads(proc.stdout)
        self.assertEqual((out['code'],out['snapshot']['items'],out['computed']),('VERIFIED',items,b['hash']))
    def test_37(self):
        """仅用上一份独立快照和新增量可重建相同结果"""
        a,b,items=self.pair()
        self.assertEqual(self.check([b],'VERIFIED',self.check([a],'VERIFIED')['snapshot'])['snapshot']['items'],items)
    def test_38(self):
        """没有基准只拿到 DELTA 时拒绝验算"""
        a,b,_=self.pair()
        self.check([b],'NEED_BASE')
    def test_39(self):
        """来件改字而保留旧摘要时阻断，不返回新快照"""
        a,b,_=self.pair()
        b['payload']['add']['time']['text']='改字'
        self.assertNotEqual(self.check([a,b],'HASH_MISMATCH')['computed'],b['hash'])
    def test_40(self):
        """篡改历史快照或来件基准分别拦截"""
        a,b,_=self.pair()
        old=self.check([a],'VERIFIED')['snapshot']
        old['items'].pop('action')
        self.check([b],'INVALID_PRIOR',old)
        b['base']['rev']=999
        self.check([a,b],'BASE_MISMATCH')
    def test_41(self):
        """同摘要但交接项目、主题或接收端变化时拒绝串线"""
        a,b,_=self.pair()
        for patch in (dict(topic='other'),dict(project='other'),dict(target='other:app')):
            self.check([a,dict(b,**patch)],'WRONG_ROUTE')
    def test_42(self):
        """非法覆盖、撤销与修改冲突、重复编号均拒绝"""
        a,b,_=self.pair()
        c=copy.deepcopy(b)
        c['payload']['add']['action']=item('fact','重写')
        self.check([a,c],'INVALID_DELTA')
        b['payload']['withdraw']['scene']='冲突'
        self.check([a,b],'INVALID_DELTA')
        self.check([a,a],'INVALID_PACKET')
    def test_43(self):
        """全文更新准确包含撤销，遗漏撤销证据不放行"""
        a,b,items=self.pair(True)
        self.assertEqual(self.check([a,b],'VERIFIED')['snapshot']['items'],items)
        b['payload']['withdraw'].clear()
        self.check([a,b],'INVALID_FULL')
    def test_44(self):
        """同版重发只允许同摘要正文"""
        a=self.send_fixture(self.q,'v1')
        b=self.send_fixture(dict(self.q,resend=True,observed=dict(rev=1,hash=a['hash'])),'again')
        self.check([a,b],'VERIFIED')
        self.check([a,dict(b,rev=2)],'INVALID_RESEND')
    def test_45(self):
        """顶层草稿状态不进入许可摘要、正式包或事件库"""
        q=self.feedback()
        old=self.preview(q)
        q['local_status']='仅供预览，未发送'
        self.assertEqual(self.preview(q),old)
        p=self.send_fixture(q,'feedback')
        for k in ('local_status','仅供预览','未发送'):
            self.assertNotIn(k,h.encoded([p,h.events(self.db)]))
        self.check([p],'VERIFIED')
    def test_46(self):
        """旧版实测同款草稿说明拦在反馈正文外，不删除业务内容"""
        q=self.feedback()
        q['items']['result']['text']='仅留存讨论，禁止对外发布。本反馈为草稿，未发送、未转发，未代为作出决定。'
        r=self.preview(q)
        self.assertEqual((r['code'],r['path']),('LOCAL_STATUS_IN_BODY','items.result.text'))
        self.assertIn('禁止对外发布',q['items']['result']['text'])
    def test_47(self):
        """本地状态藏进依据、附加字段或撤销说明时停止"""
        q=self.feedback()
        q['items']['result']['evidence']='待发送'
        self.assertEqual(self.preview(q)['code'],'LOCAL_STATUS_IN_BODY')
        q['items']['result']['evidence']='真实证据'
        q['items']['result']['status']='draft'
        self.assertEqual(self.preview(q)['code'],'INVALID_ITEM')
        del q['items']['result']['status']
        q['withdraw']={'old':'未发送'}
        self.assertEqual(self.preview(q)['code'],'LOCAL_STATUS_IN_BODY')
    def test_48(self):
        """业务上的尚未采纳、禁止发布、公告未发布均保留"""
        q=self.feedback()
        q['items']['guard']=item('boundary','禁止对外发布。展览公告尚未发布。')
        self.assertEqual(self.preview(q)['payload']['add'],q['items'])
    def test_49(self):
        """收件端即使摘要正确也拒绝反馈中的旧草稿标记"""
        p=self.send_fixture(self.feedback(),'fb')
        p['payload']['add']['result']['text']='本反馈为草稿'
        p['hash']=h.digest(p['payload']['add'])
        self.check([p],'LOCAL_STATUS_IN_BODY')
    def test_50(self):
        """本地写着准备好不代表有发送许可，暂停意图仍有效"""
        q=dict(self.feedback(),local_status='ready')
        self.assertEqual(h.run(self.db,'reserve',q)['code'],'NO_PERMISSION')
        self.assertEqual(h.run(self.db,'reserve',dict(q,intent='hold'))['code'],'HOLD')
        self.assertEqual(len(h.events(self.db)),3)

if __name__=='__main__':
    tests=list(unittest.defaultTestLoader.loadTestsFromTestCase(Patch))
    if len(tests)!=20:
        raise SystemExit('Expected 20 targeted cases')
    print('ID\t场景及断言\t结果')
    ok=0
    for t in tests:
        r=unittest.TestResult()
        t.run(r)
        passed=r.wasSuccessful() and not r.skipped and r.testsRun==1
        print(t._testMethodName[-2:],t.shortDescription(),'PASS' if passed else 'FAIL',sep='\t')
        for _,msg in r.errors+r.failures:
            print(msg,file=sys.stderr)
        ok+=int(passed)
    print(f'{ok}/20 targeted cases passed',file=sys.stderr)
    sys.exit(0 if ok==20 else 1)
