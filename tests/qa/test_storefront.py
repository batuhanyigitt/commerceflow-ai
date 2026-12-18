import re
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")  # without Playwright this file is skipped, not the whole run stopped

from playwright.sync_api import expect, sync_playwright  # noqa: E402

from commerceflow.qa.checks import check_market  # noqa: E402
from commerceflow.qa.server import serve_storefront  # noqa: E402

pytestmark = pytest.mark.browser

STOREFRONT = Path(__file__).resolve().parents[2] / "qa" / "storefront" / "index.html"


@pytest.fixture(scope="module")
def storefront_url():
    with serve_storefront(STOREFRONT) as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright, playwright.chromium.launch() as chromium:
        yield chromium


def test_default_storefront_uses_english(browser, storefront_url):
    page = browser.new_page(locale="tr-TR")
    try:
        page.goto(storefront_url)
        expect(page.locator("html")).to_have_attribute("lang", "en-US")
        expect(page.locator("#add")).to_have_text("Add to cart")
    finally:
        page.close()


@pytest.mark.parametrize(
    ("market", "locale", "currency", "add", "checkout", "submit", "confirmation"),
    [
        ("pl", "pl-PL", "zł", "Dodaj do koszyka", "Przejdź do płatności", "Złóż zamówienie",
         "Zamówienie potwierdzone"),
        ("de", "de-DE", "€", "In den Warenkorb", "Zur Kasse", "Bestellen", "Bestellung bestätigt"),
        ("tr", "tr-TR", "₺", "Sepete ekle", "Ödemeye geç", "Sipariş ver", "Sipariş onaylandı"),
    ],
    ids=["pl", "de", "tr"],
)
def test_checkout_completes_in_market_language(
    browser, storefront_url, market, locale, currency, add, checkout, submit, confirmation,
):
    with browser.new_context(locale=locale) as context:
        page = context.new_page()
        page.goto(f"{storefront_url}/?market={market}")
        expect(page.get_by_test_id("price")).to_contain_text(re.compile(re.escape(currency)))
        page.get_by_role("button", name=add, exact=True).click()
        page.get_by_role("button", name=checkout, exact=True).click()
        page.get_by_role("button", name=submit, exact=True).click()
        expect(page.get_by_role("status")).to_have_text(confirmation)


def test_turkish_label_check_rejects_english_mutation(browser, storefront_url):
    with browser.new_context(locale="tr-TR") as context:
        page = context.new_page()
        page.goto(f"{storefront_url}/?market=tr&bug=translation")
        expect(page.get_by_role("button", name="Add to cart", exact=True)).to_be_visible()
        with pytest.raises(AssertionError):
            expect(page.get_by_role("button", name="Sepete ekle", exact=True)).to_be_visible(timeout=500)



@pytest.fixture
def checkout_page(browser, storefront_url):
    with browser.new_context(locale="tr-TR") as context:
        page = context.new_page()

        def open_checkout(bug):
            page.goto(f"{storefront_url}/?market=tr&bug={bug}")
            page.get_by_role("button", name="Sepete ekle", exact=True).click()
            page.get_by_role("button", name="Ödemeye geç", exact=True).click()
            return page

        yield open_checkout


def test_checkout_script_failure_emits_page_error(checkout_page):
    page = checkout_page("checkout")
    with page.expect_event("pageerror", timeout=3000) as error:
        page.get_by_role("button", name="Sipariş ver", exact=True).click()
    assert "Checkout script failed" in str(error.value)


def test_shipping_failure_emits_console_error(checkout_page):
    page = checkout_page("api")
    with page.expect_console_message(
        predicate=lambda message: message.type == "error" and "Shipping rates unavailable" in message.text,
        timeout=3000,
    ) as message:
        page.get_by_role("button", name="Sipariş ver", exact=True).click()
    assert message.value.type == "error"


def test_shipping_failure_returns_http_500(checkout_page):
    page = checkout_page("api")
    with page.expect_response(
        lambda response: "/api/shipping-rates" in response.url,
        timeout=3000,
    ) as response:
        page.get_by_role("button", name="Sipariş ver", exact=True).click()
    assert response.value.status == 500



@pytest.mark.parametrize(
    ("market", "bug", "expected"),
    [
        ("de", "none", set()),
        ("de", "currency", {"de:price_currency"}),
        ("tr", "translation", {"tr:add_to_cart_label"}),
        ("tr", "checkout", {"tr:checkout_completes", "tr:no_js_errors"}),
        ("tr", "api", {"tr:checkout_completes", "tr:no_console_errors", "tr:no_5xx"}),
    ],
    ids=["healthy", "wrong-currency", "wrong-translation", "javascript", "shipping-http-500"],
)
def test_qa_report_matches_injected_failure(browser, storefront_url, tmp_path, market, bug, expected):
    result = check_market(browser, storefront_url, market, bug, tmp_path)
    assert set(result["findings"]) == expected

    evidence = result["evidence"]
    if expected:
        assert set(evidence) == {"screenshot", "trace"}
        assert all((tmp_path / filename).stat().st_size > 0 for filename in evidence.values())
    else:
        assert evidence == {}
        assert list(tmp_path.iterdir()) == []
