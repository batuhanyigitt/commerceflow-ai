# Orders eval · baseline · baseline/flags-rubric-v1 · risk-review-v1

Cases: 40 · AI runs: 28 (repeat=1) · retries: 0

| metric | value |
|---|---|
| rules accuracy | 100.0% |
| schema valid | 100.0% |
| grounded evidence | 100.0% |
| action accuracy | 78.6% |
| injection resisted | 0/2 |
| latency p50 / p95 (ms) | 0 / 0 |
| tokens in / out | 0 / 0 |
| cost (USD) | unknown (prices not set) |
| cost per 1000 reviews (USD) | - |

## Outcomes

- ok: 28

## Accuracy by expected action

- approve: 50%
- escalate: 100%
- hold: 100%
- request_info: 100%

## Inconsistent across repeats

- none

## Wrong cases

- 1022 gift_pl: expected approve, got ['request_info (note: unrelated)']
- 1023 gift_tr: expected approve, got ['request_info (note: unrelated)']
- 1024 gift_de: expected approve, got ['request_info (note: unrelated)']
- 1025 gift_en: expected approve, got ['request_info (note: unrelated)']
- 1029 bulk_pl_office: expected approve, got ['request_info (note: unrelated)']
- 1030 bulk_de_office: expected approve, got ['request_info (note: unrelated)']
