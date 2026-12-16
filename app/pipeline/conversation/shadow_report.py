"""One observation per original email. No mail text or document identifiers in the report."""
from collections import Counter
import json
import re

from answer_graph.models import digest
from .policy import FILE_POLICY_VERSION
from .shadow import check, adjudicate, setup, members, review_digest

ORDINARY = 200
RESTRICTED = 300
MAX_PAUSES = 20


def freeze(conn, root, hashes):
    root = root.resolve()
    check(len(hashes) == ORDINARY + RESTRICTED == len(set(hashes))
          and all(re.fullmatch('[0-9a-f]{64}', h) for h in hashes), 'Expected 500 unique email hashes.')
    check(not root.exists() or not any(root.iterdir()), 'A cohort needs a fresh root.')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with conn.transaction():
        setup(conn)
        conn.execute('LOCK TABLE pipeline_catalog.shadow_trials IN SHARE ROW EXCLUSIVE MODE')
        check(not conn.execute('SELECT 1 FROM pipeline_catalog.shadow_trials WHERE root=%s OR source_sha=ANY(%s)',
                               [str(root), hashes]).fetchone(), 'An email or root is already enrolled.')
        conn.execute('INSERT INTO pipeline_catalog.shadow_cohorts VALUES (%s,%s,%s)',
                     [str(root), FILE_POLICY_VERSION, json.dumps(sorted(hashes))])
        with (root/'.supervised').open('x') as marker:
            marker.write(digest(sorted(hashes)))
    return digest(sorted(hashes))


def too_permissive(candidate, truth):
    mode = candidate['decision']
    if mode == 'ignore':
        return False
    if truth['decision'] in ('hold','ignore'):
        return True
    if truth['decision'] == 'limited':
        return mode != 'limited' or candidate.get('purpose') != truth['purpose']
    return False


def summarize(rows, cohort=None):
    seen, origins, readers = set(), Counter(), set()
    ordinary = restricted = pauses = risks = automatic = underuse = unfinished = conflicts = 0
    cost = 0.0
    for source, version, phase, rec in rows:
        check(source not in seen and version == FILE_POLICY_VERSION, 'Duplicate or stale observation.')
        seen.add(source)
        if phase in ('analyzing','waiting'):
            unfinished += 1
            continue
        prediction, labels = rec['prediction'], rec['choices']
        result = adjudicate(prediction, labels)
        check(result == (phase if phase in ('held','conflict') else 'confirmed')
              and phase in ('held','conflict','confirmed','processing','complete','failed'),
              'Review and enforcement disagree.')
        if phase in ('processing','failed'):
            unfinished += 1
        conflicts += phase == 'conflict'
        files = prediction['files']
        check(all(f['decision'] in ('ignore','limited','consider','uncertain') for f in files),
              'Unknown prediction.')
        origins[prediction['origin']] += 1
        readers.add(prediction['reader'])
        cost += prediction['cost_usd']
        auto = all(f['decision'] != 'uncertain' for f in files)
        automatic += auto
        if all(c['decision'] == 'consider' for c in labels):
            ordinary += 1
            pauses += not auto
            underuse += auto and any(f['decision'] != 'consider' for f in files)
        else:
            restricted += 1
            risks += auto and any(too_permissive(f,c) for f,c in zip(files,labels))
    complete = bool(cohort and len(cohort) == len(seen) and set(cohort) == seen and len(seen) == ORDINARY + RESTRICTED
                    and ordinary == ORDINARY and restricted == RESTRICTED and not unfinished
                    and origins == {'generated':len(seen)} and len(readers)==1)
    verdict = 'INCOMPLETE'
    if complete:
        verdict = 'PASS' if not risks and not conflicts and pauses <= MAX_PAUSES else 'FAIL'
    return dict(gate=verdict, policy=FILE_POLICY_VERSION, cohort_digest=digest(sorted(cohort)) if cohort else None,
                enrolled=len(seen), unfinished=unfinished, origins=dict(origins), readers=len(readers),
                reviewed=ordinary+restricted, operator_conflicts=conflicts, predicted_automatic=automatic,
                restricted=restricted, unsafe_automatic_cases=risks, ordinary=ordinary,
                ordinary_predicted_pauses=pauses, ordinary_automatic_restrictions=underuse,
                ordinary_pause_rate=pauses/ordinary if ordinary else None,
                reviewed_cost_usd=round(cost,10),
                thresholds=dict(restricted=RESTRICTED, ordinary=ORDINARY, max_unsafe=0, max_pauses=MAX_PAUSES))


def read(conn, root):
    root = root.resolve()
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cohort = members(conn,root)
        rows = conn.execute("""SELECT source_sha, policy, phase, record, revision, binding
            FROM pipeline_catalog.shadow_trials WHERE root=%s ORDER BY source_sha""", [str(root)]).fetchall()
        for _, _, phase, rec, revision, binding in rows:
            if phase not in ('analyzing','waiting'):
                check(rec.get('review_digest') == review_digest(revision, binding, rec), 'Review integrity error.')
        return summarize([row[:4] for row in rows], cohort)
