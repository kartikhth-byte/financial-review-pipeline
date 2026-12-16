"""Persistent cost reservations shared by threads, models and restarted processes.

Writers atomically replace the complete JSONL history under a stable sidecar
lock. A crash therefore retains either the previous history or the new one;
an interrupted settlement cannot discard its preceding cost reservation.
"""
from portable_lock import fcntl
import json
import math
import os
from pathlib import Path
import tempfile


class BudgetCorruption(ValueError):
    """An existing history is ambiguous and cannot authorize more spending."""


class Budget:
    def __init__(self, path, cap):
        self.path = Path(path)
        self.cap = float(cap)
        if not math.isfinite(self.cap) or self.cap < 0:
            raise ValueError('budget cap must be finite and non-negative')

    def _read(self):
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return '', []
        except UnicodeError as error:
            raise BudgetCorruption('Budget ledger is not valid UTF-8; preserve it and reconcile reservations before retrying.') from error
        events = []
        for number, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                valid = (isinstance(event, dict)
                         and isinstance(event.get('id'), str) and bool(event['id'])
                         and type(event.get('usd')) in (int, float)
                         and math.isfinite(event['usd']) and event['usd'] >= 0
                         and event.get('state') in ('reserved', 'settled'))
                if not valid:
                    raise ValueError('invalid cost event')
            except (ValueError, OverflowError) as error:
                raise BudgetCorruption(
                    f'Budget ledger is damaged at line {number}; no spending was authorized. '
                    'Preserve the ledger and reconcile saved attempts/reservations before retrying; '
                    'do not delete the damaged line or reset the ledger.') from error
            events.append(event)
        return raw, events

    def _publish(self, text):
        # A separate lock is required: replacing the ledger changes its inode.
        # All workers using this ledger must run this writer version.
        fd, name = tempfile.mkstemp(prefix=self.path.name + '.', suffix='.tmp', dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name!='nt':
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def update(self, identifier=None, amount=0, reserve=False):
        if identifier is not None:
            if not isinstance(identifier, str) or not identifier:
                raise ValueError('budget attempt ID must be a nonempty string')
            if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
                raise ValueError('budget amount must be finite and non-negative')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_name(self.path.name + '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            raw, events = self._read()
            latest = {event['id']: event['usd'] for event in events}
            total = math.fsum(latest.values())
            if reserve and total + amount > self.cap:
                return False
            if identifier is not None:
                event = json.dumps({'id': identifier, 'usd': amount,
                                    'state': 'reserved' if reserve else 'settled'}, allow_nan=False)
                self._publish(raw + ('\n' if raw and not raw.endswith('\n') else '') + event + '\n')
            return total if identifier is None else True


class BudgetStop(RuntimeError):
    """The batch or call could not be funded safely."""


# Keep locks alive across short-lived ledger instances, but not across fork.
_owners={}
_process_id=os.getpid()


def _after_fork():
    global _process_id
    _process_id=os.getpid()
    for handle in _owners.values():handle.close()
    _owners.clear()


if hasattr(os,'register_at_fork'):
    os.register_at_fork(after_in_child=_after_fork)


class SliceLedger(Budget):
    """Check both ceilings under ONE lock, including unsettled calls."""
    limits = {'answer': ('ANSWER_BUDGET_USD', .5), 'intake': ('RUN_BUDGET_USD', 2),
              'ocr': ('OCR_BUDGET_USD', 2)}

    def __init__(self, path=None):
        configured=path or os.getenv('SLICE_LEDGER') or os.getenv('ANSWER_LEDGER')
        if not configured:
            raise BudgetStop('set SLICE_LEDGER to a dedicated ledger for this run')
        if not path and os.getenv('ANSWER_LEDGER') and Path(os.environ['ANSWER_LEDGER']).resolve()!=Path(configured).resolve():
            raise BudgetStop('ANSWER_LEDGER and SLICE_LEDGER must identify the same shared ledger')
        super().__init__(configured, min(float(os.getenv('SLICE_BUDGET_USD','0')),30)*.8)

    def _owner_path(self, identifier, pid):
        import uuid
        return self.path.parent / ('.lease-' + uuid.UUID(identifier).hex + '-' + str(int(pid)))

    def live_owner(self, item):
        """The kernel drops the owner's lock at process exit, including SIGKILL."""
        if item.get('state')!='reserved' or not item.get('owner_pid'):return False
        path=self._owner_path(item['id'],item['owner_pid'])
        try:
            with path.open('r+') as probe:
                fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except FileNotFoundError:return False
        except BlockingIOError:return True
        return False

    def unresolved_pods(self):
        latest={event['id']:event for event in self._read()[1]}
        return [v for v in latest.values() if v.get('model')=='RunPod' and v.get('termination_confirmed') is not True]

    def reconcile_absent(self,ticket):
        if ticket.get('model')!='RunPod' or self.live_owner(ticket):
            raise BudgetStop('cannot reconcile an active or unrelated reservation')
        return self.settle(ticket,ticket['usd'],termination_confirmed=True,reconciled=True,prior_state=ticket['state'],
                           cost_basis='absence confirmed, prior charge retained')

    def _transaction(self, category, scope, event=None):
        """Lock the operator's daily allowance before any individual case.

        Reserve globally first. Release unused credit only after the case write
        succeeds. A crash can strand credit but cannot authorize a second call.
        """
        from datetime import datetime, timezone
        if category!='answer':
            return self._case_transaction(category,scope,event)
        daily=float(os.getenv('DAILY_CAP_USD') or 0)
        if not math.isfinite(daily) or daily<0:raise BudgetStop('invalid daily answer limit')
        if not daily and not (event and event.get('daily_day')):
            return self._case_transaction(category,scope,event)
        day=(event or {}).get('daily_day') or datetime.now(timezone.utc).date().isoformat()
        from datetime import date
        day=date.fromisoformat(day).isoformat()
        root=Path(os.getenv('PIPELINE_OPERATOR_STATE') or Path.home()/'.local/state/financial-review')
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
        journal=Budget(root/('answers-'+day+'.jsonl'),daily)
        if self.path.resolve()==journal.path.resolve():raise BudgetStop('case ledger cannot be the daily ledger')
        with journal.path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            # A settlement may exceed the original upper bound. Persist a
            # recovery marker before publishing either half of that adjustment.
            # Even after SIGKILL another case must not reuse the difference.
            pending=journal.path.with_suffix('.pending')
            if pending.exists() and (not event or event['state']!='settled'):
                raise BudgetCorruption('daily overrun pending reconciliation')
            raw,history=journal._read()
            current={e['id']:e for e in history}
            def record():
                item={k:event[k] for k in ('id','state','usd')}
                journal._publish(raw+('\n' if raw and not raw.endswith('\n') else '')+json.dumps(item,allow_nan=False)+'\n')
            if event and event['state']=='settled':
                prior=current.get(event['id'])
                if not prior and event.get('daily_day'):raise BudgetCorruption('daily reservation missing')
                overrun=not prior or event['usd']>prior['usd']
                if overrun:
                    if pending.exists():
                        raise BudgetCorruption('daily overrun pending reconciliation')
                    Budget(pending,0)._publish(json.dumps(dict(id=event['id'],usd=event['usd']),allow_nan=False))
                out=self._case_transaction(category,scope,event)
                record()
                if overrun:pending.unlink()
                return out
            # Check the case before committing a global reservation.
            totals=self._case_transaction(category,scope)
            used=math.fsum(item['usd'] for item in current.values())
            amount=event['usd'] if event else 0
            if not math.isfinite(amount) or amount<0:raise ValueError('invalid cost')
            if used>=daily or used+amount>daily:raise BudgetStop('budget: daily answer limit')
            if not event:return totals
            event['daily_day']=day
            return self._case_transaction(category,scope,event,before_publish=record)

    def _case_transaction(self, category, scope, event=None, before_publish=None):
        from datetime import datetime, timezone
        self.path.parent.mkdir(parents=True,exist_ok=True)
        key, maximum = self.limits[category]
        configured = float(os.getenv(key,'0'))
        limit = min(configured, maximum)
        with self.path.with_name(self.path.name+'.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            raw, history = self._read()
            latest = {}
            for item in history:
                if not all(item.get(k) for k in ('scope','category','model','time','purpose')):
                    raise BudgetCorruption('incomplete slice event')
                prior=latest.get(item['id'])
                if (prior is None) != (item['state']=='reserved') or (prior and
                    ((prior['state']!='reserved' and not (item.get('reconciled') and prior.get('termination_confirmed') is False and prior['model']=='RunPod')) or prior['scope']!=item['scope'] or prior['category']!=item['category'])):
                    raise BudgetCorruption('invalid slice reservation sequence')
                latest[item['id']]=item
            # A crashed lease owner may never have reached finally. Keep new
            # charges blocked across restarts, but let in-flight calls settle.
            if not event or event['state']!='settled':
                for e in latest.values():
                    if e['model']=='RunPod' and e.get('termination_confirmed') is not True:
                        if self.live_owner(e):raise BudgetStop('OCR lease in flight, spending paused')
                        raise BudgetStop('unconfirmed pod termination, use scripts/reconcile_pod.py')
            total = math.fsum(e['usd'] for e in latest.values())
            local = math.fsum(e['usd'] for e in latest.values() if (e['category'],e['scope'])==(category,scope))
            amount = event['usd'] if event else 0
            if not math.isfinite(amount) or amount<0:
                raise ValueError('invalid cost')
            if event and event['state']=='settled':
                previous=latest.get(event['id'])
                if event.get('reconciled'):
                    if (not previous or previous['model']!='RunPod' or previous.get('termination_confirmed') is True
                            or self.live_owner(previous) or amount!=previous['usd'] or previous['state']!=event.get('prior_state')):
                        raise BudgetCorruption('invalid reconciliation')
                if not previous or (previous['state']!='reserved' and not event.get('reconciled')) or previous['scope']!=scope or previous['category']!=category:
                    raise BudgetCorruption('unknown or already settled reservation')
                if amount>previous['usd']:
                    event.update(overrun=True,reserved_usd=previous['usd'])
            else:
                if category=='answer':
                    spent=math.fsum(e['usd'] for e in latest.values() if e['category']=='answer')
                    if not math.isfinite(configured) or spent>=configured or spent+amount>configured:
                        raise BudgetStop('budget: cumulative answer limit')
                    if os.getenv('DAILY_CAP_USD'):
                        daily=float(os.environ['DAILY_CAP_USD'])
                        day=datetime.now(timezone.utc).date().isoformat()
                        today=math.fsum(e['usd'] for e in latest.values() if e['category']=='answer' and e['time'][:10]==day)
                        if not math.isfinite(daily) or daily<0 or daily and (today>=daily or today+amount>daily):
                            raise BudgetStop('budget: daily answer limit')
                if not math.isfinite(limit) or local>=limit or local+amount>limit:
                    raise BudgetStop('budget: '+category+' limit')
                if total>=self.cap or total+amount>self.cap:
                    raise BudgetStop('budget: slice 80% stop')
            if event:
                event.update(time=datetime.now(timezone.utc).isoformat(),category=category,scope=scope)
                if before_publish:before_publish()
                self._publish(raw+('\n' if raw and not raw.endswith('\n') else '')+json.dumps(event,allow_nan=False)+'\n')
                return event
            return total,local

    def preflight(self,category,scope):
        return self._transaction(category,scope)

    def reserve(self,category,scope,upper,model,purpose,**details):
        import uuid
        identifier=uuid.uuid4().hex
        if model=='RunPod':
            details['owner_pid']=os.getpid()
            self.path.parent.mkdir(parents=True,exist_ok=True)
            stream=self._owner_path(identifier,_process_id).open('x')
            fcntl.flock(stream,fcntl.LOCK_EX)
            _owners[identifier]=stream
        try:
            return self._transaction(category,scope,dict(details,id=identifier,model=model,
                purpose=purpose,state='reserved',usd=upper))
        except BaseException:
            self._release_owner(identifier)
            raise

    @staticmethod
    def _release_owner(identifier):
        owner=_owners.pop(identifier,None)
        if owner:
            owner.close()
            Path(owner.name).unlink(missing_ok=True)

    def settle(self,ticket,actual,**details):
        try:
            return self._transaction(ticket['category'],ticket['scope'],dict(ticket,**dict(details,state='settled',usd=actual)))
        finally:
            self._release_owner(ticket['id'])

    def error(self,ticket,error,status):
        # Unknown delivery is charged at the reservation, never assumed free.
        known = status in (400,401,403,404,422,429)
        return self.settle(ticket,0 if known else ticket['usd'],error=error,http_status=status,
                           cost_basis='rejected' if known else 'upper bound: delivery unknown')
