#!/usr/bin/env python3
"""Parser tests for Walmart and Micro Center. No network and no webhook."""

import json
import unittest

import ps5_stock


def _pro():
    return ps5_stock.WALMART_PRODUCTS[0]


def _slim():
    return ps5_stock.WALMART_PRODUCTS[1]


def _mc(sku):
    return next(meta for meta in ps5_stock.MICROCENTER_PRODUCTS if meta["sku"] == sku)


def _next(product):
    data = {"props": {"pageProps": {"initialData": {"data": {"product": product}}}}}
    return '<script id="__NEXT_DATA__" type="application/json">%s</script>' % json.dumps(data)


class WalmartParseTest(unittest.TestCase):
    def test_robot_page_is_unknown(self):
        row = ps5_stock.parse_walmart("<html><title>Robot or human?</title></html>", _pro())
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "blocked")

    def test_walmart_shipping_at_list_is_in_stock(self):
        html = _next(
            {
                "sellerDisplayName": "Walmart.com",
                "sellerType": "INTERNAL",
                "sellerId": ps5_stock.WALMART_SELLER_ID,
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 899.99}},
                "fulfillmentOptions": [
                    {"type": "SHIPPING", "availabilityStatus": "IN_STOCK", "availableQuantity": 2}
                ],
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertTrue(row["in_stock"])
        self.assertEqual(row["price"], 899.99)
        self.assertEqual(row["source_key"], "walmart")

    def test_five_dollars_over_list_still_counts(self):
        html = _next(
            {
                "sellerName": "Walmart.com",
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 904.99}},
                "fulfillmentOptions": [{"type": "PICKUP", "availabilityStatus": "IN_STOCK"}],
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertTrue(row["in_stock"])

    def test_more_than_five_dollars_over_does_not_count(self):
        html = _next(
            {
                "sellerName": "Walmart.com",
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 905.00}},
                "fulfillmentOptions": [{"type": "SHIPPING", "availabilityStatus": "IN_STOCK"}],
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertFalse(row["in_stock"])

    def test_marketplace_seller_is_not_in_stock(self):
        html = _next(
            {
                "sellerDisplayName": "Entrotek",
                "sellerType": "EXTERNAL",
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 899.99}},
                "fulfillmentOptions": [{"type": "SHIPPING", "availabilityStatus": "IN_STOCK", "availableQuantity": 4}],
            }
        )
        row = ps5_stock.parse_walmart(html, _slim())
        self.assertFalse(row["in_stock"])
        self.assertEqual(row["note"], "not_walmart")

    def test_out_of_stock_walmart_is_false(self):
        html = _next(
            {
                "sellerName": "Walmart.com",
                "availabilityStatus": "OUT_OF_STOCK",
                "priceInfo": {"currentPrice": {"price": 649.00}},
                "fulfillmentOptions": [
                    {"type": "SHIPPING", "availabilityStatus": "OUT_OF_STOCK"},
                    {"type": "PICKUP", "availabilityStatus": "NOT_AVAILABLE"},
                ],
            }
        )
        row = ps5_stock.parse_walmart(html, _slim())
        self.assertFalse(row["in_stock"])

    def test_missing_seller_is_unknown(self):
        html = _next(
            {
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 899.99}},
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertIsNone(row["in_stock"])

    def test_missing_price_is_unknown(self):
        html = _next(
            {
                "sellerName": "Walmart.com",
                "availabilityStatus": "IN_STOCK",
                "fulfillmentOptions": [{"type": "SHIPPING", "availabilityStatus": "IN_STOCK"}],
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertIsNone(row["in_stock"])

    def test_open_box_condition_is_not_in_stock(self):
        html = _next(
            {
                "sellerName": "Walmart.com",
                "condition": "Open-Box",
                "availabilityStatus": "IN_STOCK",
                "priceInfo": {"currentPrice": {"price": 799.99}},
                "fulfillmentOptions": [{"type": "SHIPPING", "availabilityStatus": "IN_STOCK"}],
            }
        )
        row = ps5_stock.parse_walmart(html, _pro())
        self.assertFalse(row["in_stock"])
        self.assertEqual(row["note"], "not_new")

    def test_json_ld_walmart_offer(self):
        offer = {
            "@type": "Offer",
            "price": "649.00",
            "availability": "https://schema.org/InStock",
            "itemCondition": "https://schema.org/NewCondition",
            "seller": {"@type": "Organization", "name": "Walmart.com"},
        }
        html = '<script type="application/ld+json">%s</script>' % json.dumps(offer)
        row = ps5_stock.parse_walmart(html, _slim())
        self.assertTrue(row["in_stock"])
        self.assertEqual(row["price"], 649.00)

    def test_unknown_does_not_alert(self):
        state = {"version": 1, "products": {}}
        row = ps5_stock.blank_row(_pro(), in_stock=None, note="blocked")
        ps5_stock.apply_alerts(state, [row], "2026-12-07T00:00:00+00:00", False)
        self.assertFalse(row["would_notify"])
        self.assertIsNot(state["products"][ps5_stock.state_key(row)]["in_stock"], True)


class MicroCenterParseTest(unittest.TestCase):
    def test_zero_new_at_austin_is_out(self):
        html = (
            '<html><meta itemprop="price" content="899.99">'
            "<span>0</span> NEW IN STOCK at Austin Store</html>"
        )
        row = ps5_stock.parse_microcenter(html, _mc("995068"))
        self.assertFalse(row["in_stock"])
        self.assertEqual(row["listing"], "995068")

    def test_sold_out_at_austin_is_out(self):
        html = '<html><meta itemprop="price" content="649.99">SOLD OUT at Austin Store</html>'
        row = ps5_stock.parse_microcenter(html, _mc("995076"))
        self.assertFalse(row["in_stock"])

    def test_new_count_at_list_is_in_stock(self):
        html = (
            '<html><meta itemprop="price" content="649.99">'
            "3 NEW IN STOCK at Austin Store. 1 OPEN BOX also here.</html>"
        )
        row = ps5_stock.parse_microcenter(html, _mc("995076"))
        self.assertTrue(row["in_stock"])
        self.assertEqual(row["price"], 649.99)

    def test_twenty_five_plus_counts(self):
        html = '<html><meta itemprop="price" content="899.99">25+ NEW IN STOCK at Austin Store</html>'
        row = ps5_stock.parse_microcenter(html, _mc("775361"))
        self.assertTrue(row["in_stock"])

    def test_other_store_is_unknown(self):
        html = '<html><meta itemprop="price" content="899.99">4 NEW IN STOCK at Rockville Store</html>'
        row = ps5_stock.parse_microcenter(html, _mc("995068"))
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "wrong_store")

    def test_open_box_only_is_not_a_new_hit(self):
        html = '<html><meta itemprop="price" content="799.99">2 OPEN BOX IN STOCK at Austin Store</html>'
        row = ps5_stock.parse_microcenter(html, _mc("775361"))
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "unreadable")

    def test_price_over_list_is_not_in_stock(self):
        html = '<html><meta itemprop="price" content="910.00">2 NEW IN STOCK at Austin Store</html>'
        row = ps5_stock.parse_microcenter(html, _mc("995068"))
        self.assertFalse(row["in_stock"])

    def test_missing_price_on_a_positive_count_is_unknown(self):
        html = "<html>2 NEW IN STOCK at Austin Store</html>"
        row = ps5_stock.parse_microcenter(html, _mc("995068"))
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "price_missing")

    def test_cloudflare_is_unknown(self):
        html = "<html><title>Attention Required! | Cloudflare</title></html>"
        row = ps5_stock.parse_microcenter(html, _mc("995076"))
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "blocked")

    def test_listings_do_not_share_alert_state(self):
        a = ps5_stock.blank_row(_mc("995068"), in_stock=True, confirmed=True, price=899.99)
        b = ps5_stock.blank_row(_mc("775361"), in_stock=True, confirmed=True, price=899.99)
        self.assertNotEqual(ps5_stock.state_key(a), ps5_stock.state_key(b))

    def test_recheck_keeps_each_listing(self):
        first = [
            ps5_stock.blank_row(_mc("995068"), in_stock=True, price=899.99, ok=True),
            ps5_stock.blank_row(_mc("775361"), in_stock=True, price=899.99, ok=True),
        ]
        second = [
            ps5_stock.blank_row(_mc("995068"), in_stock=True, price=899.99, ok=True),
            ps5_stock.blank_row(_mc("775361"), in_stock=False, price=899.99, ok=True),
        ]
        original = ps5_stock.RECHECK_PAUSE
        ps5_stock.RECHECK_PAUSE = 0
        ps5_stock.CHECKERS["microcenter"] = lambda: second
        try:
            out = ps5_stock.confirm_hits(first)
        finally:
            ps5_stock.RECHECK_PAUSE = original
            ps5_stock.CHECKERS["microcenter"] = ps5_stock.check_microcenter
        by_listing = {row["listing"]: row for row in out}
        self.assertTrue(by_listing["995068"]["in_stock"])
        self.assertTrue(by_listing["995068"]["confirmed"])
        self.assertFalse(by_listing["775361"]["in_stock"])


class BestBuyStoreParseTest(unittest.TestCase):
    def _payload(self, stores, price=899.99, seller="Best Buy"):
        return {
            "sku": "6601524",
            "price": {"currentPrice": price},
            "sellerName": seller,
            "stores": stores,
        }

    def _by_store(self, rows):
        return {row["listing"].split(":")[1]: row for row in rows}

    def test_pickup_at_list_is_in_stock_for_that_store_only(self):
        data = self._payload(
            [
                {
                    "storeId": "1153",
                    "condition": "new",
                    "pickup": {"available": True},
                    "inStore": {"available": False},
                }
            ]
        )
        rows = ps5_stock.parse_bestbuy_stores(data, ps5_stock.BESTBUY_PRODUCTS[0])
        by_store = self._by_store(rows)
        self.assertEqual(len(rows), len(ps5_stock.BESTBUY_STORES))
        self.assertTrue(by_store["1153"]["in_stock"])
        self.assertEqual(by_store["1153"]["retailer"], "Best Buy Mueller Airport")
        self.assertIsNone(by_store["204"]["in_stock"])
        self.assertEqual(by_store["204"]["note"], "store_missing")

    def test_instore_counts_and_open_box_does_not(self):
        data = self._payload(
            [
                {
                    "storeId": "204",
                    "pickup": {"available": False},
                    "inStore": {"available": False},
                    "openBox": {"available": True, "currentPrice": 749.99, "quantity": 2},
                },
                {
                    "storeId": "178",
                    "inStore": {"available": True},
                    "pickup": {"available": False},
                    "condition": "new",
                },
            ]
        )
        by_store = self._by_store(ps5_stock.parse_bestbuy_stores(data, ps5_stock.BESTBUY_PRODUCTS[0]))
        self.assertFalse(by_store["204"]["in_stock"])
        self.assertTrue(by_store["178"]["in_stock"])
        self.assertEqual(by_store["178"]["retailer"], "Best Buy Cedar Park")
        self.assertEqual(by_store["178"]["price"], 899.99)

    def test_five_dollars_over_list_counts_and_more_does_not(self):
        under = self._payload(
            [{"storeId": "859", "pickupAvailable": True}],
            price=904.99,
        )
        over = self._payload(
            [{"storeId": "859", "pickupAvailable": True}],
            price=905.00,
        )
        pro = ps5_stock.BESTBUY_PRODUCTS[0]
        self.assertTrue(self._by_store(ps5_stock.parse_bestbuy_stores(under, pro))["859"]["in_stock"])
        self.assertFalse(self._by_store(ps5_stock.parse_bestbuy_stores(over, pro))["859"]["in_stock"])

    def test_missing_price_is_unknown(self):
        data = {"stores": [{"storeId": "203", "inStoreAvailability": True}]}
        row = self._by_store(ps5_stock.parse_bestbuy_stores(data, ps5_stock.BESTBUY_PRODUCTS[0]))["203"]
        self.assertIsNone(row["in_stock"])
        self.assertEqual(row["note"], "price_missing")

    def test_other_seller_is_not_in_stock(self):
        data = self._payload(
            [{"storeId": "2516", "pickup": {"available": True}}],
            seller="Marketplace Seller",
        )
        row = self._by_store(ps5_stock.parse_bestbuy_stores(data, ps5_stock.BESTBUY_PRODUCTS[0]))["2516"]
        self.assertFalse(row["in_stock"])
        self.assertEqual(row["note"], "not_bestbuy")

    def test_open_box_condition_is_not_new(self):
        data = self._payload([{"storeId": "1153", "condition": "open-box", "pickupAvailable": True}])
        row = self._by_store(ps5_stock.parse_bestbuy_stores(data, ps5_stock.BESTBUY_PRODUCTS[0]))["1153"]
        self.assertFalse(row["in_stock"])
        self.assertEqual(row["note"], "not_new")

    def test_slim_and_pro_at_one_store_do_not_share_state(self):
        pro = ps5_stock.bestbuy_store_meta(ps5_stock.BESTBUY_PRODUCTS[0], ps5_stock.BESTBUY_STORES[0])
        slim = ps5_stock.bestbuy_store_meta(ps5_stock.BESTBUY_SLIM, ps5_stock.BESTBUY_STORES[0])
        self.assertNotEqual(ps5_stock.state_key(pro), ps5_stock.state_key(slim))
        self.assertIn("Mueller Airport", pro["retailer"])
        self.assertEqual(ps5_stock.BESTBUY_SLIM["sku"], "12700852")

    def test_blocked_page_note(self):
        self.assertTrue(ps5_stock._is_block_page("<html>Attention Required! | Cloudflare</html>"))


if __name__ == "__main__":
    unittest.main()
