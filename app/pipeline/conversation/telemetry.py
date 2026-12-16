"""Opt-in attachment trial observations. No content, source identifiers or external sinks."""
from math import fsum
from uuid import uuid4

from .confirmation import available

VOTES = ('ordinary', 'allow', 'exclude', 'limited', 'review')
PERMISSIONS = ('consider', 'ignore', 'limited', 'uncertain')


def observe(messages, votes, baseline, reviews, incomplete, thread_calls):
    """Count each message once. Preserve unavailable votes separately from explicit reviews."""
    readings = {}
    extras = 0
    for item in votes if isinstance(votes, list) else ():
        key = item.get('message') if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in messages:
            extras += 1
            continue
        if (key in readings or set(item) != {'message', 'english', 'decision', 'quote'}
                or type(item['english']) is not bool or not isinstance(item['quote'], str)
                or item['decision'] not in VOTES):
            readings[key] = 'invalid'
        else:
            readings[key] = item['decision']
    # Retain ordinal positions only. An unrelated veto must not receive credit
    # for a restriction in a different message.
    held_keys = {key for key, _, _ in reviews}
    last = thread_calls[-1] if thread_calls else {}
    origin = ('cache' if 'cache' in last else 'failed' if last.get('error') else
              'generated' if last.get('stop_reason') == 'tool_use' else 'unknown')
    return dict(version=1, trial_id=uuid4().hex, vote_origin=origin,
                votes=[readings.get(key, 'missing') for key in messages],
                extra_votes=extras, veto=bool(reviews), incomplete_extraction=incomplete,
                veto_by_message=[key in held_keys for key in messages],
                without_vote=[f['decision'] for f in baseline if available(f)])


def finish(record, observation):
    files = record['files']
    slots = [i for i, f in enumerate(files, 1) if available(f)]
    if not slots:
        return
    calls = record['calls']
    # Some delivery failures retain an upper bound. Do not report that as measured usage.
    uncertain = any(c.get('cost_basis', '').startswith('upper bound') for c in calls)
    observation.update(slots=slots, proposal=[files[i-1]['decision'] for i in slots],
                       intake_usd=round(fsum(c['usd'] for c in calls), 10),
                       upper_bound=uncertain, cache_hits=sum('cache' in c for c in calls),
                       failed_calls=sum(bool(c.get('error')) for c in calls))
    record['attachment_metrics'] = observation
