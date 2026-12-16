"""Synchronous LangChain accounting and a portable, content-free trace."""

from langchain_core.callbacks import BaseCallbackHandler


class BudgetCallback(BaseCallbackHandler):
    # A missing reservation must abort the model call, never degrade to a warning.
    raise_error = True
    run_inline = True

    def __init__(self, ledger):
        self.ledger = ledger

    def on_custom_event(self, name, data, *, run_id, **kwargs):
        # Called directly by Models. Never broadcast budget events, prompts or
        # ledger contents to ambient callback handlers.
        if name == "reserve":
            return self.ledger.reserve(**data)
        if name == "settle":
            return self.ledger.settle(**data)
        if name == "error":
            return self.ledger.error(**data)
        raise ValueError("Unknown accounting event")


def timeline(record):
    """Chrome Trace Event format. Relative step durations, never wall-clock chronology."""
    events = []
    clock = 0
    for step in record["steps_log"]:
        duration = max(0, int(1e6 * (step.get("seconds") or 0)))
        calls = step.get("calls") or []
        args = dict(
            step=step["number"],
            sources=len(step.get("source_ids", [])),
            claims=len(step.get("claims", [])),
            calls=len(calls),
            tokens=sum((c.get("input_tokens") or 0) + (c.get("output_tokens") or 0) for c in calls),
            usd=sum(c.get("usd", 0) for c in calls),
        )
        events.append(
            dict(
                name=step.get("tool") or step.get("node") or "step",
                cat="answer",
                ph="X",
                pid=1,
                tid=1,
                ts=clock,
                dur=duration,
                args=args,
            )
        )
        clock += duration
    return dict(
        traceEvents=events,
        displayTimeUnit="ms",
        metadata=dict(time_basis="step order and accumulated recorded durations"),
    )
