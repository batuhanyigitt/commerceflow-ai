"""Run checkout checks against the local synthetic storefront."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Response, TimeoutError, expect, sync_playwright

from commerceflow.qa.server import serve_storefront

BUG_MODES = ("none", "translation", "checkout", "api", "currency")

MARKETS = {
    "pl": ("pl-PL", "zł", "Dodaj do koszyka", "Zamówienie potwierdzone"),
    "de": ("de-DE", "€", "In den Warenkorb", "Bestellung bestätigt"),
    "tr": ("tr-TR", "₺", "Sepete ekle", "Sipariş onaylandı"),
}


def check_market(browser: Browser, base_url: str, market: str, bug: str, output: Path) -> dict[str, Any]:
    locale, currency, add_label, confirmation = MARKETS[market]
    js_errors: list[str] = []
    console_errors: list[str] = []
    server_errors: list[str] = []
    actual_price = actual_label = ""
    checkout_completed = False

    def track_response(response: Response) -> None:
        if response.status >= 500:
            server_errors.append(f"{response.status} {response.url}")

    with browser.new_context(locale=locale) as context:
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        page.set_default_timeout(3000)
        page.on("pageerror", lambda error: js_errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
        page.on("response", track_response)

        try:
            page.goto(f"{base_url}/?market={market}&bug={bug}", timeout=5000)
            actual_price = page.get_by_test_id("price").inner_text()
            actual_label = page.locator("#add").inner_text()
            page.locator("#add").click()
            page.locator("#checkout").click()
            page.locator("#place-order").click()
            expect(page.get_by_role("status")).to_have_text(confirmation, timeout=3000)
            checkout_completed = True
        except (AssertionError, TimeoutError):
            checkout_completed = False

        checks = {
            "price_currency": currency in actual_price,
            "add_to_cart_label": actual_label == add_label,
            "checkout_completes": checkout_completed,
            "no_js_errors": not js_errors,
            "no_console_errors": not console_errors,
            "no_5xx": not server_errors,
        }
        evidence = {}
        if all(checks.values()):
            context.tracing.stop()
        else:
            screenshot = output / f"{market}.png"
            trace = output / f"{market}-trace.zip"
            page.screenshot(path=screenshot, full_page=True, timeout=5000)
            context.tracing.stop(path=trace)
            evidence = {"screenshot": screenshot.name, "trace": trace.name}

    return {
        "market": market,
        "checks": checks,
        "findings": [f"{market}:{name}" for name, passed in checks.items() if not passed],
        "signals": {"javascript": js_errors, "console": console_errors, "http_5xx": server_errors},
        "evidence": evidence,
    }


def run_qa(bug: str = "none") -> int:
    if bug not in BUG_MODES:
        print(f"Geçersiz hata modu. Seçenekler: {', '.join(BUG_MODES)}")
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    output = Path("qa/results") / f"{stamp}-{bug}"
    output.mkdir(parents=True, exist_ok=False)

    with (
        serve_storefront() as base_url,
        sync_playwright() as playwright,
        playwright.chromium.launch() as browser,
    ):
        markets = [check_market(browser, base_url, market, bug, output) for market in MARKETS]

    findings = [finding for market in markets for finding in market["findings"]]
    report = output / "report.json"
    report.write_text(
        json.dumps({"bug": bug, "markets": markets, "findings": findings}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Rapor: {report}")
    print("Bulgular: " + (", ".join(findings) if findings else "yok"))
    return 1 if findings else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bug", choices=BUG_MODES, default="none")
    return run_qa(parser.parse_args().bug)


if __name__ == "__main__":
    raise SystemExit(main())
