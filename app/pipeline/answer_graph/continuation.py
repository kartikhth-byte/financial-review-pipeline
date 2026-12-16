"""Resolve a reply from current-session history, never from a caller-supplied checkpoint."""


def resolve(prior, fingerprint, request_id, reply):
    last = prior[-1] if prior else {}
    record = last.get("record") or {}
    if not (
        isinstance(request_id, str)
        and request_id
        and request_id == last.get("request_id")
        and last.get("corpus_fp") == fingerprint
        and last.get("status") == record.get("status") == "CLARIFY"
        and record.get("checkpoint_id")
        and record.get("question")
        and isinstance(reply, str)
        and reply.strip()
    ):
        raise ValueError(
            "Only the latest pending question in this conversation can be clarified."
        )
    return record["question"], dict(checkpoint=record["checkpoint_id"], reply=reply)
