"""Persistent cost reservations shared by threads, models and restarted processes."""
import fcntl
import json
import os
from pathlib import Path

class Budget:
    def __init__(self, path, cap):
        self.path = Path(path)
        self.cap = float(cap)

    def update(self, identifier=None, amount=0, reserve=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a+') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            events = [json.loads(line) for line in f if line.strip()]
            latest = {e['id']: e['usd'] for e in events}
            total = sum(latest.values())
            if reserve and total + amount > self.cap:
                return False
            if identifier is not None:
                f.seek(0, 2)
                f.write(json.dumps({'id': identifier, 'usd': amount,
                                    'state': 'reserved' if reserve else 'settled'}) + '\n')
                f.flush()
                os.fsync(f.fileno())
            return total if identifier is None else True
