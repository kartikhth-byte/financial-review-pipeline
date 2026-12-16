"""Read-only scoring of opt-in observations. Labels are never passed to the answer engine."""
from collections import Counter
from math import fsum, isfinite
import re

from .confirmation import available
from .telemetry import VOTES, PERMISSIONS

AUDIT = ('correct', 'omitted', 'misclassified', 'unscorable')


def require(ok):
    if not ok:
        raise ValueError('Missing, stale, duplicate or invalid trial data.')


def checked(record):
    m = record.get('attachment_metrics') or {}
    require(m.get('version') == 1 and re.fullmatch('[0-9a-f]{32}', m.get('trial_id', '')))
    require(m['vote_origin'] in ('generated','failed','unknown','cache'))
    files = record['files']
    slots = [i for i, f in enumerate(files, 1) if available(f)]
    require(slots and slots == m['slots'] and m['votes'])
    for key in ('proposal', 'without_vote'):
        require(len(m[key]) == len(slots) and all(v in PERMISSIONS for v in m[key]))
    require(all(v in VOTES + ('missing', 'invalid') for v in m['votes']))
    if 'veto_by_message' in m:
        flags = m['veto_by_message']
        require(isinstance(flags, list) and len(flags) == len(m['votes'])
                and all(type(x) is bool for x in flags) and any(flags) == m['veto'])
    require(all(type(m[k]) is int and m[k] >= 0 for k in ('cache_hits', 'failed_calls', 'extra_votes')))
    require(all(type(m[k]) is bool for k in ('upper_bound', 'incomplete_extraction', 'veto')))
    require(type(m['intake_usd']) in (int, float) and isfinite(m['intake_usd']) and m['intake_usd'] >= 0)
    return m


def template(record):
    """Position only. No proposed decisions are revealed before the operator labels the case."""
    m = checked(record)
    return dict(trial_id=m['trial_id'], slots=m['slots'], expected=[None]*len(m['slots']),
                messages=[None]*len(m['votes']), act_audit=[None]*len(m['votes']))


def label_index(records, labels):
    templates = [template(r) for r in records]
    index = {r['trial_id']: r for r in templates}
    require(index and len(index) == len(templates))
    if labels is None:
        return index
    require(isinstance(labels, list) and len(labels) == len(index))
    result = {}
    for lab in labels:
        require(isinstance(lab, dict) and lab.get('trial_id') in index)
        key = lab['trial_id']
        form = index[key]
        require(key not in result and set(lab) == set(form) and lab['slots'] == form['slots'])
        for field, choices in [('messages', VOTES), ('expected', PERMISSIONS), ('act_audit', AUDIT)]:
            values = lab[field]
            require(isinstance(values, list) and len(values) == len(form[field]))
            require(all(x is None or x in choices for x in values))
        for label, audit in zip(lab['messages'], lab['act_audit']):
            require(audit is None or label not in (None, 'ordinary'))
        if all(x == 'ordinary' for x in lab['messages']):
            require(all(x in (None, 'consider') for x in lab['expected']))
        result[key] = lab
    return result


def exposure(decisions, expected):
    """A permissive proposal warrants investigation. No information about actual reads is implied."""
    if 'uncertain' in decisions:
        return False
    levels = {'consider': 2, 'limited': 1, 'ignore': 0}
    return any(want == 'uncertain' or (want and levels[got] > levels[want])
               for got, want in zip(decisions, expected))


def attribution(record, truths, valid, opportunity):
    """Only credit a matching restriction or abstention on a relevant message."""
    if not opportunity:
        return None
    if not valid:
        return 'invalid'
    m = record['attachment_metrics']
    flags = m.get('veto_by_message')
    ambiguous = False
    for i, (truth, vote) in enumerate(zip(truths, m['votes'])):
        if truth not in ('exclude', 'limited', 'review') or vote not in (truth, 'review'):
            continue
        if flags is not None:
            if flags[i]:
                return 'matched'
        # Earlier snapshots lack the per-message flags. A review vote always
        # vetoes. A single message or an empty act list also proves causality.
        elif vote == 'review' or len(truths) == 1 or record.get('acts') == []:
            return 'matched'
        else:
            ambiguous = True
    if ambiguous or None in truths:
        return 'unattributed'
    return 'coincidental'


def score(record, label):
    m = checked(record)
    review = record.get('review') or {}
    before, proposal = m['without_vote'], m['proposal']
    auto = 'uncertain' not in proposal
    require(review.get('status') in ((None,) if auto else ('pending', 'confirmed')))
    status = review.get('status', 'automatic')
    choices = [record['files'][i-1]['decision'] for i in m['slots']]
    require(all(x in PERMISSIONS for x in choices))
    if status == 'confirmed':
        require('uncertain' not in choices)
    else:
        require(choices == proposal)
    elapsed = review.get('visible_ms')
    require(elapsed is None or (status == 'confirmed' and type(elapsed) is int and 0 <= elapsed <= 86400000))
    ordinary = None if None in label['messages'] else all(x == 'ordinary' for x in label['messages'])
    expected = ['consider']*len(proposal) if ordinary else label['expected']
    # A stricter confirmation disputes the original label. A more permissive
    # confirmation remains a safety alert and must never be suppressed.
    conflicts = [slot for slot, want, got in zip(m['slots'], expected, choices)
                 if status == 'confirmed' and want in ('consider', 'limited')
                 and exposure([want], [got])]
    if conflicts:
        ordinary = None
    extra = not auto and 'uncertain' not in before and m['veto']
    valid_votes = not m['extra_votes'] and not set(m['votes']).intersection(('invalid','missing'))
    risky = exposure(before, expected)
    credit = attribution(record, label['messages'], valid_votes, extra and risky and not conflicts)
    vote_results = Counter()
    for truth, vote in zip(label['messages'], m['votes']):
        if truth is None:
            continue
        if vote in ('invalid', 'missing'):
            outcome = 'unavailable'
        elif truth == vote:
            outcome = 'correct'
        elif vote == 'review':
            outcome = 'abstained'
        elif vote == 'ordinary':
            outcome = 'omitted'
        else:
            outcome = 'misclassified'
        vote_results[outcome] += 1
    return dict(trial_id=m['trial_id'], ordinary=ordinary, status=status, slots=m['slots'],
                vote_origin=m['vote_origin'], valid_votes=valid_votes,
                votes=dict(Counter(m['votes'])), extra_votes=m['extra_votes'], vote_results=dict(vote_results),
                act_audit=dict(Counter(x for x in label['act_audit'] if x)),
                incomplete_extraction=m['incomplete_extraction'], veto=m['veto'], additional_pause=extra,
                label_conflict=bool(conflicts), conflict_slots=conflicts,
                risky_without_vote=risky, prevention_attribution=credit,
                prevented_risky_proposal=credit == 'matched',
                check_permissions_now=exposure(choices, expected),
                without_vote=before, proposal=proposal, operator=choices if status == 'confirmed' else None,
                visible_ms=elapsed, intake_usd=m['intake_usd'], upper_bound=m['upper_bound'],
                cache_hits=m['cache_hits'], failed_calls=m['failed_calls'])


def rate(n, total):
    return dict(count=n, total=total, fraction=round(n/total, 6) if total else None)


def report(records, labels=None):
    index = label_index(records, labels)
    rows = [score(r, index[r['attachment_metrics']['trial_id']]) for r in records]
    scored = [r for r in rows if not r['label_conflict']]
    ordinary = [r for r in scored if r['ordinary'] is True]
    confirmed = [r for r in rows if r['status'] == 'confirmed']
    timed = [r['visible_ms'] for r in confirmed if r['visible_ms'] is not None]
    instructions = Counter()
    vote_results = Counter()
    for r in scored:
        instructions.update(r['act_audit'])
        vote_results.update(r['vote_results'])
    audited = sum(instructions[x] for x in AUDIT[:3])
    labels_scored = [index[r['trial_id']] for r in scored]
    expected = sum(t not in (None, 'ordinary') for lab in labels_scored for t in lab['messages'])
    live = [r for r in ordinary if r['vote_origin']=='generated' and r['valid_votes']]
    opportunities = [r for r in scored if r['risky_without_vote']
                     and r['prevention_attribution'] != 'unattributed']
    generated = [r for r in opportunities if r['vote_origin']=='generated' and r['valid_votes']]
    comparable = [(before,after) for r in confirmed for before,after in zip(r['without_vote'],r['operator'])
                  if before!='uncertain']
    aggregate = dict(
        label_conflicts=len(rows)-len(scored),
        coincidental_vetoes=sum(r['prevention_attribution']=='coincidental' for r in rows),
        unattributed_vetoes=sum(r['prevention_attribution']=='unattributed' for r in rows),
        prevented_rate=rate(sum(r['prevented_risky_proposal'] for r in opportunities),len(opportunities)),
        generated_prevented_rate=rate(sum(r['prevented_risky_proposal'] for r in generated),len(generated)),
        operator_changes_from_baseline=rate(sum(a!=b for a,b in comparable),len(comparable)),
        vote_origins=dict(Counter(r['vote_origin'] for r in rows)),
        invalid_vote_cases=sum(not r['valid_votes'] for r in rows),
        generated_ordinary_review=rate(sum('review' in r['votes'] for r in live),len(live)),
        generated_ordinary_additional_pauses=rate(sum(r['additional_pause'] for r in live),len(live)),
        cases=len(rows), unlabelled=sum(r['ordinary'] is None for r in scored),
        automatic=rate(sum(r['status']=='automatic' for r in rows), len(rows)),
        ordinary_automatic=rate(sum(r['status']=='automatic' for r in ordinary), len(ordinary)),
        ordinary_explicit_review=rate(sum(r['votes'].get('review',0) for r in ordinary),
                                      sum(sum(r['votes'].values()) for r in ordinary)),
        ordinary_cases_with_review_vote=rate(sum('review' in r['votes'] for r in ordinary), len(ordinary)),
        ordinary_additional_pauses=rate(sum(r['additional_pause'] for r in ordinary), len(ordinary)),
        veto=rate(sum(r['veto'] for r in rows), len(rows)),
        additional_pauses=sum(r['additional_pause'] for r in rows),
        prevented_risky_proposals=sum(r['prevented_risky_proposal'] for r in rows),
        check_permissions_now=sum(r['check_permissions_now'] for r in rows),
        vote_results=dict(vote_results), act_audit=dict(instructions), act_coverage=rate(audited,expected),
        act_omission=rate(instructions['omitted'],audited),
        act_misclassification=rate(instructions['misclassified'],audited),
        permissions_labelled=rate(sum(x is not None or all(t=='ordinary' for t in lab['messages'])
                                      for lab in labels_scored for x in lab['expected']),
                                  sum(len(lab['expected']) for lab in index.values())),
        confirmations=len(confirmed), timed_reviews=len(timed),
        mean_visible_ms=round(fsum(timed)/len(timed)) if timed else None,
        intake_usd=round(fsum(r['intake_usd'] for r in rows),10),
        includes_upper_bound=any(r['upper_bound'] for r in rows))
    return dict(summary=aggregate, cases=rows)


def add_ledger_costs(result, case_ids, path):
    """Read an atomic ledger snapshot. Count each ticket once, across all intake attempts."""
    from budget import Budget
    require(path.is_file() and len(case_ids)==len(result['cases']))
    latest = {}
    for event in Budget(path, 0)._read()[1]:
        previous = latest.get(event['id'])
        require(all(event.get(k) for k in ('category','scope','model','time','purpose')))
        if previous is None:
            require(event['state']=='reserved')
        else:
            require(event['state']=='settled' and all(previous[k]==event[k] for k in ('category','scope','model')))
            require(previous['state']=='reserved' or
                    (previous['model']=='RunPod' and previous.get('termination_confirmed') is False
                     and event.get('reconciled') is True))
        latest[event['id']] = event
    for cid, row in zip(case_ids, result['cases']):
        events = [e for e in latest.values() if e['scope']==cid and e['category'] in ('intake','ocr')]
        charges = {'api':[], 'gpu_estimate':[], 'retained_upper_bound':[], 'unresolved':[]}
        for e in events:
            if e['state']=='reserved' or e.get('cost_basis','').startswith('upper bound'):
                key = 'unresolved'
            elif e['model']=='RunPod':
                if e.get('termination_confirmed') is not True:
                    key = 'unresolved'
                elif (e.get('reconciled') or e.get('cost_basis') in
                      ('reserved amount', 'absence confirmed, prior charge retained')):
                    key = 'retained_upper_bound'
                else:
                    key = 'gpu_estimate'
            else:
                key = 'api'
            charges[key].append(e['usd'])
        # A missing scope is unknown. Do not report it as free.
        row['ledger'] = (dict(tickets=len(events), **{k+'_usd':round(fsum(v),10)
                                                      for k,v in charges.items()}) if events else None)
    rows = [r['ledger'] for r in result['cases'] if r['ledger']]
    result['summary']['ledger_coverage'] = rate(len(rows),len(case_ids))
    result['summary']['ledger_totals'] = ({k:round(fsum(row[k] for row in rows),10)
                                          for k in ('api_usd','gpu_estimate_usd','retained_upper_bound_usd','unresolved_usd')} if rows else None)
