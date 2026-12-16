"""Extract only cited acts. Decide precedence in code, without a free-form summary."""
from collections import defaultdict
from datetime import datetime
from email.utils import getaddresses
import re
from answer_graph.models import digest,schema
from budget import BudgetStop
from .policy import FILE_POLICY_VERSION, instructions
from .confirmation import pending
from . import permission_review

KINDS={'ask','answer','decide','approve','reject','request','consider','ignore','inform'}
DECISIONS={'decide','approve','reject'}
FILES={'consider','ignore'}


def span(body,quote):
    if not quote.strip() or quote not in body or body.find(quote) != body.rfind(quote):
        raise ValueError('missing or ambiguous quotation')
    i=body.index(quote)
    return [i,i+len(quote)]


def normalized(text):
    return ' '.join(re.findall(r'\w+',text.casefold()))


def later(a,b):
    # File order alone never proves chronology. Only actual quote ancestry
    # can substitute for an unavailable UTC comparison.
    if a['message'] in b.get('quoted_by_chain', ()):
        return False
    if a['basis']!='utc' or b['basis']!='utc' or not a['sent'] or not b['sent']:
        return b['message'] in a.get('quoted_by_chain', ())
    try:
        x,y=map(datetime.fromisoformat,[a['sent'],b['sent']])
        return bool(x.tzinfo and y.tzinfo and x<y)
    except (ValueError,TypeError):return False


def compatible(a,b):
    shared=set(a['entities']).intersection(b['entities'])
    if not shared or not a['topic'] or not b['topic']:return False
    if a['topic']!=b['topic']:
        # Minor topic wording can change. Require a common multi-word entity in both topic labels.
        if not any(len(entity.split())>=2 and entity in a['topic'] and entity in b['topic'] for entity in shared):
            return False
    return not a['amounts'] or not b['amounts'] or bool(set(a['amounts']).intersection(b['amounts']))


def participants(messages):
    people={}
    for m in messages:
        for field in ('from','to','cc','bcc','reply_to'):
            for name,addr in getaddresses([m.get(field) or '']):
                if not addr:continue
                key=addr.casefold()
                p=people.setdefault(key,dict(name=name,address=addr,roles=[],headers=[]))
                p['headers'].append(dict(message=m['msg_key'],field=field))
    return people


def record(m,proposal):
    kind=proposal['kind']
    if kind not in KINDS:raise ValueError('unknown act type')
    quote=proposal['quote']
    offsets=span(m['body'],quote)
    def printed(field):
        return sorted({normalized(x) for x in proposal[field] if normalized(x) and x.casefold() in quote.casefold()})
    owner=proposal['owner']
    if owner and owner.casefold() not in quote.casefold():owner=''
    for field in ('file','polarity','applies_to','scope_restriction'):
        if not isinstance(proposal.get(field,''),str):
            raise ValueError('invalid attachment interpretation')
    if (not isinstance(proposal.get('restriction_present',False),bool) or
            proposal.get('polarity','') not in ('','none','include','exclude') or
            proposal.get('applies_to','') not in ('','self','others','all')):
        raise ValueError('invalid attachment scope or polarity')
    item=dict(message=m['msg_key'],message_id=m['message_id'],kind=kind,span=offsets,quote=quote,
              sender=m.get('from'),topic=normalized(proposal['topic']),entities=printed('entities'),
              amounts=printed('amounts'),owner=owner or None,sent=m.get('sent'),basis=m.get('order_basis'),
              file=proposal['file'],implied=proposal.get('implied',''),state='current',
              scope_restriction=proposal.get('scope_restriction',''),
              polarity=proposal.get('polarity',''),applies_to=proposal.get('applies_to',''),
              restriction_present=proposal.get('restriction_present',False))
    if m.get('uncertain_encoding'):
        item.update(state='uncertain',act_error='message character set requires review')
    if kind in ('approve','reject'):
        verb = r'\b(?:approve[ds]?|authori[sz]e[ds]?|accept(?:ed|s)?|agree[ds]?|sign(?:ed)? off)\b' if kind == 'approve' else r'\b(?:reject(?:ed|s)?|decline[ds]?|refuse[ds]?|deny|denied|withdrawn|veto(?:ed)?)\b'
        # A proposal can quote just the verb inside a question or negated statement.
        left = re.split(r'(?<=[.!?;])\s+|\n[ \t]*\n+',m['body'][:offsets[0]])[-1]
        right = re.split(r'(?<=[.!?;])\s+|\n[ \t]*\n+',m['body'][offsets[0]:],maxsplit=1)[0]
        sentence = left + right
        # Remove only complete, detached courtesy clauses. Retain any genuine preconditions.
        context = re.sub(r'(?:,|[-–—])\s*(?:no (?:further )?(?:changes|revisions|amendments) (?:needed|required)|'
                         r'(?:happy|available) to discuss if (?:needed|required))\s*[.!]?\s*$','',sentence,flags=re.I)
        if (not re.search(verb,quote,re.I) or '?' in sentence or '?' in quote
                or re.search(r"\b(?:not|never|no|don't|didn't|cannot|can't|wouldn't|unless|if|pending)\b",
                             context,re.I)):
            item.update(state='uncertain',act_error='quoted text does not confirm decision')
    item['id']=m['msg_key']+'-'+digest([m['message_id'],offsets,kind,item['file']])[:16]
    return item


def cited_summary(lines,acts):
    index={x['id']:x for x in acts}
    accepted,held=[],[]
    for line in lines:
        ids=line.get('acts') or []
        if not ids or any(i not in index for i in ids) or line.get('text')!=' '.join(index[i]['quote'] for i in ids):
            held.append(dict(reason='summary lacks exact act support',line=line))
        else:accepted.append(line)
    return accepted,held


def resolve(acts,files,*,cleared=()):
    overrides=[]
    pending=[]
    choices=[]
    for idx,f in enumerate(files):
        choices.append(dict(**f,decision='consider' if idx in cleared else 'uncertain',
                            reason=('Source and interpretation checks passed' if idx in cleared
                                    else 'Attachment permissions need review'),message=None,act=None))
    outstanding = defaultdict(list)
    for i,a in enumerate(acts):
        if a.get('descriptive_only'):continue
        if a['kind'] in FILES or a.get('purpose') or a.get('policy_error'):
            indices = a.get('uncertain_files') or ([a['file_index']] if 'file_index' in a else range(len(files)))
            for idx in indices:
                f = choices[idx]
                history = outstanding[idx]
                certain = True
                for prior in history:
                    confirmed = later(prior,a) and not a.get('policy_error')
                    overrides.append(dict(previous=prior['id'],by=a['id'],certain=confirmed))
                    certain = certain and confirmed
                error = a.get('policy_error') or (None if certain else 'uncertain order of file instructions')
                f.update(message=a['message'],act=a['id'],span=a['span'],authority=a.get('authority'),
                         antecedent_span=a.get('antecedent_span'))
                if error:
                    a['state']='uncertain'
                    for prior in history:
                        prior['state']='uncertain'
                    # An unverified replacement must preserve the earlier ceiling.
                    if f['decision']=='ignore':f['locked']=True
                    f.update(decision='uncertain',reason=error)
                    pending.append(dict(act=a['id'],reason=error))
                    history.append(a)
                    continue
                for prior in history:
                    prior.update(state='overridden',by=a['id'])
                if idx not in cleared and (f['decision']=='ignore' or f.get('locked')):
                    f['locked']=True
                if idx not in cleared and f.get('purpose') and f['purpose']!=a.get('purpose'):
                    f['locked']=True
                if idx in cleared:f.pop('locked',None)
                outstanding[idx]=[a]
                f.update(decision='limited' if a.get('purpose') else 'consider' if a.get('exclusive_selection') else a['kind'],purpose=a.get('purpose'),
                         reason=a['quote'])
            continue
        if a['kind'] not in DECISIONS|{'answer'} or a.get('act_error'):continue
        candidates = [prior for prior in acts[:i]
                      if prior['state'] in ('current','uncertain') and prior['message']!=a['message']
                      and prior['kind'] in ({'ask'} if a['kind']=='answer' else DECISIONS)
                      and not prior.get('permission_question')
                      and not prior.get('purpose') and not prior.get('policy_error') and compatible(prior,a)]
        for prior in candidates:
            certain=later(prior,a)
            overrides.append(dict(previous=prior['id'],by=a['id'],certain=certain))
            if certain:
                prior.update(state='answered' if prior['kind']=='ask' else 'overridden',by=a['id'])
            else:
                if prior['kind'] != 'ask':
                    prior['state'] = 'uncertain'
                a['state'] = 'uncertain'
                pending.append(dict(previous=prior['id'],act=a['id'],reason='uncertain chronology, override not applied'))
    return choices,overrides,pending


def _apply_permissions(acts,files,file_holds,incomplete):
    """Apply the same precedence and source checks to either set of holds."""
    cleared=set() if incomplete else set(range(len(files)))
    for _,indices,_ in file_holds:
        cleared.difference_update(indices)
    choices,overrides,issues=resolve(acts,files,cleared=cleared)
    if incomplete:
        for f in choices:
            if f['decision']=='ignore':f['locked']=True
            f.update(decision='uncertain',reason='incomplete message-act extraction')
    for message, indices, reason in file_holds:
        for index in indices:
            target=choices[index]
            if target['decision']=='ignore' or reason in ('explicit source exclusion','unresolved HTML visibility','removed HTML text beside a file instruction'):
                target['locked']=True
            target.update(decision='uncertain',reason=reason,message=message)

    return choices,overrides,issues


def understand(messages,files,models,ask=None,*,check_permissions=False,measure_permissions=False,allow_implied=True):
    """The intake service requires the second reading. Direct policy probes can run without it."""
    ordered=sorted(messages,key=lambda m:m['chronological_order'])
    by_key={m['msg_key']:m for m in ordered}
    if len(by_key)!=len(messages):raise ValueError('duplicate message identity')
    people=participants(ordered)
    acts,held,counts=[],[],{}
    start=len(models.calls)
    second_read=bool(files and check_permissions)
    votes=None
    roles=(permission_review.thread_schema() if second_read else
           schema(roles=[dict(address='string',message='string',role='string',quote='string')]))
    try:
        response=models.request('CHECK_MODEL',
            'Return only roles or departments printed in a sender signature. Copy a unique verbatim body quote '
            'including the exact role, the sender email address and its message key. Do not infer roles.'+
            (permission_review.PROMPT if second_read else ''),
            [dict(message=m['msg_key'],sender=m.get('from'),body=m['body']) for m in ordered],roles,limit=3000)
        if second_read and isinstance(response.get('roles'),list):votes=response.get('permissions')
        for r in response['roles']:
            try:
                person=people[r['address'].casefold()]
                m=by_key[r['message']]
                if not any(h['field']=='from' and h['message']==r['message'] for h in person['headers']):
                    raise ValueError('role sender mismatch')
                if not r['role'] or r['role'] not in r['quote']:raise ValueError('role not printed')
                person['roles'].append(dict(**r,span=span(m['body'],r['quote'])))
            except (ValueError,KeyError) as e:held.append(dict(reason='unsupported role citation',message=r.get('message')))
    except Exception as e:
        votes=None
        held.append(dict(stage='participants',reason=str(e) if isinstance(e,(ValueError,BudgetStop)) else type(e).__name__))
    thread_end=len(models.calls)
    spec=schema(acts=[dict(kind='string',quote='string',topic='string',entities=['string'],amounts=['string'],
                           owner='string',file='string',implied='string',scope_restriction='string',
                           polarity='string',restriction_present='boolean',applies_to='string')])
    for m in ordered:
        key=m['msg_key']
        counts[key]=0
        try:
            response=models.request('CHECK_MODEL',
                'Identify each distinct ask, answer, decide, approve, reject, request, consider, ignore or inform act. '
                'Use one exact continuous body quote per act. Kind must be one of those verbs. Include a short stable '
                'topic naming the item, verbatim entities and amounts, exact owner if assigned and exact filename '
                'or uniquely identifying printed filename fragment for explicit file instructions. Never infer an instruction. '
                'For every file mention include the filename, polarity (include, exclude, none), '
                'restriction_present (boolean), and applies_to (self, others or all). Use none, false '
                'and self for ordinary statements, including delivery notices. Identify every affected attachment. '
                'Separate sending or forwarding from permission to read. Describe exclusive use by its effect on others. '
                'Include the entire restriction in the quote and copy any file-use limitation verbatim into '
                'scope_restriction in its original language. Include negations and qualifiers. '
                'For non-question acts include a concrete implied question that this exact quote answers in implied. '
                'Do not invent amounts, targets or dates. Empty strings/arrays when absent.',
                dict(body=m['body'],sender=m.get('from'),message_id=m['message_id'],hash=digest(m['body'])),spec,limit=4000)
            if not isinstance(response['acts'],list):raise ValueError('invalid message-act collection')
            for proposal in response['acts']:
                try:
                    a=record(m,proposal)
                    if any(x['id']==a['id'] for x in acts):raise ValueError('duplicate act')
                    chain = []
                    parent = m.get('quoted_by')
                    while parent in by_key and parent != key and parent not in chain:
                        chain.append(parent)
                        parent = by_key[parent].get('quoted_by')
                    a['quoted_by_chain'] = chain
                    if a.get('act_error'):
                        held.append(dict(act=a['id'],reason=a['act_error']))
                    acts.append(a)
                    counts[key]+=1
                except (ValueError,KeyError) as e:held.append(dict(message=key,reason=str(e)))
        except Exception as e:
            held.append(dict(message=key,reason=str(e) if isinstance(e,(ValueError,BudgetStop)) else type(e).__name__))
    file_holds=instructions(acts,files,by_key)
    reviews=permission_review.compare(by_key,files,votes,acts) if second_read else []
    incomplete=any('message' in h and h.get('reason')!='unsupported role citation' for h in held)
    observation=None
    if second_read and measure_permissions:
        # Isolated replay of the same acts. Never asks a question or changes the live selection.
        from copy import deepcopy
        from .telemetry import observe
        baseline,_,_=_apply_permissions(deepcopy(acts),files,file_holds,incomplete)
        observation=observe(by_key,votes,baseline,reviews,incomplete,models.calls[start:thread_end])
    file_holds.extend(reviews)
    choices,overrides,issues=_apply_permissions(acts,files,file_holds,incomplete)
    held.extend(dict(message=message,reason=reason) for message,_,reason in file_holds)
    held+=issues
    evidence={a['id']:a['quote'] for a in acts}
    for f in choices:
        if f.get('message') in by_key:
            f['evidence']=(by_key[f['message']]['body'] if f['decision']=='uncertain'
                           else evidence.get(f.get('act'),''))
    needs_confirmation=pending(choices)
    active=[a for a in acts if a['state']=='current']
    summary,rejected=cited_summary([dict(text=a['quote'],acts=[a['id']]) for a in active],acts)
    held+=rejected
    actions=defaultdict(list)
    for a in active:
        if a['kind']=='request':actions[a['owner'] or 'unassigned'].append(a['id'])
    questions=[x['id'] for x in active if x['kind']=='ask']
    implied=[]
    if allow_implied and not needs_confirmation and not any(a['kind']=='ask' for a in acts):
        for kind,q in [('decision','What decisions are currently in force?'),('request','What actions were assigned and to whom?'),
                       ('inform','What updates did the thread record?')]:
            ids=[a['id'] for a in active if (a['kind'] in DECISIONS if kind=='decision' else a['kind']==kind)]
            if not ids:continue
            specifics=list(dict.fromkeys(a['implied'] for a in active if a['id'] in ids and a['implied']))
            if specifics:q=' '.join(specifics)
            try:
                answer=ask(q,choices,ids,acts) if ask else dict(status='HELD',reason='answer engine unavailable')
            except Exception as e:answer=dict(status='HELD',reason=type(e).__name__)
            if answer['status']!='VERIFIED':held.append(dict(question=q,reason=answer.get('reason') or answer['status']))
            implied.append(dict(question=q,acts=ids,answer=answer))
    result=dict(file_policy_version=FILE_POLICY_VERSION,
                permission_check=('review' if needs_confirmation else 'no_veto') if second_read else 'not_requested',
                source_digest=digest([ordered,files]),status='partial' if held else 'ok',participants=list(people.values()),acts=acts,summary=summary,
                act_counts=counts,files=choices,overrides=overrides,decisions=[a['id'] for a in active if a['kind'] in DECISIONS],
                actions=dict(actions),open_questions=questions,implied=implied,held=held,calls=models.calls[start:],
                cost_usd=sum(x['usd'] for x in models.calls[start:]))
    if observation is not None:
        from .telemetry import finish
        finish(result,observation)
    return result
