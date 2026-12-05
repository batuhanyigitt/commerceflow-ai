"""Webhook -> rules -> review -> AI suggestion in the background, end to end on the in-memory store."""

import copy
import itertools
import json
from datetime import UTC, datetime, timedelta

import pytest

from commerceflow.jobs.worker import Worker, run_until_idle
from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMRefusal, LLMTransientError
from commerceflow.llm.fake import FakeProvider
from commerceflow.llm.redact import PIILeakError
from commerceflow.pipeline import build_handlers, ingest_woocommerce_webhook, request_ai_review, run_ai_review
from commerceflow.review.service import ReviewService
from commerceflow.security.webhook import sign
from commerceflow.store.memory import InMemoryStore

SECRET = "s"
GOOD = {
    "risk_level": "high", "suggested_action": "hold", "customer_note_assessment": "none",
    "reasons": ["High value order shipped to a different country than billing."],
    "evidence": [{"field": "total", "observation": "above the threshold"},
                 {"field": "rule_flags[0].code", "observation": "flagged by the rules"}],
}


def deliver(store, payload):
    body = json.dumps(payload).encode()
    ingest_woocommerce_webhook(store, SECRET, body, {
        "X-WC-Webhook-Topic": "order.updated", "X-WC-Webhook-Signature": sign(body, SECRET)})


def drain(store, provider=None):
    """Run the worker with a clock that jumps 10 minutes per tick, so a retry is always due."""
    ticks = itertools.count()
    start = datetime.now(UTC)
    clock = lambda: start + timedelta(minutes=10 * next(ticks))  # noqa: E731
    return run_until_idle(Worker(store, build_handlers(store, provider=provider), worker_id="t", clock=clock))


def answering(*answers):
    queue = list(answers)
    return FakeProvider(lambda s, u, n: queue.pop(0) if len(queue) > 1 else queue[0])


def test_flagged_order_gets_an_ai_suggestion(order_payloads):
    store, provider = InMemoryStore(), answering(GOOD)
    deliver(store, order_payloads[1026])
    outcomes = drain(store, provider)
    assert [(o.kind, o.outcome) for o in outcomes] == [("process_order", "succeeded"), ("ai_review", "succeeded")]
    review = store.list_reviews("pending")[0]
    assert review.ai_status == "done"
    assert review.ai_result["suggested_action"] == "hold"
    assert review.ai_result["prompt_version"] == "risk-review-v1"
    assert (review.ai_result["provider"], review.ai_result["model"]) == ("fake", "fake-1")


def test_clean_order_never_calls_the_model(order_payloads):
    store, provider = InMemoryStore(), answering(GOOD)
    deliver(store, order_payloads[1001])
    assert [o.kind for o in drain(store, provider)] == ["process_order"]
    assert provider.calls == []


def test_without_a_provider_no_ai_job_is_queued(order_payloads):
    store = InMemoryStore()
    deliver(store, order_payloads[1026])
    assert [o.kind for o in drain(store)] == ["process_order"]  # and nothing dead-lettered
    assert store.list_reviews()[0].ai_status == "not_requested"


def test_rate_limit_is_retried_by_the_worker(order_payloads):
    store = InMemoryStore()
    deliver(store, order_payloads[1026])
    outcomes = drain(store, answering(LLMTransientError("HTTP 429", retry_after=1), GOOD))
    assert [o.outcome for o in outcomes if o.kind == "ai_review"] == ["retry", "succeeded"]
    assert store.list_reviews()[0].ai_status == "done"


@pytest.mark.parametrize("failure", [LLMRefusal("no"), LLMInvalidOutput("bad shape"), PIILeakError("pii")])
def test_a_bad_answer_for_one_order_goes_to_a_human_without_an_alarm(order_payloads, failure):
    store = InMemoryStore()
    deliver(store, order_payloads[1026])
    outcomes = drain(store, answering(failure))
    assert [o.outcome for o in outcomes] == ["succeeded", "succeeded"]  # no dead-letter
    review = store.list_reviews("pending")[0]
    assert review.ai_status == "failed" and type(failure).__name__ in review.ai_error


def test_an_account_problem_is_dead_lettered_and_explained_on_the_review(order_payloads):
    store = InMemoryStore()
    deliver(store, order_payloads[1026])
    no_credit = LLMError("HTTP 400: Your credit balance is too low")
    outcomes = drain(store, answering(no_credit))
    assert [(o.kind, o.outcome) for o in outcomes] == [("process_order", "succeeded"), ("ai_review", "dead")]
    review = store.list_reviews("pending")[0]
    assert review.ai_status == "failed" and "credit balance" in review.ai_error


def test_running_the_ai_job_twice_calls_the_model_once(order_payloads):
    store, provider = InMemoryStore(), answering(GOOD)
    deliver(store, order_payloads[1026])
    drain(store, provider)
    review_id = store.list_reviews()[0].id
    assert run_ai_review(store, ReviewService(provider), review_id) == "done"
    assert len(provider.calls) == 1


def test_a_new_event_with_the_same_flags_does_not_ask_again(order_payloads):
    store, provider = InMemoryStore(), answering(GOOD)
    deliver(store, order_payloads[1026])
    drain(store, provider)
    changed = copy.deepcopy(order_payloads[1026])
    changed["date_modified_gmt"] = "2026-12-24T10:00:00"  # a newer event, same facts for the rules
    deliver(store, changed)
    assert [o.kind for o in drain(store, provider)] == ["process_order"]
    assert len(provider.calls) == 1


def test_changed_flags_get_a_fresh_suggestion(order_payloads):
    store, provider = InMemoryStore(), answering(GOOD)
    deliver(store, order_payloads[1026])
    drain(store, provider)
    changed = copy.deepcopy(order_payloads[1026])
    changed["date_modified_gmt"] = "2026-12-24T10:00:00"
    changed["shipping"]["country"] = changed["billing"]["country"]  # the country mismatch is gone
    deliver(store, changed)
    assert [o.kind for o in drain(store, provider)] == ["process_order", "ai_review"]
    assert len(provider.calls) == 2
    review = store.list_reviews("pending")[0]
    assert [f["code"] for f in review.flags] == ["HIGH_VALUE"] and review.ai_status == "done"


def test_backfill_only_asks_where_there_is_no_suggestion(order_payloads):
    store = InMemoryStore()
    deliver(store, order_payloads[1026])
    drain(store)                                           # rules only: the review has no suggestion
    review_id = store.list_reviews()[0].id
    assert request_ai_review(store, review_id) is True     # queued
    assert request_ai_review(store, review_id) is False    # already queued: no second job
    drain(store, answering(LLMInvalidOutput("bad shape")))
    assert store.get_review(review_id).ai_status == "failed"
    assert request_ai_review(store, review_id) is False                    # failed stays failed...
    assert request_ai_review(store, review_id, retry_failed=True) is True  # ...unless asked
