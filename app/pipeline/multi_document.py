"""Read-only federation of explicitly selected documents from one case.

Temporary UNION ALL views qualify source IDs without copying or editing stored
records. They live only on this connection and never expose unselected schemas.
"""
import hashlib
import json
from psycopg import sql
import documents

VIEWS = ('cells', 'chunks', 'messages', 'pages')


def selected(conn):
    return getattr(conn, '_pipeline_documents', ()) or (() if documents.current(conn) is None else (documents.current(conn),))


def many(conn):
    return len(selected(conn)) > 1


def ref(doc, local_id):
    return f"{doc['case_id']}/{doc['document_id']}::{local_id}"


def split(source_id):
    if '::' not in str(source_id): return None, None, source_id
    prefix, local_id = source_id.split('::', 1)
    parts = prefix.split('/')
    if len(parts) != 2 or not local_id: raise ValueError('invalid qualified source ID')
    return documents.identifier(parts[0]), documents.identifier(parts[1]), local_id


def source_document(conn, source_id):
    case, document_id, _ = split(source_id)
    choices = [d for d in selected(conn) if d['case_id'] == case and d['document_id'] == document_id]
    if len(choices) != 1: raise ValueError('source is not in the selected documents')
    return choices[0]


def resolve(conn, case_id, document_ids):
    if not case_id or not isinstance(document_ids, (list, tuple)) or not 1 <= len(document_ids) <= 20:
        raise documents.SelectionRequired('Select one case and between 1 and 20 documents.')
    for document_id in document_ids: documents.identifier(document_id)
    if len(set(document_ids)) != len(document_ids): raise ValueError('duplicate document selection')
    return tuple(documents.resolve(conn, case_id, d) for d in sorted(document_ids))


def scope_key(conn):
    return hashlib.sha256(json.dumps([(d['case_id'], d['document_id']) for d in selected(conn)]).encode()).hexdigest()


def clear(conn):
    if getattr(conn, '_pipeline_documents', None):
        for table in VIEWS:
            conn.execute(sql.SQL('DROP VIEW IF EXISTS pg_temp.{}').format(sql.Identifier(table)))
        conn._pipeline_documents = ()


def bind(conn, docs):
    if len({d['case_id'] for d in docs}) != 1: raise ValueError('cross-case selection is not allowed')
    docs = resolve(conn, docs[0]['case_id'] if docs else None, [d['document_id'] for d in docs])
    if len(docs) == 1:
        documents.bind(conn, docs[0]); return
    previous = selected(conn)
    previous_doc = documents.current(conn)
    try:
        with conn.transaction():
            for doc in docs:
                for table in documents.TABLES:
                    if conn.execute('SELECT to_regclass(%s)',(doc['schema_name']+'.'+table,)).fetchone()[0] is None:
                        raise ValueError('document storage is incomplete: '+doc['document_id'])
            clear(conn)
            for table in VIEWS:
                branches=[]
                for doc in docs:
                    prefix=ref(doc,'')
                    columns=[r[0] for r in conn.execute('SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum',
                                                       (doc['schema_name']+'.'+table,))]
                    expressions=[]
                    for col in columns:
                        value=sql.Identifier('d',col)
                        if col in ('cell_id','chunk_id','msg_key','table_id'):
                            value=sql.SQL('{} || {}').format(sql.Literal(prefix),value)
                        elif table=='chunks' and col=='source_units':
                            value=sql.SQL("(SELECT coalesce(jsonb_agg({} || u.value ORDER BY u.n),'[]'::jsonb) FROM jsonb_array_elements_text(d.source_units) WITH ORDINALITY u(value,n))").format(sql.Literal(prefix))
                        elif table=='chunks' and col=='metadata':
                            value=sql.SQL("coalesce(d.metadata,'{{}}'::jsonb) || jsonb_build_object('document',{}::jsonb,'previous_chunk_id',{} || (d.metadata->>'previous_chunk_id'),'next_chunk_id',{} || (d.metadata->>'next_chunk_id'))").format(
                                sql.Literal(json.dumps(documents.public_info(doc))),sql.Literal(prefix),sql.Literal(prefix))
                        expressions.append(sql.SQL('{} AS {}').format(value,sql.Identifier(col)))
                    expressions.append(sql.SQL('{}::text AS _document_id').format(sql.Literal(doc['document_id'])))
                    branches.append(sql.SQL('SELECT {} FROM {}.{} d').format(sql.SQL(',').join(expressions),sql.Identifier(doc['schema_name']),sql.Identifier(table)))
                conn.execute(sql.SQL('CREATE TEMP VIEW {} AS {}').format(sql.Identifier(table),sql.SQL(' UNION ALL ').join(branches)))
            conn.execute('SET search_path TO pg_temp, pg_catalog')
            conn.execute('''CREATE TABLE IF NOT EXISTS pipeline_catalog.multi_chat_turns (
                scope_key text NOT NULL, request_id text NOT NULL, session_id text NOT NULL, turn_no int NOT NULL,
                question text NOT NULL, status text, record jsonb, corpus_fp text, context_used jsonb,
                created_at timestamptz DEFAULT now(), PRIMARY KEY(scope_key,request_id))''')
        conn._pipeline_documents=docs
        conn._pipeline_document=None
    except Exception:
        conn._pipeline_documents=previous if len(previous)>1 else ()
        conn._pipeline_document=previous_doc
        raise


def filter_document(conn, document_id, *, required=False):
    """Return a SQL filter only after checking membership in the selected set."""
    docs=selected(conn)
    if many(conn):
        if document_id is None:
            if required: raise documents.SelectionRequired('Specify document_id when reading a page or email thread across multiple reports.')
            return '',[]
        if document_id not in {d['document_id'] for d in docs}: raise ValueError('document is outside the selected set')
        return ' AND _document_id=%s',[document_id]
    if document_id is not None and (not docs or document_id!=docs[0]['document_id']):
        raise ValueError('document is outside the selected set')
    return '',[]


def fingerprint(conn):
    import fingerprint as fp
    result={}
    for doc in selected(conn):
        # An independent connection avoids rebinding the active UNION views.
        import db
        with db.connect(raw=True) as source:
            documents.bind(source,doc)
            result[doc['document_id']]=fp.compute(source)
    return result
