"""Run the exact test references behind the original 146 audit rows."""
from pathlib import Path
import json,sys,os,unittest,collections
ROOT=Path(__file__).resolve().parent
T=ROOT/'app/tests'
os.chdir(T)
sys.path[:0]=[str(T),str(ROOT/'app/pipeline')]
for name in list(os.environ):
 if name.startswith(('ANTHROPIC_', 'OPENAI_', 'RUNPOD_', 'PIPELINE_', 'LANGSMITH_')) or name.endswith(('_BUDGET_USD', '_LEDGER')):
  del os.environ[name]
os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',LANGSMITH_TRACING='false',EMBED_BACKEND='hash',EMBED_DIM='384',SLICE_BUDGET_USD='0',RUN_BUDGET_USD='0',ANSWER_BUDGET_USD='0',OCR_BUDGET_USD='0')
evidence=json.loads((ROOT/'evidence/audit.json').read_text())['evidence']
needed={ref for row in evidence for ref in row['tests']}
if len(evidence)!=146 or len({r['id'] for r in evidence})!=146 or len(needed)!=218:raise SystemExit('Incomplete audit index')
def flatten(s):
 for x in s:
  if isinstance(x,unittest.TestSuite):yield from flatten(x)
  else:yield x
loader=unittest.TestLoader()
suite=loader.loadTestsFromNames(sorted({r.split('.')[0] for r in needed}))
if loader.errors:raise SystemExit('\n'.join(loader.errors))
selected=[];seen=set()
for test in flatten(suite):
 target=test.__class__.__module__+'.'+test._testMethodName
 if target in needed:
  selected.append(test);seen.add(target)
if needed!=seen:raise SystemExit('Missing test coverage '+str(sorted(needed-seen)))
if '--list' in sys.argv:
 print(len(evidence),'findings,',len(seen),'distinct test references,',len(selected),'test methods')
else:
 result=unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))
 if not result.wasSuccessful() or result.skipped or result.expectedFailures or result.testsRun!=len(selected):sys.exit(1)
 print('All 146 audit entries had their listed regression tests executed. Review acceptance is separate.')
