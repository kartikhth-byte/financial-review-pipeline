"""Report receipt counts and refuse to certify incomplete or inconsistent storage."""
import hashlib,json,sys
from pathlib import Path
base=Path(sys.argv[1]).resolve()
def read(rel): return json.loads((base/rel).read_text(encoding='utf-8'))
def require(x,msg):
 if not x:raise SystemExit('STOP. '+msg)
case=read('receipts/process_email.json')
proof=read('receipts/stage_counts.json')
require(case['case_id']==proof['case_id']==base.name,'Case identity mismatch')
require(not case.get('proof_pending',True) and case.get('proof_mismatches')==proof['red']==0,'Check the stage counts before continuing')
require(read('receipts/a2_admission.json')['status']=='ok','Admission did not pass')
print('Case checks', len(proof['rows']), ' mismatches',proof['red'])
print('Messages',case['messages'],' MIME parts',len(case['mime_parts']))
count=0
for d in case['documents']:
 print(d.get('run','Container or excluded part'),d['status'],d.get('reason',''))
 if not d.get('document_id'):continue
 require(d.get('status')=='ready','Resolve this document before treating the case as complete')
 folder=(base/d['run']).resolve()
 require(folder.is_relative_to(base/'documents'),'Unexpected document location')
 r=read(folder/'receipts/c2_verify.json')
 require(r['document']['case_id']==case['case_id'] and r['document']['document_id']==d['document_id'],'Storage receipt is for a different document')
 n=r['chunks_expected']
 require(r['status']=='ok' and n==r['stored']==r['indexed']==d['chunks'] and not any(r.get(k) for k in ('missing_from_db','stored_not_indexed','unexpected_sources','invalid_embeddings','chunks_in_db_not_from_this_run')),'Storage or indexing discrepancy')
 require(all(row['status']=='ok' for row in r['source_readback']),'Source readback discrepancy')
 if d.get('detected_type')=='pdf':
  require(d.get('structure_reader')=='docling' and read(folder/'receipts/t0_layout.json')['status']=='ok','Docling was missing or did not complete')
  print('   PDF pages',d['pages'],' layout holds',d.get('values_held_layout_uncertain'))
 count+=n
 print('   expected / stored / indexed',n,r['stored'],r['indexed'])
require(case['status']=='ok' and count>0,'Case requires review')
print('Stored and indexed chunks',count)
print('Conversation',read('receipts/conversation.json').get('status','unknown'))
print('These are receipt checks. Inspect held items and run check_case.py against the database.')
