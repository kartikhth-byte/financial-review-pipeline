#!/usr/bin/env python3
"""Register an existing single-document corpus, or list case/document choices."""
import argparse
import json
import db
import documents

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    adopt = sub.add_parser('adopt')
    for arg in ('case-id', 'document-id', 'name', 'run'): adopt.add_argument('--'+arg, required=True)
    adopt.add_argument('--case-name')
    sub.add_parser('list')
    a = ap.parse_args()
    with db.connect(raw=True) as conn:
        if a.command == 'adopt':
            result = documents.adopt(conn, a.case_id, a.document_id, a.name, a.run, a.case_name)
        else: result = [documents.public_info(d) for d in documents.catalog(conn)]
    print(json.dumps(result, indent=2))

if __name__ == '__main__': main()
