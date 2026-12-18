"""Offline journal and deterministic checks. No remote adapter or messaging code."""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

def encoded(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def digest(x):
    return hashlib.sha256(encoded(x).encode()).hexdigest()

def distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj

def text(x):
    return isinstance(x, str) and bool(x.strip()) and x == x.strip()

def endpoint(x):
    return text(x) and bool(re.fullmatch(r'[\w.-]+:[\w.-]+', x))

def result(code, **kw):
    return dict(code=code, **kw)

ITEM_TYPES = ('fact', 'decision', 'proposal', 'open', 'boundary', 'resource')
ROUTE = ('project', 'topic', 'source', 'target', 'kind', 'parent')
WIRE = ROUTE + ('id', 'rev', 'base', 'mode', 'hash', 'payload')
# Flag transport state mixed with business information. Never silently trim prose.
DRAFT_MARKER = re.compile(
    r'(?:本(?:条)?(?:反馈|消息|备忘|交接)(?:目前|仍|还)?(?:是|为|处于)?(?:一份)?草稿'
    r'|(?:^|[。；，,：:])(?:仅供预览|仅为草稿|草稿状态|待发送|待投递|未发送|未转发)(?:$|[。；，,！!])'
    r'|(?:尚未|还未|暂未|暂不)(?:发送|投递|转发)(?:$|[。；，,！!])'
    r'|\b(?:draft only|not yet sent|unsent draft)\b)', re.I)

def check_items(items, feedback=False, prefix='items'):
    if not isinstance(items, dict):
        return result('INVALID_ITEM', path=prefix, reason='expected object')
    for key, val in items.items():
        path = f'{prefix}.{key}'
        if not text(key) or not isinstance(val, dict):
            return result('INVALID_ITEM', path=path, reason='expected named item object')
        if val.get('type') not in ITEM_TYPES:
            return result('INVALID_ITEM', path=path+'.type', allowed=list(ITEM_TYPES),
                          hint='待确认事项使用 open。请核实含义后再改。')
        for field in ('text', 'evidence'):
            if not text(val.get(field)):
                return result('INVALID_ITEM', path=path+'.'+field, reason='non-empty text required')
        if set(val) != {'type','text','evidence'}:
            return result('INVALID_ITEM', path=path, reason='only type, text and evidence allowed')
        if feedback:
            for field, value in (('key',key),('text',val['text']),('evidence',val['evidence'])):
                error = check_note(value, path+'.'+field)
                if error:
                    return error

def check_note(value, path):
    if DRAFT_MARKER.search(re.sub(r'\s+', ' ', value.strip())) or DRAFT_MARKER.search(re.sub(r'\s+', '', value)):
        return result('LOCAL_STATUS_IN_BODY', path=path,
                      hint='把本次传输状态移到顶层 local_status，保留业务边界和未决结论，重新预览。')

def envelope(row):
    return {k:row[k] for k in WIRE}

def good_rev(value):
    return type(value) is int and value > 0

def matches_base(observed, expected):
    if expected is None:
        return observed == 'empty'
    # Python equates True and 1.0 with 1, but neither is a revision.
    return (isinstance(observed, dict) and good_rev(observed.get('rev'))
            and observed == expected)

def good_route(p):
    return (all(text(p.get(k)) for k in ROUTE[:-1]) and endpoint(p['source'])
            and endpoint(p['target']) and p['source'] != p['target']
            and ((p['kind']=='memo' and p.get('parent')=='') or
                 (p['kind']=='feedback' and text(p.get('parent')))))

def verify(q):
    """Rebuild independently from received packets. No journal or network access."""
    packets = q.get('packets')
    if set(q)-{'packets','prior'} or not isinstance(packets,list) or not packets:
        return result('INVALID_PACKET')
    prior = q.get('prior')
    if prior is not None:
        if (not isinstance(prior,dict) or set(prior)!=set(ROUTE+('rev','hash','items'))
                or not good_route(prior) or not good_rev(prior['rev']) or not prior['items']
                or check_items(prior['items'], prior['kind']=='feedback')
                or digest(prior['items'])!=prior['hash']):
            return result('INVALID_PRIOR')
    seen=set()
    for i, packet in enumerate(packets):
        if (not isinstance(packet,dict) or set(packet)!=set(WIRE) or not good_route(packet)
                or not text(packet['id']) or not good_rev(packet['rev'])
                or packet['mode'] not in ('FULL','DELTA','RESEND') or packet['id'] in seen):
            return result('INVALID_PACKET', index=i)
        seen.add(packet['id'])
        mode, base, delta = packet['mode'], packet['base'], packet['payload']
        if prior is None:
            if base is not None or mode!='FULL':
                return result('NEED_BASE', index=i)
        else:
            if any(prior[k]!=packet[k] for k in ROUTE):
                return result('WRONG_ROUTE', index=i)
            if (not isinstance(base,dict) or not good_rev(base.get('rev'))
                    or base!={'rev':prior['rev'],'hash':prior['hash']}):
                return result('BASE_MISMATCH', index=i)
            if mode=='RESEND':
                if packet['rev']!=prior['rev'] or packet['hash']!=prior['hash']:
                    return result('INVALID_RESEND', index=i)
            elif packet['rev']<=prior['rev'] or packet['hash']==prior['hash']:
                return result('INVALID_REVISION', index=i)
        if (not isinstance(delta,dict) or set(delta)!={'add','change','withdraw'}
                or not all(isinstance(m,dict) for m in delta.values())):
            return result('INVALID_DELTA', index=i)
        feedback = packet['kind']=='feedback'
        for action in ('add','change'):
            error=check_items(delta[action],feedback,f'packets[{i}].payload.{action}')
            if error:
                return error
        add,change,drop=delta['add'],delta['change'],delta['withdraw']
        for k, reason in drop.items():
            if not text(k) or not text(reason):
                return result('INVALID_WITHDRAWAL',index=i)
            if feedback:
                error=check_note(reason,f'packets[{i}].payload.withdraw.{k}') or check_note(k,'withdraw.key')
                if error:
                    return error
        old=prior['items'] if prior else {}
        if mode=='DELTA':
            if (set(add)&set(old) or set(change)&set(drop) or not (set(change)|set(drop))<=set(old)
                    or any(v==old[k] for k,v in change.items())):
                return result('INVALID_DELTA', index=i)
            merged={k:v for k,v in old.items() if k not in drop}
            merged.update(add)
            merged.update(change)
        else:
            if change or set(drop)!=set(old)-set(add):
                return result('INVALID_FULL', index=i)
            merged=dict(add)
        if not merged:
            return result('INVALID_SNAPSHOT', index=i)
        computed=digest(merged)
        if computed!=packet['hash']:
            return result('HASH_MISMATCH', index=i, computed=computed)
        prior=dict({k:packet[k] for k in ROUTE},rev=packet['rev'],hash=computed,items=merged)
    return result('VERIFIED', id=packet['id'], computed=computed, count=len(merged), snapshot=prior)

def open_journal(path, write=False):
    if path == ':memory:' or (not write and not Path(path).exists()):
        return sqlite3.connect(':memory:')
    if write:
        return sqlite3.connect(path, timeout=3)
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)

def events(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
        return []
    return [json.loads(r[0]) for r in db.execute('SELECT entry FROM events ORDER BY seq')]

def latest(db):
    return {row['id']:row for row in events(db)}

def append(db, row):
    db.execute('CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, entry TEXT NOT NULL)')
    row['at'] = datetime.now(timezone.utc).isoformat()
    db.execute('INSERT INTO events(entry) VALUES (?)', (encoded(row),))
    out=result(row['state'],id=row['id'],turn=row.get('turn'),rev=row['rev'],
               hash=row['hash'],mode=row['mode'])
    if row['state']=='RESERVED':
        out['packet']=envelope(row)
    return out

def plan(db, q):
    if any(k in q and type(q[k]) is not bool for k in ('resend','full')):
        return result('INVALID_FLAG')
    if q.get('intent') in ('draft','hold','resume'):
        return result(q['intent'].upper())
    if q.get('intent') != 'now':
        return result('NO_INTENT')
    fields = ('project','topic','source','target','kind')
    if not all(text(q.get(k)) for k in fields) or not all(endpoint(q[k]) for k in ('source','target')):
        return result('INVALID_ROUTE')
    if q['source'] == q['target']:
        return result('LOCAL_ONLY')
    if q.get('verified_target') != q['target'] or q.get('current') != q['source']:
        return result('TARGET_UNVERIFIED')
    if q.get('safe') is not True or q.get('conflict') is not False:
        return result('REVIEW_REQUIRED')
    kind, parent = q['kind'], q.get('parent','')
    records = latest(db)
    if kind == 'feedback':
        p = records.get(parent)
        if not p or p['state'] != 'ACK' or p['kind'] != 'memo' or (
            p['project'],p['topic'],p['source'],p['target']) != (
            q['project'],q['topic'],q['target'],q['source']):
            return result('BAD_PARENT')
    elif kind != 'memo' or parent != '':
        return result('BAD_KIND')
    route = dict({k:q[k] for k in fields}, parent=parent)
    rev, items = q.get('rev'), q.get('items')
    if type(rev) != int or rev < 1 or not isinstance(items,dict) or not items:
        return result('INVALID_SNAPSHOT')
    error=check_items(items,kind=='feedback')
    if error:
        return error
    withdrawn = q.get('withdraw',{})
    if not isinstance(withdrawn,dict) or any(not text(k) or not text(v) for k,v in withdrawn.items()):
        return result('INVALID_WITHDRAWAL')
    if kind=='feedback':
        for key, value in withdrawn.items():
            error=check_note(value,'withdraw.'+key) or check_note(key,'withdraw.key')
            if error:
                return error
    # local_status is never included in the snapshot, the journal or the packet.
    fingerprint = digest(items)
    rows = [r for r in records.values() if all(r[k] == v for k,v in route.items())]
    if any(r['state'] in ('RESERVED','SUBMITTED','UNKNOWN') for r in rows):
        return result('CHECK_PENDING')
    base = next((r for r in reversed(rows) if r['state']=='ACK'), None)
    if q.get('observed') == 'duplicate':
        return result('ALREADY_PRESENT')
    prior = {'rev':base['rev'],'hash':base['hash']} if base else None
    if not matches_base(q.get('observed'), prior):
        return result('BASE_MISMATCH')
    if rows and rev < max(r['rev'] for r in rows):
        return result('STALE')
    same = base and rev == base['rev']
    retry = rows and rows[-1]['state'] == 'FAILED' and rows[-1]['rev']==rev
    if any(r['rev']==rev and r['hash']!=fingerprint for r in rows):
        return result('REV_CONFLICT')
    resend = q.get('resend') is True
    if same and not resend:
        return result('DUPLICATE')
    if resend and not same:
        return result('INVALID_RESEND')
    if base and not same and fingerprint == base['hash']:
        return result('UNCHANGED')
    before = base['items'] if base else {}
    if set(withdrawn) != set(before)-set(items):
        return result('WITHDRAWAL_UNCLEAR')
    full = not base or resend or q.get('full') is True
    mode = 'RESEND' if resend else ('FULL' if full else 'DELTA')
    payload = {'add':{k:v for k,v in items.items() if k not in before or full},
               'change':{k:v for k,v in items.items() if not full and k in before and v!=before[k]},
               'withdraw':withdrawn}
    action = 'retry' if retry else ('resend' if resend else kind)
    body = dict(route, rev=rev, hash=fingerprint, base=prior, mode=mode, payload=payload,
                action=action, previous=rows[-1]['id'] if rows else '')
    return result('READY', binding=digest(body), **body)

def reserve(db, q):
    proposal = plan(db,q)
    if proposal['code'] != 'READY':
        return proposal
    auth = q.get('authorization',{})
    if not isinstance(auth,dict) or auth.get('origin')!='current_user' or auth.get('active') is not True:
        return result('NO_PERMISSION')
    if not text(auth.get('ref')) or auth.get('binding')!=proposal['binding'] or auth.get('action')!=proposal['action']:
        return result('SCOPE_CHANGED')
    if any(r['source']==q['source'] and r['auth_ref']==auth['ref'] for r in latest(db).values()):
        return result('USED_PERMISSION')
    row = dict(proposal,items=q['items'],auth_ref=auth['ref'],state='RESERVED',id=uuid.uuid4().hex)
    row.pop('code')
    return append(db,row)

def import_ack(db, q):
    # Anchor a pre-journal receipt, never reconstruct an approval or a send.
    if (q.get('intent')!='import' or q.get('kind')!='memo' or q.get('confirmed') is not True
        or not text(q.get('turn')) or not text(q.get('evidence'))
        or not matches_base(q.get('observed'), {'rev':q.get('rev'),'hash':digest(q.get('items'))})):
        return result('NEED_PROOF')
    records=latest(db)
    if any(r['target']==q['target'] and r.get('turn')==q['turn'] for r in records.values()):
        return result('TURN_IN_USE')
    fields=('project','topic','source','target','kind')
    if any(all(r[k]==q[k] for k in fields) for r in records.values()):
        return result('HAS_HISTORY')
    proposal=plan(db,dict(q,intent='now',observed='empty'))
    if proposal['code']!='READY':
        return proposal
    row=dict(proposal,items=q['items'],auth_ref=None,state='ACK',id=uuid.uuid4().hex,
             action='import',turn=q['turn'],evidence=q['evidence'])
    row.pop('code')
    return append(db,row)

def update(db, q):
    records=latest(db)
    old=records.get(q.get('id'))
    if not old:
        return result('NOT_FOUND')
    if q.get('target') != old['target']:
        return result('WRONG_TARGET')
    state=q.get('state')
    if old['state'] in ('ACK','FAILED'):
        return result('FINAL')
    if state not in ('SUBMITTED','UNKNOWN','ACK','FAILED') or not text(q.get('evidence')):
        return result('NEED_EVIDENCE')
    turn=q.get('turn')
    if turn is not None and not text(turn):
        return result('WRONG_TURN')
    if old.get('turn') and turn!=old['turn']:
        return result('WRONG_TURN')
    if state in ('SUBMITTED','ACK') and not text(turn):
        return result('NEED_TURN')
    if turn and any(r['id']!=old['id'] and r['target']==old['target'] and r.get('turn')==turn for r in records.values()):
        return result('TURN_IN_USE')
    if state == 'ACK' and (old['state']!='SUBMITTED' or q.get('confirmed') is not True):
        return result('NEED_ACK')
    if state == 'FAILED' and (turn or old.get('turn') or q.get('not_delivered') is not True):
        return result('FAILURE_UNPROVEN')
    if state=='SUBMITTED' and q.get('matched_id')!=old['id']:
        return result('NEED_MATCH')
    return append(db,dict(old,state=state,evidence=q['evidence'],turn=turn))

def run(db, op, q):
    if op=='history':
        return result('HISTORY',events=events(db))
    if op=='plan':
        return plan(db,q)
    if op not in ('reserve','update','import-ack'):
        raise ValueError('unknown operation')
    # Re-read both the base and the in-flight attempt under the same write lock.
    with db:
        db.execute('BEGIN IMMEDIATE')
        if op=='import-ack':
            return import_ack(db,q)
        return reserve(db,q) if op=='reserve' else update(db,q)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['plan','reserve','update','history','import-ack','verify'])
    parser.add_argument('db',nargs='?',help='path to the shared local journal')
    args=parser.parse_args()
    try:
        q={} if args.operation=='history' else json.load(sys.stdin,object_pairs_hook=distinct)
        if args.operation=='verify':
            if args.db is not None:
                raise ValueError('verify takes no database')
            out=verify(q)
        else:
            if not args.db:
                raise ValueError('missing journal path')
            db=open_journal(args.db,args.operation in ('reserve','update','import-ack'))
            try:
                out=run(db,args.operation,q)
            finally:
                db.close()
        print(encoded(out))
        if out['code'] not in ('VERIFIED','READY','RESERVED','SUBMITTED','ACK','FAILED','UNKNOWN','HISTORY','DRAFT','HOLD','RESUME','LOCAL_ONLY'):
            return 2
    except (OSError,sqlite3.Error,ValueError,TypeError,AttributeError,KeyError) as exc:
        print(encoded(result('STOP',detail=str(exc))),file=sys.stderr)
        return 3
    return 0

if __name__=='__main__':
    sys.exit(main())
