"""Read a supervised trial aggregate or pre-register the SHA-256 values of independent cases."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import db
from conversation.shadow_report import freeze, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--freeze', type=Path, help='One original email SHA-256 per line, before first intake')
    args = parser.parse_args()
    if not os.getenv('PIPELINE_DSN'):
        parser.error('Set the dedicated trial database.')
    try:
        with db.connect(raw=True) as conn:
            root = args.root.resolve()
            if args.freeze:
                result = dict(cohort_digest=freeze(conn, root, args.freeze.read_text().splitlines()))
            else:
                result = read(conn, root)
        print(json.dumps(result, indent=2, allow_nan=False))
    except Exception:
        sys.exit('Cannot report or enroll. Check the dedicated database, cohort, root and review integrity.')


if __name__ == '__main__':
    main()
