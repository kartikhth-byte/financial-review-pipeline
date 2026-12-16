"""Local supervised intake. Predictions are observations, never extraction credentials."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import sys
from uuid import uuid4

from answer_graph.models import Models, digest
from budget import SliceLedger
from .confirmation import proposal, validate
from .policy import FILE_POLICY_VERSION, instructions, matches_purpose
from .understanding import understand, _apply_permissions


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def file_id(att):
    kind = att['detected_type']
    kind = 'pdf' if kind in ('pdf', 'png', 'jpeg', 'tiff', 'gif') else kind
    return kind + '-' + att['sha256'][:63-len(kind)]


def candidates(attachments, admission, kinds):
    """Use MIME metadata and security admission only. Never open a reader here."""
    check(not any(a.get('outcome') == 'duplicate' for a in attachments),
          'Duplicate payloads need a separate review of all aliases.')
    clean = {v['file']: v['sha256'] for v in admission['admitted']}
    blocked = {q['file'] if isinstance(q, dict) else q for q in admission.get('quarantined', [])}
    files = []
    for att in attachments:
        name = att.get('staged_as')
        if not name or name in blocked or att['detected_type'] not in kinds:
            continue
        if name not in clean:
            continue
        check(clean[name] == att['sha256'], 'Admission and MIME identity differ.')
        files.append(dict(document_id=file_id(att), part=att['part'], name=att['filename'],
                          sha256=att['sha256'], status='ready'))
    check(files and len({f['document_id'] for f in files}) == len(files)
          and len({f['part'] for f in files}) == len(files), 'No unique eligible inventory.')
    return files


def compact(files):
    """Never store quoted mail, message text or model drafts in trial observations."""
    keys = ('document_id','part','name','sha256','status','decision','locked','purpose')
    return [dict({k:f[k] for k in keys if k in f}, reason='Blind shadow proposal') for f in files]


def review_digest(revision, binding, record):
    return digest([revision, binding, record['prediction'], record['choices'], record['reviewed_at']])


def predict(thread, files, models=None):
    """The local baseline uses no fake model responses. The configured reader is opt-in."""
    by_key = {m['msg_key']: m for m in thread}
    check(by_key and len(thread) == len(by_key), 'Invalid message inventory.')
    if models is None:
        choices, _, _ = _apply_permissions([], files, instructions([], files, by_key), False)
        return dict(files=compact(choices), origin='rules', reader='source-only', calls=0, cost_usd=0)
    record = understand(thread, files, models, check_permissions=True, measure_permissions=True,
                        allow_implied=False)
    metrics = record['attachment_metrics']
    origin = metrics['vote_origin']
    if metrics['failed_calls'] or metrics['incomplete_extraction'] or metrics['extra_votes'] or any(
            vote in ('invalid', 'missing') for vote in metrics['votes']):
        origin = 'incomplete'
    elif metrics['cache_hits']:
        origin = 'cache'
    return dict(files=compact(record['files']), origin=origin, reader=models.name('CHECK_MODEL') if isinstance(models,Models) else 'scripted',
                calls=len(record['calls']),
                cost_usd=record['cost_usd'], metrics=metrics)


def display(value):
    # Do not let a MIME header or message inject terminal control sequences.
    return json.dumps(value, ensure_ascii=True)


def prompt(thread, files):
    """Trusted local operator only. Do not disclose predictions or preselect decisions."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    print('Read the original instructions. Only approve extraction if it is authorized.\n'
          'A measure limit restricts answering. Extraction still processes the whole document.\n'
          'Use hold for unresolved permissions. Blank input pauses without saving.')
    for m in thread:
        print(display({k:m.get(k) for k in ('msg_key','sent','from','to','cc','subject','body',
                                            'unresolved_visibility','hidden_text_removed','alternative_differences')}))
    for i, f in enumerate(files, 1):
        print(i, display(f['name']), 'MIME part', display(f['part']), f['sha256'][:12])
    choices = []
    try:
        for i, f in enumerate(files, 1):
            mode = input(f'{i}  consider / limited / ignore / hold > ').strip()
            if not mode:
                return None
            purpose = input('Permitted measure > ').strip() if mode == 'limited' else ''
            choices.append(dict(document_id=f['document_id'], decision=mode, purpose=purpose))
        if input('Type CONFIRM to record all decisions, or Return to pause > ') != 'CONFIRM':
            return None
    except (EOFError, KeyboardInterrupt):
        return None
    return choices


def adjudicate(prediction, choices):
    """Keep the independent label even if a locked denial prevents its enforcement."""
    rows = proposal(prediction)
    check(isinstance(choices,list) and len(choices) == len(rows), 'Incomplete operator decisions.')
    for row, item in zip(rows, choices):
        check(isinstance(item,dict) and set(item) == {'document_id','decision','purpose'}
              and item['document_id'] == row['document_id']
              and item['decision'] in ('consider','limited','ignore','hold'), 'Invalid decision or order.')
        purpose = item['purpose']
        check(isinstance(purpose,str) and (purpose == '' if item['decision'] != 'limited' else
              0 < len(purpose) <= 160 and purpose == purpose.strip() and purpose.isprintable()
              and matches_purpose(purpose, purpose)), 'Invalid permitted measure.')
    if any(c['decision'] == 'hold' for c in choices):
        return 'held'
    try:
        validate(rows, choices)
    except ValueError:
        return 'conflict'
    return 'confirmed'


def authorized(prediction, choices):
    check(adjudicate(prediction, choices) == 'confirmed', 'Unresolved or conflicting permissions.')
    return validate(proposal(prediction), choices)


def setup(conn):
    conn.execute("""CREATE SCHEMA IF NOT EXISTS pipeline_catalog;
        CREATE TABLE IF NOT EXISTS pipeline_catalog.shadow_cohorts (
          root text PRIMARY KEY, policy integer NOT NULL, members jsonb NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_catalog.shadow_trials (
          case_id text PRIMARY KEY, root text NOT NULL, source_sha text UNIQUE NOT NULL,
          revision text UNIQUE NOT NULL, binding text NOT NULL, policy integer NOT NULL,
          phase text NOT NULL, record jsonb NOT NULL)""")


def members(conn, root):
    row = conn.execute('SELECT policy, members FROM pipeline_catalog.shadow_cohorts WHERE root=%s',
                       [str(root.resolve())]).fetchone()
    if row:
        check(row[0] == FILE_POLICY_VERSION, 'Cohort policy changed.')
        return row[1]


class Trial:
    """A database row binds a single review to the exact admitted case and policy."""
    def __init__(self, conn, case, source, args):
        self.conn, self.case, self.cid = conn, case, case.name
        self.source, self.args = source, args
        check(conn.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',
                           ['shadow:'+self.cid]).fetchone()[0], 'This case is being reviewed.')
        setup(conn)
        cohort = members(conn,case.parent)
        marker = (case.parent/'.supervised').read_text()
        check(marker == (digest(sorted(cohort)) if cohort is not None else ''),
              'Trial root and database cohort differ.')
        self.frozen = cohort is not None
        if cohort is not None:
            check(source in cohort, 'Email is outside the frozen cohort.')
        self.row = conn.execute("""SELECT root, source_sha, revision, binding, policy, phase, record
            FROM pipeline_catalog.shadow_trials WHERE case_id=%s""", [self.cid]).fetchone()
        if self.row:
            check(self.row[0] == str(case.parent) and self.row[1] == source
                  and self.row[4] == FILE_POLICY_VERSION, 'Different root, source or policy.')
            check(self.row[5] in ('waiting','confirmed','held','conflict','complete'),
                  'An earlier attempt was interrupted. Reconcile it before continuing.')
        else:
            check(not args.extract_approved and not case.exists(), 'A new review requires a fresh case.')
            import documents
            check(not any(d['case_id']==self.cid for d in documents.catalog(conn,include_pending=True)),
                  'The case already contains documents.')

    def transition(self, old, new):
        result = self.conn.execute("""UPDATE pipeline_catalog.shadow_trials SET phase=%s,record=%s
            WHERE case_id=%s AND revision=%s AND binding=%s AND phase=%s AND policy=%s""",
            [new, json.dumps(self.record), self.cid, self.revision, self.binding, old, FILE_POLICY_VERSION])
        check(result.rowcount == 1, 'Stale or duplicate shadow review.')

    def gate(self, thread, attachments, a1, a2, kinds):
        files = candidates(attachments, a2, kinds)
        check(a1['input']['sha256'] == self.source, 'Original email changed.')
        self.binding = digest([self.cid, str(self.case), self.source, FILE_POLICY_VERSION,
                               thread, attachments, a1, a2, files])
        if self.row:
            _, _, self.revision, binding, _, phase, self.record = self.row
            check(binding == self.binding, 'Review no longer matches the admitted email.')
            if phase != 'waiting':
                check(self.record.get('review_digest') == review_digest(self.revision, binding, self.record),
                      'Saved operator review changed.')
            if self.args.shadow_model:
                check(self.record['model_requested'], 'Start a fresh trial to change the reader.')
        else:
            self.revision = uuid4().hex
            self.record = dict(model_requested=self.args.shadow_model)
            models = None
            if self.args.shadow_model:
                check(all(0 < float(os.getenv(k,'0')) < float('inf') for k in
                          ('SLICE_BUDGET_USD','RUN_BUDGET_USD')), 'Model budget disabled.')
                models = Models(SliceLedger(), 'intake', self.cid)
            self.conn.execute("""INSERT INTO pipeline_catalog.shadow_trials VALUES
                (%s,%s,%s,%s,%s,%s,'analyzing',%s)""",
                [self.cid, str(self.case.parent), self.source, self.revision, self.binding,
                 FILE_POLICY_VERSION, json.dumps(self.record)])
            self.record['prediction'] = predict(thread, files, models)
            self.transition('analyzing', 'waiting')
            phase = 'waiting'
        prediction = self.record['prediction']
        check([{k:f[k] for k in files[0]} for f in prediction['files']] == files,
              'Prediction inventory differs from intake.')
        self.review_status = phase
        if self.args.extract_approved:
            if self.frozen:
                raise ValueError('Frozen evaluation cases are review-only.')
            check(phase == 'confirmed', 'A prior confirmed review is required.')
            self.permissions = authorized(prediction, self.record['choices'])
            check(not (self.case/'documents').exists(), 'Existing extraction cannot be reused.')
            for att in attachments:
                if not att.get('staged_as') or file_id(att) not in self.permissions:
                    continue
                if self.permissions[file_id(att)]['decision'] == 'ignore':
                    continue
                path = self.case/'admitted'/att['staged_as']
                check(path.is_file() and not path.is_symlink() and
                      sha256(path.read_bytes()).hexdigest() == att['sha256'], 'Admitted attachment changed.')
            self.record['extraction_started_at'] = datetime.now(timezone.utc).isoformat()
            self.transition('confirmed','processing')
            return True
        if phase == 'waiting':
            choices = prompt(thread, files)
            if choices is None:
                print('Review pending. No document extraction. Resume with the same command in a terminal.')
                return False
            phase = adjudicate(prediction, choices)
            self.record.update(choices=choices, reviewed_at=datetime.now(timezone.utc).isoformat())
            self.record['review_digest'] = review_digest(self.revision, self.binding, self.record)
            self.transition('waiting',phase)
            self.review_status = phase
        print('Supervised review',phase,'— no extraction on this pass.')
        if phase == 'conflict':
            print('A prior denial or purpose limit prevents these choices. The case remains blocked.')
        if phase in ('confirmed','complete'):
            print('Review recorded. Reference', self.revision)
        return False

    def publish(self, conn, results):
        """Only the operator choices reach the answering graph. No second analysis."""
        from .service import store
        files = []
        for entry in results:
            did = entry.get('document_id')
            if not did or did=='thread':
                continue
            choice = self.permissions[did]
            check(choice['decision'] in ('consider','limited'), 'Unexpected extracted attachment.')
            files.append(dict(document_id=did, name=entry['name'], part=entry['part'], status=entry['status'],
                              reason='Confirmed before extraction', **choice))
        record = dict(case_id=self.cid, file_policy_version=FILE_POLICY_VERSION,
                      supervised_revision=self.revision, source_digest=self.binding,
                      status='ok', files=files, acts=[], implied=[], summary=[], calls=[], held=[],
                      cost_usd=self.record['prediction']['cost_usd'], permission_check='supervised')
        with conn.transaction():
            store(conn, self.cid, record)
        self.record['published_digest'] = digest(record)
        return record
