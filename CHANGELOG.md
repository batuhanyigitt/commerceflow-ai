# Changelog

## 0.1.1

- Live support-ticket and tool-calling evaluations retry transient failures, honor provider retry delays, and record retry counts.
- Live support-ticket evaluation reports include latency percentiles, token usage, and estimated costs when pricing is configured.

- Local PostgreSQL and WooCommerce database passwords now come from the environment, with generated defaults for new setups.

## 0.1.0

- Initial release with WooCommerce webhook intake, rule-based order routing, AI-assisted review, and operator decisions recorded in an audit log.
- Added the operations dashboard, support-ticket triage, and read-only tools for orders and shipments.
- Included a local Docker demo, baseline evaluations, and storefront browser QA.
