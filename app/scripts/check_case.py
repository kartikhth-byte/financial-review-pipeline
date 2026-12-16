#!/usr/bin/env python3
from pathlib import Path
import argparse,json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import db,documents
from admin.screen import screen
p=argparse.ArgumentParser()
p.add_argument('--case',type=Path,required=True)
p.add_argument('--persist',action='store_true')
args=p.parse_args()
with db.connect(raw=True) as conn:
    case=args.case.resolve()
    cid=json.loads((case/'receipts/process_email.json').read_text())['case_id']
    docs=[d for d in documents.catalog(conn) if d['case_id']==cid]
    if not docs or any(Path(d['run_path']).parent.parent!=case for d in docs):
        sys.exit('Case does not match the selected database')
    result=screen(conn,case,persist=args.persist)
    print(json.dumps(result,default=str))
    sys.exit(int(bool(result['red'])))

