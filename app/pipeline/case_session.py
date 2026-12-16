"""Each registered request owns its selection, ledger path and DB connection."""

from contextlib import contextmanager
from pathlib import Path
import json

import documents
import multi_document as multi
from select_run import ledger_for


@contextmanager
def selected_request(query, launch_run, launch_ledger):
    cases = query.get("case_id") or [None]
    if len(cases) != 1:
        raise ValueError("Select one case")
    ids = query.get("document_id") or []
    import db

    with db.connect(raw=True) as connection:
        if len(ids) > 1:
            docs = multi.resolve(connection, cases[0], ids)
            multi.bind(connection, docs)
            doc = docs[0]
        else:
            doc = documents.resolve(connection, cases[0], (ids or [None])[0])
            if doc:
                documents.bind(connection, doc)
        if doc is None:
            yield None, None  # legacy installation without a case catalog
            return
        # Sibling documents (including an adopted legacy report) share the
        # case's launch ledger. Changing document order cannot buy more credit.
        runs = [
            Path(item["run_path"]).resolve()
            for item in documents.catalog(connection)
            if item["case_id"] == doc["case_id"]
        ]
        if Path(launch_run).resolve() in runs and launch_ledger:
            ledger = Path(launch_ledger)
        else:
            ledger = ledger_for(min(runs), launch_run, None)
        yield connection, ledger


@contextmanager
def turn_lock(connection, session, request):
    """Serialize competing resumptions and replays, never independent sessions."""
    scope = multi.scope_key(connection)
    keys = [
        json.dumps([scope, name, value]) for name, value in [("request", request), ("session", session)]
    ]
    held = []
    try:
        for key in sorted(keys):
            connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [key])
            held.append(key)
        yield
    finally:
        for key in reversed(held):
            connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])
