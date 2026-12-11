"""Postgres access. Uses pgvector when the extension exists (RunPod); otherwise a SQL shim with the same
operator name (<=>) over real[] so the identical queries run in a dev sandbox without pgvector."""
import os, psycopg
DSN = os.environ.get("PIPELINE_DSN", "host=/tmp/pg port=5433 user=postgres dbname=postgres")
DIM = int(os.environ.get("EMBED_DIM", "384"))
def connect():
    return psycopg.connect(DSN, autocommit=True)
def has_pgvector(conn):
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector"); return True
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
    return f"vector({DIM})" if has_pgvector(conn) else "real[]"
def vcast(conn):
    return "::vector" if has_pgvector(conn) else "::real[]"
