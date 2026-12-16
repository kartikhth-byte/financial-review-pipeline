"""Postgres access. Uses pgvector when the extension exists (RunPod); otherwise a SQL shim with the same
operator name (<=>) over real[] so the identical queries run in a dev sandbox without pgvector."""
import os, psycopg
DSN = os.environ.get("PIPELINE_DSN", "host=/tmp/pg port=5433 user=postgres dbname=postgres")
if os.getenv('EMBED_DIM') == 'auto':
    from embed import DIM
else:
    DIM = int(os.environ.get('EMBED_DIM','384'))
def connect(*, raw=False):
    conn = psycopg.connect(DSN, autocommit=True)
    if not raw:
        import documents
        try:
            if os.environ.get('PIPELINE_DOCUMENT_IDS'):
                import multi_document, json
                multi_document.bind(conn, multi_document.resolve(conn, os.environ.get('PIPELINE_CASE_ID'), json.loads(os.environ['PIPELINE_DOCUMENT_IDS'])))
            else:
                doc = documents.resolve(conn, os.environ.get('PIPELINE_CASE_ID'), os.environ.get('PIPELINE_DOCUMENT_ID'))
                if doc: documents.bind(conn, doc)
        except Exception:
            conn.close()
            raise
    return conn
def has_pgvector(conn):
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        return conn.execute("SELECT extnamespace='public'::regnamespace FROM pg_extension WHERE extname='vector'").fetchone()[0]
    except Exception:
        return False
SHIM = """
CREATE OR REPLACE FUNCTION cosdist(a real[], b real[]) RETURNS double precision AS $$
  SELECT 1 - (SELECT sum(x*y) FROM unnest(a, b) AS t(x, y)) /
         NULLIF(sqrt((SELECT sum(x*x) FROM unnest(a) x)) * sqrt((SELECT sum(y*y) FROM unnest(b) y)), 0)
$$ LANGUAGE sql IMMUTABLE;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_operator WHERE oprname = '<=>' AND oprleft = 'real[]'::regtype) THEN
    CREATE OPERATOR <=> (LEFTARG = real[], RIGHTARG = real[], FUNCTION = cosdist);
  END IF; END $$;
"""
def vtype(conn):
    return f"{vector_prefix(conn)}vector({DIM})" if has_pgvector(conn) else "real[]"
def vcast(conn):
    return f"::{vector_prefix(conn)}vector" if has_pgvector(conn) else "::real[]"

def vector_prefix(conn):
    return 'public.' if getattr(conn, '_pipeline_document', None) or getattr(conn, '_pipeline_documents', None) else ''

def distance_operator(conn):
    return 'OPERATOR(public.<=>)' if vector_prefix(conn) else '<=>'
