"""The private order note that records an operator's decision in WooCommerce."""

from __future__ import annotations

from datetime import UTC

from commerceflow.store.base import ReviewRecord

NOTE_JOB = "woo_review_note"
MAX_REASON = 1000  # the decision form allows at most 1000 characters
MAX_NOTE_BYTES = 6000  # the mu-plugin refuses longer notes; ours stay far below, even in Turkish or Polish


def note_marker(review_id: int) -> str:
    """Identifies the note, so a retried job finds it instead of adding a second one."""
    return f"[CommerceFlow review #{review_id}]"


def note_dedupe_key(review_id: int) -> str:
    return f"{NOTE_JOB}:{review_id}"


def build_note(review: ReviewRecord) -> str:
    if review.status not in ("approved", "rejected") or review.decided_at is None:
        raise ValueError(f"review {review.id} has no decision yet")
    at = review.decided_at if review.decided_at.tzinfo else review.decided_at.replace(tzinfo=UTC)
    decided = at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"{note_marker(review.id)} {review.status.capitalize()} by {review.decided_by or 'unknown'} on {decided}.",
    ]
    ai_result = review.ai_result or {}
    suggestion = ai_result.get("suggested_action")
    if suggestion in ("approve", "request_info", "hold", "escalate"):
        lines.append(f"AI suggestion: {suggestion}.")
    risk = ai_result.get("risk_level")
    if risk in ("low", "medium", "high"):
        lines.append(f"AI risk level: {risk}.")
    lines.append(f"Reason: {(review.decision_reason or '').strip()[:MAX_REASON]}")
    codes = [str(flag["code"]) for flag in review.flags if flag.get("code")]
    if codes:
        lines.append(f"Rule flags: {', '.join(codes)}.")
    lines.append("Recorded by CommerceFlow. No change was made to the order.")
    note = "\n".join(lines)
    if len(note.encode()) > MAX_NOTE_BYTES:
        raise ValueError(f"review {review.id}: the note is longer than {MAX_NOTE_BYTES} bytes")
    return note
