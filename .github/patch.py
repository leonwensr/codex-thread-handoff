"""Validate the public tree, run synthetic regressions and build only the installable files."""
from pathlib import Path
import hashlib
import os
import re
import stat
import subprocess
import sys
import unittest
import zipfile

NAME = 'codex-thread-handoff'
ENTRY = NAME + '/SKILL.md'
PROGRAM = NAME + '/scripts/handoff.py'
SKILL = {ENTRY, PROGRAM, NAME + '/agents/openai.yaml', NAME + '/references/journal.md',
         *(NAME + '/templates/' + n + '.md' for n in ('ledger','projects','decisions'))}
FILES = SKILL | {'README.md', 'LICENSE', '.gitignore', 'tests/regression.py', 'tests/patch.py',
                 '.github/patch.py', '.github/workflows/patch.yml'}
VERSION = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
PRIVATE = re.compile(r'(?i)/users/|/home/|/private/|/volumes/|[a-z]:\\|~/|thread://|https?://|'
                     r'@|\.codex|local_counts|HANDOFF_NO_STATS|CODEX_THREAD_ID|\+local|\.counts|'
                     r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}|[0-9a-f]{20,}|gh[pousr]_|github_pat_|'
                     r'sk-[a-z0-9]{12}|BEGIN .*PRIVATE KEY|ssh-ed25519|AKIA[A-Z0-9]{16}|'
                     r'\b1[3-9]\d{9}\b|[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff]')

def check(ok, message):
    if not ok:
        raise ValueError(message)

def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()

def data(ref, path):
    return subprocess.check_output(['git','show',ref+':'+path])

def version(ref):
    matches = re.findall(r'^  version: "('+VERSION+r')"$', data(ref,ENTRY).decode(), re.M)
    check(len(matches)==1,'Invalid public version')
    return matches[0]

def tree(ref):
    result={}
    for row in git('ls-tree','-r',ref).splitlines():
        meta,path=row.split('\t',1)
        mode,kind,oid=meta.split()
        check(mode=='100644' and kind=='blob','Regular files only')
        check(path in FILES or re.fullmatch(r'tests/fix_[0-9]+_[0-9]+_[0-9]+\.py',path),'Unexpected file')
        result[path]=oid
    check(FILES <= result.keys(),'Missing public files')
    return result

def audit(ref):
    files=tree(ref)
    v=version(ref)
    for path in files:
        if path.startswith('.github/'):
            continue
        raw=data(ref,path)
        check(len(raw)<150000 and not PRIVATE.search(raw.decode()),'Private or unsupported content')
    check(('**'+NAME+' · v'+v+'**') in data(ref,'README.md').decode()
          and (NAME+'-v'+v+'.zip') in data(ref,'README.md').decode(),'README version mismatch')
    return files,v

def verify(base,ref,title):
    check(git('rev-list','--parents','-1',ref).split()==[git('rev-parse',ref),git('rev-parse',base)],
          'Require one new commit on main')
    before,old=audit(base)
    after,v=audit(ref)
    a,b,c=map(int,old.split('.'))
    check(v==f'{a}.{b}.{c+1}','Only the next patch is eligible')
    check(re.fullmatch(r'fix: v'+re.escape(v)+r' 修复[一-鿿A-Za-z0-9，、（） ]{3,64}',title)
          and not PRIVATE.search(title),'Expected a public bug-fix summary')
    check(not re.search('新增|新功能|引入|重构|升级|扩展|不兼容|增加|新支持|支持新',title),'Needs manual review')
    regression='tests/fix_'+v.replace('.','_')+'.py'
    changed={k for k in before.keys()|after.keys() if before.get(k)!=after.get(k)}
    check(regression in changed and regression not in before and before.keys()<=after.keys(),'New regression required')
    check(changed <= {ENTRY,PROGRAM,NAME+'/references/journal.md','README.md',regression},'Scope change')
    check(data(base,'README.md').replace(('v'+old).encode(),('v'+v).encode(),2)==data(ref,'README.md'),
          'Only update the two current version references')
    check(data(base,ENTRY).split(b'---',2)[1].replace(old.encode(),v.encode())==
          data(ref,ENTRY).split(b'---',2)[1],'Skill selection or metadata changed')
    check(data(base,ENTRY).replace(old.encode(),v.encode(),1)!=data(ref,ENTRY)
          or PROGRAM in changed or NAME+'/references/journal.md' in changed,'Empty release')
    for line in git('diff','--no-ext-diff','--unified=0',base,ref,'--',PROGRAM).splitlines():
        if line.startswith(('+','-')):
            check(not re.search(r'\b(import|argparse|add_argument|subprocess|eval|exec|__import__|os|socket|requests|urllib|chmod|unlink)\b|CREATE TABLE|DROP TABLE',line),
                  'New dependency, permission, storage or interface requires review')
    return v

def package(ref,folder):
    _,v=audit(ref)
    out=Path(folder)/(NAME+'-v'+v+'.zip')
    with zipfile.ZipFile(out,'x') as z:
        for path in sorted(SKILL|{'LICENSE'}):
            info=zipfile.ZipInfo(NAME+'/LICENSE' if path=='LICENSE' else path, (2026,12,18,0,0,0))
            info.create_system=3
            info.external_attr=(stat.S_IFREG|0o644)<<16
            z.writestr(info,data(ref,path),compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(out) as z:
        check(z.testzip() is None and len(z.namelist())==8,'Invalid installation archive')
    return out,hashlib.sha256(out.read_bytes()).hexdigest()

def tests():
    for name,total in [('regression',30),('patch',20)]:
        out=subprocess.check_output([sys.executable,'-B','tests/'+name+'.py'],text=True,timeout=90)
        check(sum(line.endswith('\tPASS') for line in out.splitlines())==total,'Incomplete suite')
    for file in sorted(Path('tests').glob('fix_*.py')):
        subprocess.run([sys.executable,'-B','-m','unittest','discover','-s','tests','-p',file.name],
                       check=True,timeout=60)
        sys.path.insert(0,str(Path('tests').resolve()))
        suite=unittest.defaultTestLoader.discover('tests',pattern=file.name)
        check(suite.countTestCases()>0,'Empty suite')

if __name__=='__main__':
    if sys.argv[1]=='verify':
        base=sys.argv[2]
        title=git('log','-1','--format=%B')
        if title.startswith('fix: v'):
            v=verify(base,'HEAD',title)
            check('v'+v not in git('tag','--list').splitlines(),'Tag exists')
            print('tag=v'+v)
        else:
            audit('HEAD')
            print('tag=')
    elif sys.argv[1]=='tests':
        tests()
    elif sys.argv[1]=='package':
        print(package('HEAD',sys.argv[2])[1])
    else:
        sys.exit(2)
