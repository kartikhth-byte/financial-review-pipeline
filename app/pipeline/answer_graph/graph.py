"""Question graph. Model proposals can select evidence but cannot author source metadata."""
import os
import json
import operator
from contextlib import contextmanager
from threading import Lock
from weakref import WeakValueDictionary
import re
from . import GRAPH_VERSION, references as refs
import time
from typing import Annotated, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, interrupt, Command
from langchain_core.callbacks import BaseCallbackHandler
from .checks import calculate, check_use, fact, page_check, release, verify_fact
from .retrieval import build_tools
from .models import schema, digest
from budget import BudgetStop, BudgetCorruption


def accumulate(previous, new):
    """Only plan and collect reset these channels. Worker branches append."""
    return [] if new is None else previous + new


class State(TypedDict,total=False):
    question:str
    original_question:str
    previous_problems:list
    retryable:bool
    case_id:str
    documents:list
    context:list
    task:str
    pages:list
    pending:list
    parents:dict
    depth:int
    read_errors:Annotated[list,accumulate]
    follow_incomplete:bool
    visited:dict
    ref_stack:list
    branches:list
    batches:Annotated[list,accumulate]
    evidence:dict
    steps:Annotated[list,operator.add]
    truncations:Annotated[list,operator.add]
    held:Annotated[list,accumulate]
    draft_batches:list
    proposed:list
    calculations:list
    facts:dict
    derived:dict
    final:list
    checks:list
    status:str
    reason:str
    searches:list
    tries:int
    budget:dict
    record:dict


class Trace(BaseCallbackHandler):
    def __init__(self):self.events=[]
    def on_tool_start(self,serialized,input_str,**kwargs):
        self.events.append(dict(tool=serialized['name'],input=kwargs.get('inputs') or input_str))
    def on_tool_end(self,output,**kwargs):
        self.events[-1]['result_ids']=[r['source_id'] for r in output['results'] if 'source_id' in r]
        self.events[-1]['output']={**output,'results':[
            dict(source_id=x['source_id'],document_id=x['document_id'],row_sha256=digest(x))
            if 'source_id' in x and 'document_id' in x and 'kind' in x else x for x in output['results']]}
    def on_tool_error(self,error,**kwargs):
        self.events[-1]['error']=type(error).__name__


def instruction_evidence(question,corpus,facts):
    """Require cited current acts for each requested kind of instruction."""
    if not getattr(corpus,'requires_thread_policy',False):return None
    categories={
        'decision':r'\b(?:approv\w*|reject\w*|authori[sz]\w*|permission\w*|consent\w*|signed off|sign.off|green light|permitted|allowed|aprob\w*|rechaz\w*|autoris\w*|approuv\w*|refus\w*|genehmig\w*|abgelehnt|freigabe)\b',
        'deadline':r'\b(?:deadlines?|due(?: date)?|by when)\b',
        'scope':r'\b(?:scop(?:e|ed)|basis|instructions?|supersed\w*|use instead|included|excluded|rely on|should we use|governs?|applies|applicable|prevails?|guidance|alcance|base|instrucciones|périmètre|consignes?|grundlage|umfang|anweisungen?)\b'}
    required={key for key,pattern in categories.items() if re.search(pattern,question,re.I)}
    for fact in facts.values():
        statement=fact.get('statement') or ''
        if fact.get('check') not in ('page_checked','page_matched') and not fact.get('stored'):
            required.update(k for k,rx in categories.items() if re.search(rx,statement,re.I))
    if not required:return None
    # Anchor the subject in the verbatim span. If the operator's question
    # cannot be connected to the cited act, hold it rather than infer a link.
    def terms(text):
        return set(re.findall(r'\w+',text.casefold()))
    target=question.casefold()
    for pattern in categories.values():target=re.sub(pattern,' ',target)
    stop=set('a an the when where who what which how is was were do did does has have had can could would will to please tell me whether about of for on at in by from and or it that this latest current status been be under email thread'.split())
    stop.update('está fue se el la los las es ha de del para en qué cuál le les est a été pour du des quel quelle der die das den ist wurde für auf welche apply should we follow our received'.split())
    subject=terms(target)-stop
    def superseded(message,act):
        # Compare structured subjects and action families, never the most
        # recent unrelated email or a mere question about the same subject.
        topic=(act.get('topic') or '').strip().casefold()
        if not topic or message.get('chrono') is None:return False
        family=next((group for group in (('approve','reject'),('consider','ignore','decide','request'))
                     if act['kind'] in group),None)
        if not family:return False
        entities={str(x).casefold() for x in act.get('entities') or []}
        for row in corpus.rows.values():
            if (row.get('kind')!='message' or row.get('document_id')!='thread' or
                    (row.get('chrono') or 0)<=message['chrono']):continue
            for other in row.get('acts',[]):
                if (other['kind'] not in family or other['state']=='overridden'
                        or (other.get('topic') or '').strip().casefold()!=topic):continue
                theirs={str(x).casefold() for x in other.get('entities') or []}
                if not entities or not theirs or entities & theirs:return True
        return False
    covered=set()
    for item in facts.values():
        source=item['source']
        if source.get('document_id')!='thread':continue
        message=corpus.rows[source['source_id']]
        if message['kind']!='message':continue
        start,end=source.get('statement_span') or source['span']
        for act in message.get('acts',[]):
            lo,hi=act['span']
            if act['state']!='current' or act['kind']=='ask' or lo>=end or hi<=start:continue
            if superseded(message,act):return 'A later message concerns this instruction. Cite the latest applicable message.'
            actual=message['text'][max(lo,start):min(hi,end)]
            if not subject<=terms(actual):
                if 'decision' in required and act['kind'] in ('approve','reject'):
                    return 'An email decision refers to a different subject. Review each cited decision.'
                continue
            if act['kind'] in ('approve','reject'):covered.add('decision')
            if re.search(categories['deadline'],actual,re.I):covered.add('deadline')
            if act['kind'] in ('consider','ignore','request','decide') or re.search(categories['scope'],actual,re.I):
                covered.add('scope')
    if required-covered:
        return 'A relevant current email citation is required for '+', '.join(sorted(required-covered))+'. Include the thread and review unresolved decisions.'
    return None


def selection_source(row, alias):
    item=dict(source_id=alias,kind=row['kind'],content=row['text'],page=row['page'],file=row['file'])
    for key in ('acts','attachments','carrier_message'):
        if row.get(key):item[key]=row[key]
    return item


def selection_receipt(data, aliases):
    """Keep the ordered source bindings and request hash, never copy the report into state."""
    order=[s['source_id'] for s in data['sources']]
    source_map={a:aliases[a] for a in order}
    header={k:v for k,v in data.items() if k!='sources'}
    return dict(data=header,order=order,source_map=source_map,sha256=digest(data),
                binding_sha256=digest([order,source_map]))


def restore_evidence_request(receipt, corpus):
    """Recreate one model input on demand, subject to current source permissions."""
    order=receipt['order']
    mapping=receipt['source_map']
    if (len(order)!=len(mapping) or set(order)!=set(mapping)
            or digest([order,mapping])!=receipt['binding_sha256']):
        raise ValueError('Evidence bindings have changed')
    sources=[]
    for alias in order:
        sid=mapping[alias]
        if sid not in corpus.rows or sid in getattr(corpus,'blocked',()):
            raise ValueError('Evidence no longer available')
        row=corpus.rows[sid]
        if hasattr(corpus,'authorize'):row=corpus.authorize(sid,row['document_id'])
        sources.append(selection_source(row,alias))
    data=dict(receipt['data'],sources=sources)
    if digest(data)!=receipt['sha256']:raise ValueError('Evidence request has changed')
    return data


def span_dependencies(corpus,pages,visited,limit,parents):
    """Read whole authorized paragraphs, keeping explicit targets ahead of implicit pages."""
    scheduled=dict.fromkeys(pages)
    queue=list(scheduled)
    withheld=set()
    for doc,page in queue:
        for sid in corpus.pages.get((doc,page),()):
            if sid in getattr(corpus,'blocked',()):continue
            row=corpus.rows[sid]
            if row['document_id']!=doc:continue
            for other in row.get('pages') or ():
                pair=(doc,other)
                key=f'{doc}:{other}'
                if key in visited or pair in scheduled or pair not in corpus.pages:continue
                if len(scheduled)+len(visited)>=limit:
                    withheld.add(pair)
                    continue
                scheduled[pair]=None
                queue.append(pair)
                if parents.get(f'{doc}:{page}'):parents[key]=parents[f'{doc}:{page}']
    cuts=[dict(tool='read_page',reason='page budget',omitted=len(withheld),
               pages=sorted(withheld),source='paragraph continuation')] if withheld else []
    return queue,cuts


_resume_locks = WeakValueDictionary()
_resume_guard = Lock()


@contextmanager
def resume_lock(saver, key):
    """Claim one checkpoint before reading it. Postgres also spans processes."""
    with _resume_guard:
        lock = _resume_locks.setdefault(key, Lock())
    if not lock.acquire(blocking=False):
        raise ValueError('clarification already in progress')
    try:
        from langgraph.checkpoint.postgres import PostgresSaver
        if isinstance(saver, PostgresSaver):
            # The application uses a dedicated session for this saver.
            # A pool is unsafe here because lock and unlock need one connection.
            from psycopg import Connection
            conn = saver.conn
            if not isinstance(conn, Connection) or not conn.autocommit:
                raise ValueError('resumption requires a dedicated autocommit checkpoint session')
            token = int.from_bytes(bytes.fromhex(key[:16]), 'big', signed=True)
            cur = conn.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (token,))
            row = cur.fetchone()
            if not (row['acquired'] if isinstance(row,dict) else row[0]):
                raise ValueError('clarification already in progress')
            try:
                yield
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (token,))
        else:
            yield
    finally:
        lock.release()


def run_graph(corpus,models,saver,question,thread_id,context=None,*,resume=None,replay=False):
    docs=list(corpus.docs)
    case=next(iter(corpus.docs.values()))['case_id']
    # Identical document IDs can outlive a new extraction or a changed page map.
    sources=digest([corpus.rows,getattr(corpus,'labels',{}),sorted(getattr(corpus,'blocked',())),
                    getattr(corpus,'navigation_layout',{})])
    identity=[GRAPH_VERSION,case,sorted(docs),thread_id,sources]
    if getattr(corpus,'policy_fingerprint',None):identity.append(corpus.policy_fingerprint)
    config={'configurable':{'thread_id':digest(identity)},'recursion_limit':200,'max_concurrency':4}
    resolver=refs.Resolver(corpus)
    limit=max(1,int(os.getenv('ANSWER_PAGE_BUDGET','120')))
    max_depth=max(0,int(os.getenv('REFERENCE_DEPTH','4')))
    def checked(sid,document_id=None):
        if hasattr(corpus,'authorize'):
            return corpus.authorize(sid,document_id or corpus.rows[sid]['document_id'])
        if sid in getattr(corpus,'blocked',set()):raise ValueError('Source excluded by file policy.')
        return corpus.rows[sid]

    def use(s,name,**args):
        trace=Trace()
        ts=build_tools(corpus,lambda r:page_check(corpus,models,r),
                       lambda e,inputs:calculate(s.get('facts',{}),e,inputs))
        result=ts[name].invoke(args,config={'callbacks':[trace]})
        return result,trace.events
    def plan(s):
        return dict(task=s['question'],tries=s.get('tries',0),status='WORKING',reason='',
                    held=None,read_errors=None,batches=None,retryable=False,previous_problems=s.get('held',[]),
                    pending=[],ref_stack=[],branches=s.get('branches',[]),visited=s.get('visited',{}),
                    facts={},derived={},checks=[],depth=0,parents={},follow_incomplete=s.get('follow_incomplete',False))
    def retrieve(s):
        ids=[]
        totals=[]
        events=[]
        cuts=[]
        for d in docs:
            out,t=use(s,'search',query=s['task'],document_id=d,limit=6+4*s['tries'])
            for event in t:event['attempt']=s['tries']
            events.extend(t)
            totals.append(dict(document=d,query=s['task'],attempt=s['tries'],cursor=0,
                               result_hash=digest([x['source_id'] for x in out['results']]),**{k:out[k] for k in ('total','returned','next_cursor')}))
            if 'pointer_slots' in out:totals[-1]['pointer_slots']=out['pointer_slots']
            if out.get('exact_recovered'):totals[-1]['exact_recovered']=out['exact_recovered']
            if out.get('excluded'):
                totals[-1].update({k:out[k] for k in ('excluded','semantic_limit','max_distance') if k in out})
                cuts.append(dict(tool='search',reason='semantic shortlist',omitted=out['excluded'],**totals[-1]))
            if out['next_cursor'] is not None:cuts.append(dict(tool='search',**totals[-1],omitted=out['total']-out['returned']))
            for row in out['results']:
                original=checked(row['source_id'],d)
                ids.append(row['source_id'])
                for unit in original.get('units',[]):
                    if unit in corpus.rows and unit not in getattr(corpus,'blocked',()):
                        checked(unit,d)
                        ids.append(unit)
        pages=list(dict.fromkeys((corpus.rows[k]['document_id'],p) for k in ids
                   for p in corpus.rows[k].get('pages') or [corpus.rows[k]['page']] if p is not None))
        available=limit-len(s['visited'])
        pages=[(d,p) for d,p in pages if f'{d}:{p}' not in s['visited']]
        if len(pages)>available:
            cuts.append(dict(tool='read_page',reason='page budget',omitted=len(pages)-available,pages=pages[available:]))
            pages=pages[:available]
        pages,span_cuts=span_dependencies(corpus,pages,s['visited'],limit,{})
        cuts.extend(span_cuts)
        evidence=dict(s.get('evidence',{}))
        for k in ids:
            row=corpus.rows[k]
            d,p=row['document_id'],row['page']
            if p is None or (d,p) in pages or f'{d}:{p}' in s['visited']:
                evidence[k]=dict(source_id=k,read_by='search')
        return dict(searches=totals,steps=events,truncations=cuts,evidence=evidence,pending=pages)
    def route(s):
        if s.get('status')=='HELD':return 'compose'
        pages=s['pending']
        return [Send('read_batches',{'pages':pages[i:i+5],'question':s['question']})
                for i in range(0,len(pages),5)] or [Send('read_batches',{'pages':[],'question':s['question']})]
    def read_batches(s):
        batches=[]
        errors=[]
        events=[]
        for d,p in s['pages']:
            cursor=0
            ids=[]
            try:
                while cursor is not None:
                    out,trace=use(s,'read_page',document_id=d,page=p,cursor=cursor)
                    ids.extend(x['source_id'] for x in out['results'])
                    events.extend(trace)
                    cursor=out['next_cursor']
            except Exception as exc:
                reason=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
                errors.append(dict(node='read_batches',pages=[(d,p)],reason=reason))
                continue
            batches.append(dict(document=d,page=p,ids=ids))
        return dict(batches=batches,steps=events,read_errors=errors)
    def collect(s):
        seen=dict(s['visited'])
        evidence=dict(s['evidence'])
        known={b['ref_id'] for b in s['branches']}
        stack=[]
        held=[]
        groups=[]
        completed={(b['document'],b['page']) for b in s['batches']}
        def readable(k):
            row=corpus.rows[k]
            doc=row['document_id']
            return all(p is None or (doc,p) in completed or f'{doc}:{p}' in seen
                       for p in row.get('pages') or [row['page']])
        omitted={k for k in evidence if not readable(k)}
        for k in omitted:evidence.pop(k)
        for batch in s['batches']:
            d,p=batch['document'],batch['page']
            key=f'{d}:{p}'
            if key in seen:continue
            parent=s['parents'].get(key)
            seen[key]=dict(document=d,page=p,read_by='read_page',ids=batch['ids'],parent=parent)
            available=[k for k in batch['ids'] if readable(k)]
            omitted.update(set(batch['ids'])-set(available))
            seen[key]['ids']=available
            groups.append((parent,available))
            for k in available:
                evidence.setdefault(k,dict(source_id=k,read_by='read_page'))
                for ref in refs.indexed_refs(checked(k,d),s['depth']+1,parent,
                                             layout=getattr(corpus,'navigation_layout',{}).get(k)):
                    if ref['ref_id'] not in known:
                        known.add(ref['ref_id'])
                        stack.append(ref)
        if omitted:
            held.append(dict(node='collect',reason='source spans unread pages',sources=sorted(omitted)))
        for i in range(0,len(groups),5):
            group=groups[i:i+5]
            origins={k:parent for parent,ids in group for k in ids}
            try:
                found,problems=refs.additional([corpus.rows[k] for k in origins],models,s['depth']+1,None)
                held.extend(problems)
                for r in found:
                    r['parent']=origins[r['from_source_id']]
                    if r['ref_id'] not in known:
                        known.add(r['ref_id'])
                        stack.append(r)
            except Exception as exc:
                held.append(dict(node='detect_references',reason=str(exc) if isinstance(exc,BudgetStop) else type(exc).__name__,
                                 sources=list(origins)))
        for error in s.get('read_errors',[]):
            held.append(error)
        return dict(evidence=evidence,visited=seen,pending=[],ref_stack=stack,held=held,read_errors=None,batches=None,
                    follow_incomplete=bool(held) or s['follow_incomplete'],
                    branches=refs.close(s['branches'],seen))
    def follow_refs(s):
        new,pending,parents=refs.schedule(resolver,s['ref_stack'],s['visited'],limit,max_depth)
        cuts=[]
        for ref in new:
            if ref.get('reason') not in ('depth limit','page budget'):continue
            targets=ref.get('targets')
            if targets is None:targets,_=resolver.pages(ref)
            omitted=ref.get('budget_omitted') or [p for p in targets if p not in ref['pages']]
            cuts.append(dict(tool='follow_refs',reason=ref['reason'],ref_id=ref['ref_id'],
                             document=ref['document'],omitted=len(omitted),pages=omitted))
        pending,span_cuts=span_dependencies(corpus,pending,s['visited'],limit,parents)
        cuts.extend(span_cuts)
        branches=s['branches']+new
        if not pending:branches=refs.close(branches,s['visited'])
        return dict(branches=branches,pending=pending,ref_stack=[],parents=parents,depth=s['depth']+1,truncations=cuts)
    def draft_facts(s,requests):
        # Only compact source excerpts enter the prompt. The checkpoint holds source IDs.
        aliases={}
        omitted=[]
        batches=[]
        receipts=[]
        size=0
        for k in s['evidence']:
            row=checked(k)
            alias='S'+str(len(aliases)+1)
            item=selection_source(row,alias)
            length=len(json.dumps(item,ensure_ascii=False))+2
            if length>65000:
                omitted.append(k)
                continue
            if not batches or size+length>65000:
                batches.append([])
                size=0
            aliases[alias]=k
            batches[-1].append(item)
            size+=length

        def select(records,partial=False):
            data=dict(question=s['question'],prior_turns=s.get('context',[]),sources=records,
                      previous_problems=[x['reason'] for x in s.get('previous_problems',[])+s.get('held',[])],
                      omitted_sources=len(omitted),searches=s['searches'],evidence_batch=partial)
            # The authorized data sent for selection must be replayable even
            # for a rejected proposal. Never capture headers, clients or credentials.
            requests.append(selection_receipt(data,aliases))
            return models.request('ANSWER_MODEL',
                ('For an evidence batch select all potentially useful facts, including conflicting evidence and calculation inputs. ' if partial else '')+
                'Select minimal evidence answering the current question. Use only supplied IDs. For numerical document facts '
                'select individual cell IDs, never prose. For scope, approvals, deadlines or instructions include a current email citation. For email quote an exact unique body span with interpretation empty. For wording-only '
                'claims include a verbatim quote and a single supported interpretation with no numbers. Empty strings for '
                'unused fields. List facts in answer order. Calculate only via a formula in a,b with inputs referring to '
                'fact IDs F1,F2 etc by position. Return no facts if unsupported. Ask for clarification only if essential.',
                data,schema(facts=[dict(source_id='string',quote='string',interpretation='string')],
                            calculations=[dict(expression='string',a='string',b='string')],clarify='string'),limit=2400)

        if len(batches)<=1:
            proposal=select(batches[0] if batches else [])
        else:
            # Independent first passes must cover every source. Never merge
            # batch-local formula indices or use generated text as evidence.
            candidates=[]
            outputs=[]
            for group in batches:
                local={r['source_id'] for r in group}
                receipt=dict(sources=[aliases[a['source_id']] for a in group])
                receipts.append(receipt)
                try:
                    result=select(group,True)
                    chosen={x['source_id'] for x in result['facts']}
                    if not chosen<=local:raise ValueError('foreign evidence in batch')
                    if result['clarify']:raise ValueError('unresolved evidence batch')
                except (BudgetStop,BudgetCorruption):raise
                except (KeyError,ValueError,TypeError,IndexError) as exc:
                    receipt['error']=type(exc).__name__
                    omitted.extend(receipt['sources'])
                    continue
                receipt['selected']=[aliases[a] for a in sorted(chosen)]
                if chosen:
                    candidates.extend(r for r in group if r['source_id'] in chosen)
                    outputs.append(result)
            if len(outputs)==1:
                proposal=outputs[0]
            elif len(json.dumps(candidates,ensure_ascii=False))<=65000:
                proposal=select(candidates) if candidates else dict(facts=[],calculations=[],clarify='')
            else:
                omitted.extend(aliases[r['source_id']] for r in candidates)
                proposal=dict(facts=[],calculations=[],clarify='')
        cuts=[dict(tool='draft_facts',reason='context window',omitted=len(omitted),source_ids=omitted)] if omitted else []
        allowed={r['source_id'] for r in (candidates if len(batches)>1 else batches[0] if batches else [])}
        proposed=[]
        for x in proposal['facts']:
            if x['source_id'] not in allowed:
                value=x['source_id']
                label=value if isinstance(value,str) and re.fullmatch(r'S[0-9]{1,12}',value) else 'invalid alias'
                raise ValueError('unseen source ID: '+label)
            k=aliases.get(x['source_id'])
            if k is None:raise ValueError('unseen source ID')
            proposed.append(dict(x,source_id=k,kind=corpus.rows[k]['kind']))
        omitted_set=set(omitted)
        branches=[]
        for b in s['branches']:
            excluded=omitted_set.intersection(b['evidence_ids'])
            if excluded:
                b=dict(b,status='unresolved',reason=(b.get('reason') or 'draft context window'),
                       omitted_evidence=len(excluded))
            branches.append(b)
        return dict(draft_batches=receipts,branches=branches,proposed=proposed,calculations=proposal['calculations'],truncations=cuts,
                    status='CLARIFY' if proposal['clarify'] else 'WORKING',reason=proposal['clarify'])
    def page_checks(s):
        facts,checks,held,events={},[],[],[]
        for i,proposal in enumerate(s['proposed'],1):
            k=proposal['source_id']
            row=checked(k)
            reading=None
            try:
                if row['kind']=='cell':
                    result,t=use(s,'page_check',source_id=k)
                    events.extend(t)
                    reading=check_use(row,result['results'][0],s['question'])
                    checks.append(dict(source_id=k,**reading))
                item=fact(row,proposal,models,reading)
                src=item['source']
                if src.get('page') and not src.get('printed_page'):
                    src['printed_page']=getattr(corpus,'labels',{}).get(row['document_id'],{}).get(src['page'])
                facts[f'F{i}']=item
            except BudgetCorruption:
                raise
            except (ValueError,KeyError) as e:
                held.append(dict(source_id=k,reason=str(e)))
        return dict(facts=facts,held=held,steps=events,checks=checks)
    def verify(s):
        facts=dict(s['facts'])
        held=[]
        derived={}
        events=[]
        for fid,f in list(facts.items()):
            if not verify_fact(f):
                held.append(dict(fact_id=fid,reason='deterministic verification failed'))
                del facts[fid]
        policy_error=instruction_evidence(s['question'],corpus,facts)
        if policy_error and facts:
            return dict(facts={},derived={},held=held+[dict(reason=policy_error)],steps=events,status='HELD',reason=policy_error)
        for i,c in enumerate(s['calculations'],1):
            try:
                args={k:c[k] for k in ('a','b') if c[k]}
                out,t=use({**s,'facts':facts},'calculate',expression=c['expression'],inputs=args)
                events.extend(t)
                calc=out['results'][0]
                val=calc['result_2dp'] if calc['unit']=='percent' else calc['result']
                derived[f'D{i}']=dict(kind='calculated',statement=f"{c['expression']} = {val} {calc['unit']}",
                    value=val,unit=calc['unit'],formula=c['expression'],inputs=args)
            except (ValueError,KeyError,ArithmeticError,SyntaxError) as exc:
                held.append(dict(reason='calculation: '+str(exc)))
        retry=held or len(facts)!=len(s['proposed'])
        status='PARTIAL' if retry and facts else 'VERIFIED' if facts else 'HELD' if retry else 'ABSTAINED'
        return dict(facts=facts,derived=derived,held=held,steps=events,status=status,
                    reason='some evidence failed checks' if retry else '')
    def retry(s):
        return dict(tries=s['tries']+1)
    def compose(s):
        items={**s.get('facts',{}),**s.get('derived',{})}
        final=[dict(ids=[k],text=f['statement'],kind=f['kind']) for k,f in items.items()] if s['status'] in ('VERIFIED','PARTIAL') else []
        return dict(final=final)
    def final_check(s):
        final,held=release(s['final'],{**s.get('facts',{}),**s.get('derived',{})})
        status=s['status']
        if held:status='PARTIAL' if final else 'HELD'
        if status=='VERIFIED' and (s.get('follow_incomplete') or any(b['status']!='resolved' for b in s['branches'])
                                   or any(c.get('reason') in ('page budget','context window') for c in s['truncations'])):
            return dict(final=final,held=held,status='PARTIAL',reason='reference, page or draft context coverage incomplete')
        if status=='VERIFIED' and any(f['kind']=='interpreted' for f in s['facts'].values()):
            return dict(final=final,held=held,status='PARTIAL',reason='Includes model-supported interpretation, not independently verified')
        if status=='ABSTAINED' and any(x.get('excluded') for x in s.get('searches',[])):
            return dict(final=[],held=held,status='HELD',reason='semantic filtering omitted candidates')
        if status=='ABSTAINED' and (not s.get('searches') or any(x['total'] for x in s['searches'])):
            return dict(final=[],held=held,status='HELD',reason='search returned candidates but no supported fact was selected')
        return dict(final=final,held=held,status=status)
    def pause(s):
        reply=interrupt(dict(status=s['status'],reason=s['reason']))
        if not isinstance(reply,str) or not reply.strip():raise ValueError('clarification required')
        return dict(question=s['question']+'\n'+reply,tries=0)
    explanations={
        'plan':'Limit this question to the approved documents and current conversation.',
        'retrieve':'Search each permitted source and schedule the matching pages.',
        'read_batches':'Read all result windows of the scheduled pages.',
        'collect':'Keep complete sources and identify new references.',
        'follow_refs':'Resolve printed targets and queue unread pages within the limit.',
        'draft_facts':'Select source IDs for the question and proposed calculations.',
        'page_check':'Compare candidate amounts and headings with the page image.',
        'verify':'Check exact quotations, permitted use, units and calculation inputs.',
        'retry':'Repeat retrieval with the recorded verification problems.',
        'compose':'Build the answer from checked items only.',
        'final_check':'Check each released line and report unresolved coverage.'}
    def logged(name,fn):
        def node(s):
            start=time.monotonic()
            before=len(models.calls)
            requests=[]
            try:out=fn(s,requests) if name=='draft_facts' else fn(s)
            except Exception as exc:
                reason=str(exc) if isinstance(exc,(ValueError,BudgetStop)) else type(exc).__name__
                out=dict(status='HELD',reason=reason,held=[dict(node=name,reason=reason)],
                         retryable=not isinstance(exc,(BudgetStop,BudgetCorruption)))
                if name=='read_batches':out=dict(read_errors=[dict(node=name,pages=s['pages'],reason=reason)])
            calls=models.calls[before:] if name!='read_batches' else []
            for call in calls:
                if call.get('operation')=='context_guard' or call.get('stop_reason')=='max_tokens':
                    out.setdefault('truncations',[]).append(dict(tool=name,reason=call.get('stop_reason') or 'context guard',
                        omitted=1,input_tokens=call.get('input_tokens'),limit=call.get('limit',call.get('max_output'))))
            logged_fields=('status','reason','pending','proposed','facts','final','checks','held',
                           'read_errors','ref_stack','derived','searches','draft_batches','truncations','batches')
            outputs={k:out[k] for k in logged_fields if k in out}
            if 'branches' in out:
                # The complete tree is stored once. The trace retains each transition.
                previous={b['ref_id']:b for b in s.get('branches',[])}
                outputs['branches']=[dict(ref_id=b['ref_id'],from_source_id=b['from_source_id'],
                        status=b['status'],reason=b.get('reason'),pages=b['pages'],
                        evidence_count=len(b['evidence_ids']))
                    for b in out['branches'] if previous.get(b['ref_id'])!=b]
            out.setdefault('steps',[]).append(dict(node=name,seconds=time.monotonic()-start,calls=calls,
                decision=out.get('reason') or explanations[name],
                inputs=dict(question=s.get('question'),pages=s.get('pages',s.get('pending',[])),attempt=s.get('tries',0),
                            **({'evidence_requests':requests} if requests else {})),
                outputs=outputs))
            return out
        return node
    graph=StateGraph(State)
    for name,fn in [('plan',plan),('retrieve',retrieve),('read_batches',read_batches),('collect',collect),('follow_refs',follow_refs),
                    ('draft_facts',draft_facts),('page_check',page_checks),('verify',verify),
                    ('retry',retry),('compose',compose),('final_check',final_check)]:
        graph.add_node(name,logged(name,fn))
    graph.add_node('pause',pause)
    graph.add_edge(START,'plan')
    graph.add_edge('plan','retrieve')
    graph.add_conditional_edges('retrieve',route)
    graph.add_edge('read_batches','collect')
    def onward(target):
        def next_node(s):
            if s['status']=='CLARIFY':return 'compose'
            if s['status']=='HELD':
                return 'retry' if s.get('retryable') and s['tries']<2 else 'compose'
            return target
        return next_node
    graph.add_conditional_edges('collect',lambda s:'compose' if s['status']=='HELD' else 'follow_refs' if s['ref_stack'] else 'draft_facts')
    graph.add_conditional_edges('follow_refs',lambda s:route(s) if s['pending'] or s['status']=='HELD' else 'draft_facts')
    graph.add_conditional_edges('draft_facts',onward('page_check'))
    graph.add_conditional_edges('page_check',onward('verify'))
    graph.add_conditional_edges('verify',lambda s:'retry' if s['status'] in ('HELD','PARTIAL') and s['tries']<2 else 'compose')
    graph.add_edge('retry','plan')
    graph.add_edge('compose','final_check')
    graph.add_conditional_edges('final_check',lambda s:'pause' if s['status']=='CLARIFY' else END)
    graph.add_edge('pause','plan')
    app=graph.compile(checkpointer=saver)
    if resume is not None:
        if replay or not isinstance(resume,str) or not resume.strip():
            raise ValueError('invalid clarification')
        with resume_lock(saver,config['configurable']['thread_id']):
            old=app.get_state(config)
            if (not old.interrupts or old.values.get('status')!='CLARIFY'
                    or old.values.get('original_question',old.values.get('question'))!=question):
                raise ValueError('no interrupted question')
            return record(app.invoke(Command(resume=resume),config),thread_id)
    old=app.get_state(config)
    if old.values and old.values.get('original_question',old.values['question'])!=question:
        raise ValueError('question identity reused')
    if replay:
        if not old.values:raise ValueError('no checkpoint for selection')
        result=old.values
    elif old.values:
        result=old.values if not old.next or old.interrupts else app.invoke(None,config)
    else:
        result=app.invoke(dict(question=question,original_question=question,case_id=case,documents=docs,context=context or [],
                               steps=[],held=[],batches=[],truncations=[],budget={}),config)
    return record(result,thread_id)


def record(s,thread_id):
    steps=json.loads(json.dumps([dict(x,number=i) for i,x in enumerate(s['steps'],1)],default=str))
    fact_sources={}
    window=[]
    page_ids=[]
    for step in steps:
        out=step.get('outputs') or {}
        args=step.get('input')
        if not isinstance(args,dict):args={}
        if step.get('node')=='plan':
            fact_sources={}
            page_ids=[]
        if 'facts' in out:
            fact_sources={k:f['source']['source_id'] for k,f in out['facts'].items()}
        ids=list(step.get('result_ids',[]))
        if args.get('source_id'):ids.append(args['source_id'])
        if step.get('tool')=='calculate':
            ids.extend(fact_sources[k] for k in args.get('inputs',{}).values() if k in fact_sources)
        if step.get('tool'):window.extend(ids)
        else:
            ids.extend(window)
            window=[]
        if step.get('node')=='read_batches':page_ids.extend(ids)
        if step.get('node')=='collect':
            ids.extend(page_ids)
            page_ids=[]
        ids.extend(x['source_id'] for x in out.get('proposed',[]) if x.get('source_id'))
        ids.extend(x['source_id'] for x in out.get('checks',[]) if x.get('source_id'))
        ids.extend(f['source']['source_id'] for f in out.get('facts',{}).values())
        ids.extend(x['from_source_id'] for x in out.get('branches',[]) if x.get('from_source_id'))
        for batch in out.get('batches') or []:ids.extend(batch['ids'])
        for line in out.get('final',[]):
            for key in line['ids']:
                f=s.get('facts',{}).get(key)
                if f:ids.append(f['source']['source_id'])
        step['source_ids']=list(dict.fromkeys(ids))
        if step.get('tool'):step.setdefault('decision','Return the recorded evidence window for '+step['tool']+'.')
    calls=[c for x in steps for c in x.get('calls',[])]
    final=s.get('final',[])
    support={}
    for key,item in s.get('facts',{}).items():
        sid=item['source']['source_id']
        support[key]=[step['number'] for step in steps if sid in step.get('source_ids',[])]
    for key,item in s.get('derived',{}).items():
        support[key]=[step['number'] for step in steps if
                      (step.get('tool')=='calculate' and step['input'].get('inputs')==item['inputs']
                       and step['input'].get('expression')==item['formula'])
                      or key in (step.get('outputs') or {}).get('derived',{})]
    for step in steps:
        step['claims']=[key for key,indices in support.items() if step['number'] in indices]
    limitations=[]
    if s['status']!='VERIFIED':limitations.append(s.get('reason') or 'Some requested evidence was not verified.')
    if s.get('truncations'):limitations.append('Some sources or intermediate outputs were limited. See truncations.')
    if any(f['kind']=='interpreted' for f in s.get('facts',{}).values()):
        limitations.append('Wording was assessed by a model. Meaning was not independently confirmed.')
    for key,item in s.get('facts',{}).items():
        if 'single_reader' in str(item['source'].get('verification') or ''):
            limitations.append(key+' has only one extraction reading. Inspect the original source.')
    answer=' '.join(l['text'] for l in final)
    if s['status']=='ABSTAINED':answer='No matching evidence. See the recorded search totals.'
    viewed={x['document'] for x in s.get('visited',{}).values()}
    viewed.update(f['source']['document_id'] for f in s.get('facts',{}).values())
    viewed.update(step['input']['document_id'] for step in steps if step.get('tool')=='search'
                  and isinstance(step.get('input'),dict) and step['input'].get('document_id'))
    return dict(documents_consulted=sorted(viewed),question=s.get('original_question',s['question']),effective_question=s['question'],status=s['status'],reason=s.get('reason'),checkpoint_id=thread_id,
        facts=s.get('facts',{}),pages_used=[{k:v for k,v in p.items() if k!='ids'} for p in s.get('visited',{}).values()],derived=s.get('derived',{}),
        claim_steps=support,unchecked=limitations,final=final,answer=dict(answer=answer,clarify=s.get('reason') if s['status']=='CLARIFY' else None,
            claims=[dict(statement=f['statement'],kind=f['kind'],value=f['value'],sources=[f['source']['source_id']])
                    for f in s.get('facts',{}).values()] if final else []),
        steps_log=steps,steps=len(steps),searches=s.get('searches',[]),held_back=s['held'],
        truncations=s['truncations'],page_checks=s.get('checks',[]),branches=refs.close(s.get('branches',[]),s.get('visited',{})),
        cost_usd=sum(c['usd'] for c in calls),usage={'in':sum(c.get('input_tokens',0) for c in calls),
        'out':sum(c.get('output_tokens',0) for c in calls)},verification_scope='Exact email spans, visual readings, arithmetic and checked interpretations.')

