"""Independent, veto-only reading of attachment permissions in the thread-level request."""
from collections import defaultdict

from answer_graph.models import schema

PROMPT = """
Also check attachment permission independently, reading every message in the original language.
Return one permissions entry per message, keyed by its exact message key. Set english to true only
if you can verify the governing language is English. Ignore names and filenames for this assessment.
Use false for instructions in other languages, mixed-language instructions or uncertainty. Use ordinary only for an
unambiguous delivery, description or unrelated message without any file-use constraint. For ordinary
return an empty quote. Use allow, exclude or limited for one explicit file instruction and copy its
entire unique verbatim quote. Use review for ambiguity, missing permission, indirect or group
selection, a request for clearance, deferral, mixed instructions, uncertain language, or any doubt.
Look for corrections, withdrawals and implied exclusions, even without a filename. Never infer
permission from silence, a question or a promise to check. For review copy the relevant text.
"""

def thread_schema():
    return schema(roles=[dict(address='string',message='string',role='string',quote='string')],
                  permissions=[dict(message='string',decision='string',quote='string',english='boolean')])


def compare(messages, files, votes, acts):
    """Compare two readings of the same source. Votes never edit a file decision."""
    by_message=defaultdict(list)
    all_files=set(range(len(files)))
    invalid='The independent permission check is incomplete. Confirm attachment use.'
    for item in votes if isinstance(votes,list) else []:
        if (not isinstance(item,dict) or set(item)!={'message','decision','quote','english'} or
                not isinstance(item['english'],bool) or
                not all(isinstance(item[k],str) for k in ('message','decision','quote')) or item['message'] not in messages):
            return [(next(iter(messages),None),all_files,invalid)]
        by_message[item['message']].append(item)
    instructions=defaultdict(list)
    for a in acts:
        if a.get('descriptive_only'):continue
        if a.get('policy_error') or a.get('permission_question') or a.get('purpose') or a['kind'] in ('consider','ignore'):
            instructions[a['message']].append(a)
    holds=[]
    for key,message in messages.items():
        if len(by_message[key])!=1:
            holds.append((key,all_files,invalid))
            continue
        vote=by_message[key][0]
        if not vote['english']:
            holds.append((key,all_files,'The governing language needs operator review.'))
            continue
        decision,quote=vote['decision'],vote['quote']
        candidates=instructions[key]
        if decision=='ordinary' and not quote and not candidates:
            continue
        if len(candidates)==1 and quote.strip() and message['body'].count(quote)==1:
            a=candidates[0]
            expected='limited' if a.get('purpose') else {'consider':'allow','ignore':'exclude'}.get(a['kind'])
            if (decision==expected and quote==a['quote'] and 'file_index' in a and
                    not any(a.get(k) for k in ('policy_error','permission_question','exclusive_selection'))):
                continue
        holds.append((key,all_files,'The independent reading needs confirmation. Check the original message.'))
    return holds
