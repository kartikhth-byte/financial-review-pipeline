"""Case/document identity and fail-closed PostgreSQL schema selection.

Local page/cell/chunk IDs remain unchanged. Their full identity is
(case_id, document_id, local_id). Each document has its own SQL namespace,
including chat history, so every existing source check uses the same boundary.
This is application data separation, not user authorization or database RLS.
"""
import hashlib
import json
import re
from pathlib import Path
from psycopg import sql

TABLES = ('sources', 'messages', 'pages', 'cells', 'chunks', 'receipts', 'corpus_identity')
CHAT_DDL = """CREATE TABLE IF NOT EXISTS chat_turns (
 request_id text PRIMARY KEY, session_id text NOT NULL, turn_no int NOT NULL,
 question text NOT NULL, status text, record jsonb, corpus_fp text,
 context_used jsonb, created_at timestamptz DEFAULT now());
 CREATE INDEX IF NOT EXISTS chat_turns_session ON chat_turns (session_id, turn_no)"""


class SelectionRequired(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value):
        raise ValueError('case and document IDs must be 1–64 letters, digits, hyphens or underscores')
    return value


def current(conn):
    return getattr(conn, '_pipeline_document', None)


def public_info(document):
    return {k: document[k] for k in ('case_id', 'case_name', 'document_id', 'document_name', 'source_sha256')}


def exists(conn):
    return conn.execute("SELECT to_regclass('pipeline_catalog.documents')").fetchone()[0] is not None


def catalog(conn, *, include_pending=False):
    if not exists(conn):
        return []
    rows = conn.execute("""SELECT d.case_id, c.name, d.document_id, d.name, d.schema_name,
        d.run_path, d.source_sha256 FROM pipeline_catalog.documents d
        JOIN pipeline_catalog.cases c USING(case_id) WHERE d.ready OR %s ORDER BY d.case_id,d.document_id""",(include_pending,)).fetchall()
    return [dict(zip(('case_id', 'case_name', 'document_id', 'document_name', 'schema_name', 'run_path', 'source_sha256'), r)) for r in rows]


def resolve(conn, case_id=None, document_id=None, *, include_pending=False):
    """Infer only a unique choice. An explicit invalid scope never falls back."""
    if document_id and not case_id:
        raise SelectionRequired('Select a case before selecting a document.')
    if case_id is not None: identifier(case_id)
    if document_id is not None: identifier(document_id)
    rows = catalog(conn, include_pending=include_pending)
    if not rows and not exists(conn) and not case_id and not document_id:
        return None  # Unregistered legacy single-document database.
    choices = [d for d in rows if (case_id is None or d['case_id'] == case_id)
               and (document_id is None or d['document_id'] == document_id)]
    if len(choices) != 1:
        raise SelectionRequired('Select one case and one document before asking a question or opening a source.')
    return choices[0]


def bind(conn, document, *, creating=False):
    schema = document['schema_name']
    if not creating:
        missing = [t for t in TABLES if conn.execute('SELECT to_regclass(%s)', (f'{schema}.{t}',)).fetchone()[0] is None]
        if missing: raise ValueError('document storage is incomplete: ' + ', '.join(missing))
    import multi_document
    multi_document.clear(conn)
    # No public fallback: a missing table must never read a legacy/other corpus.
    conn.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(schema)))
    conn._pipeline_document = dict(document)


def register(conn, case_id, document_id, name, run, case_name=None, *, adopting=False):
    """Caller owns the transaction; ready is set only after storage verifies."""
    case_id, document_id = identifier(case_id), identifier(document_id)
    if not isinstance(name, str) or not name.strip() or len(name) > 240:
        raise ValueError('provide a document name of 1–240 characters')
    run = Path(run).resolve()
    intake = json.loads((run/'receipts/a1_intake.json').read_text()).get('input', {})
    if intake.get('kind') == 'email_thread':
        digest = intake.get('sha256')  # the thread document's source is the email file itself
    else:
        admitted = json.loads((run/'receipts/a2_admission.json').read_text())['admitted']
        # one admitted source per document: a PDF, or an Office/text file read from its own structure
        sources = [a for a in admitted if a['file'].lower().endswith('.pdf')] or admitted
        if len(sources) != 1: raise ValueError('register one extracted PDF run per document' if not admitted or any(a['file'].lower().endswith('.pdf') for a in admitted)
                                               else 'register one admitted source file per document')
        digest = sources[0]['sha256']
    if not re.fullmatch(r'[0-9a-f]{64}', digest): raise ValueError('invalid admitted PDF digest')
    schema = 'doc_' + hashlib.sha256(json.dumps([case_id, document_id]).encode()).hexdigest()[:40]
    conn.execute('SELECT pg_advisory_xact_lock(71853409)')
    if not adopting and not exists(conn) and conn.execute("SELECT to_regclass('public.chunks')").fetchone()[0]:
        raise ValueError('adopt the existing legacy corpus before registering additional documents')
    conn.execute("""CREATE SCHEMA IF NOT EXISTS pipeline_catalog;
        CREATE TABLE IF NOT EXISTS pipeline_catalog.cases (case_id text PRIMARY KEY, name text NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_catalog.documents (
          case_id text REFERENCES pipeline_catalog.cases(case_id), document_id text,
          name text NOT NULL, schema_name text UNIQUE NOT NULL, run_path text UNIQUE NOT NULL,
          source_sha256 text NOT NULL, ready boolean NOT NULL DEFAULT false,
          PRIMARY KEY(case_id,document_id))""")
    conn.execute('INSERT INTO pipeline_catalog.cases VALUES (%s,%s) ON CONFLICT DO NOTHING', (case_id, case_name or case_id))
    old = conn.execute('SELECT name,schema_name,run_path,source_sha256 FROM pipeline_catalog.documents WHERE case_id=%s AND document_id=%s', (case_id,document_id)).fetchone()
    expected = (name, schema, str(run), digest)
    if old and old != expected: raise ValueError('document identity already belongs to a different name, run or source; use a new document ID')
    if not old:
        conn.execute('INSERT INTO pipeline_catalog.documents (case_id,document_id,name,schema_name,run_path,source_sha256) VALUES (%s,%s,%s,%s,%s,%s)', (case_id, document_id, *expected))
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
    case_name = conn.execute('SELECT name FROM pipeline_catalog.cases WHERE case_id=%s', (case_id,)).fetchone()[0]
    return dict(case_id=case_id, case_name=case_name, document_id=document_id, document_name=name,
                schema_name=schema, run_path=str(run), source_sha256=digest)


def ready(conn, document):
    bind(conn, document)
    conn.execute(CHAT_DDL)
    conn.execute('UPDATE pipeline_catalog.documents SET ready=true WHERE case_id=%s AND document_id=%s',
                 (document['case_id'], document['document_id']))


def adopt(conn, case_id, document_id, name, run, case_name=None):
    """Move a verified legacy corpus into its namespace atomically; no row edits."""
    previous = current(conn)
    try:
        return _adopt(conn, case_id, document_id, name, run, case_name)
    except Exception:
        # SET search_path rolls back with SQL; restore the Python-side identity too.
        conn._pipeline_document = previous
        raise


def _adopt(conn, case_id, document_id, name, run, case_name):
    import fingerprint
    import storage_contract as contract
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(71853409)')
        if exists(conn): raise ValueError('catalog already exists; legacy adoption is a one-time operation')
        conn.execute('SET search_path TO public, pg_catalog')
        records = contract.load(Path(run), Path(run)/'stageC')
        if not contract.valid(contract.verify_records(conn, records)):
            raise ValueError('legacy database does not match the supplied run')
        a1 = json.loads((Path(run)/'receipts/a1_intake.json').read_text())
        a2 = json.loads((Path(run)/'receipts/a2_admission.json').read_text())
        source_hashes = [a1['input']['sha256'], *(s['sha256'] for s in a2['admitted'])]
        want = set(source_hashes)
        sources = conn.execute('SELECT sha256,content FROM sources').fetchall()
        if {s[0] for s in sources} != want or any(hashlib.sha256(bytes(b)).hexdigest() != h for h,b in sources):
            raise ValueError('legacy source bytes do not match the supplied run')
        import db, embed
        identity = conn.execute('SELECT digest FROM corpus_identity WHERE singleton').fetchone()
        if identity != (contract.identity(records, source_hashes),):
            raise ValueError('legacy corpus identity does not match the supplied run')
        invalid = conn.execute('''SELECT count(*) FROM chunks WHERE embedding IS NULL OR tsv IS NULL
            OR embed_model IS DISTINCT FROM %s OR public.vector_dims(embedding) != %s
            OR public.vector_norm(embedding)=0''', (embed.name(), db.DIM)).fetchone()[0]
        if invalid: raise ValueError('legacy corpus has missing or incompatible embeddings')
        before = fingerprint.compute(conn)
        doc = register(conn, case_id, document_id, name, run, case_name, adopting=True)
        tables = TABLES + (('chat_turns',) if conn.execute("SELECT to_regclass('public.chat_turns')").fetchone()[0] else ())
        for table in tables:
            conn.execute(sql.SQL('ALTER TABLE public.{} SET SCHEMA {}').format(sql.Identifier(table), sql.Identifier(doc['schema_name'])))
        ready(conn, doc)
        after = fingerprint.compute(conn)
        if before != after: raise ValueError('corpus changed during adoption; transaction rolled back')
    return {'document': public_info(doc), 'unchanged': before == after, 'fingerprint': after}
