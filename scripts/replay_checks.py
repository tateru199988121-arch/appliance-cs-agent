# 用法（專案根目錄）：.venv/bin/python scripts/replay_checks.py
# 把目前的出口檢查與遮罩套回已存的 v3 真實模型結果，不呼叫模型。
import json,glob,sys
from pathlib import Path
sys.path.insert(0,'.')
from datetime import date
from core.permission import leaked,stale_value,active,public_only
from core.pii import mask
from retrieval.loader import load_docs
docs=load_docs(Path('data/kb')); by={d.doc_id:d for d in docs}; asof=date(2026,11,29)
n=0;bad=[]
for f in sorted(glob.glob('logs/eval-v3-real-*.json')):
    d=json.load(open(f,encoding='utf-8'))
    for r in d['results']:
        q=r['題目']
        if mask(q)!=q: bad.append((f,r['id'],'mask',mask(q)))
        if r['escalate']: continue
        n+=1
        pub=public_only(active(docs,asof))
        # 保守：用被引用文件當 evidence（比實際前三篇更嚴）
        ev=[by[c] for c in r['citations']]
        if leaked(r['客戶回覆'],docs): bad.append((f,r['id'],'leak'))
        if stale_value(r['客戶回覆'],docs,ev,asof): bad.append((f,r['id'],'stale'))
print('replayed non-escalated replies:',n,'changed:',bad)
