#!/usr/bin/env python3
"""Submit local PDFs to the same batch queue used by the UI, always at $0."""
import argparse
import json
from pathlib import Path
from upload_jobs import Jobs,public_job

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root',required=True);ap.add_argument('--case-id',required=True);ap.add_argument('--case-name')
    ap.add_argument('pdfs',nargs='+');args=ap.parse_args()
    paths=[Path(p).resolve() for p in args.pdfs]
    jobs=Jobs(args.root)
    job=jobs.create(args.case_id,[{'name':p.name,'size':p.stat().st_size} for p in paths],args.case_name)
    for index,path in enumerate(paths):
        with path.open('rb') as stream:jobs.receive(job['id'],index,stream,path.stat().st_size)
    job=jobs.submit(job['id']);jobs.launch(job['id']);print(json.dumps(public_job(job),indent=2))

if __name__=='__main__':main()
