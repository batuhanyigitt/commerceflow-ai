import pytest

from commerceflow.integrations.woo_client import WooApiError, WooClient
from commerceflow.testing import ScriptedTransport, json_response


def make_client(transport):
    return WooClient("http://shop.test/", "ck_read", "cs_read", transport, per_page=2)


def test_pagination_collects_all_orders_once():
    transport = ScriptedTransport(script=[
        json_response([{"id": 1}, {"id": 2}], headers={"X-WP-TotalPages": "3"}),
        json_response([{"id": 2}, {"id": 3}], headers={"X-WP-TotalPages": "3"}),  # id 2 shifted pages
        json_response([{"id": 4}], headers={"X-WP-TotalPages": "3"}),
    ])
    ids = [o["id"] for o in make_client(transport).iter_orders()]
    assert ids == [1, 2, 3, 4]
    assert [r.params["page"] for r in transport.requests] == [1, 2, 3]
    assert transport.requests[0].url == "http://shop.test/wp-json/wc/v3/orders"
    assert transport.requests[0].auth == ("ck_read", "cs_read")


def test_stops_on_empty_page_even_if_header_lies():
    transport = ScriptedTransport(script=[
        json_response([{"id": 1}], headers={"X-WP-TotalPages": "9"}),
        json_response([], headers={"X-WP-TotalPages": "9"}),
    ])
    assert [o["id"] for o in make_client(transport).iter_orders()] == [1]


def test_http_error_raises_with_status():
    transport = ScriptedTransport(script=[json_response({"code": "woocommerce_rest_cannot_view"}, status=401)])
    with pytest.raises(WooApiError) as exc:
        make_client(transport).get_order(5)
    assert exc.value.status == 401
