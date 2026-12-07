#!/usr/bin/env python3
"""PS5 Slim Disc / PS5 Pro restock checker. Python standard library only.

One shot, or a long loop (--loop) that checks every 3 minutes for about
5h45m. One-shot mode prints a status line per product. Loop mode prints one
line per pass. Posts the webhook only for a confirmed out-of-stock ->
in-stock transition (or a first confirmed sighting when no state is saved yet).

  python3 ps5_stock.py --dry-run
  python3 ps5_stock.py
  python3 ps5_stock.py --loop
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

WEBHOOK_URL_DEFAULT = (
    "https://api2.cursor.sh/automations/webhook/"
    "f668e2bc-05b6-59e0-b999-37ac433e11d5"
)
STATE_PATH_DEFAULT = "state/ps5_stock_state.json"
REQUEST_TIMEOUT = 5
BODY_LIMIT = 2_000_000
# Only paid when something looked in stock. Long enough to drop a blip that
# dies a second later, short enough to stay inside one billed Actions minute.
RECHECK_PAUSE = 2
# Stay under the 6h Actions job cap (workflow timeout-minutes is 355) so this
# process can exit, save state, and dispatch the next run.
LOOP_BUDGET_SECONDS = 5 * 60 * 60 + 45 * 60
LOOP_INTERVAL_SECONDS = 3 * 60

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# Target's browser document is client-rendered and its RedSky API returns a
# PerimeterX block from datacenter IPs. The HTML it serves to link-unfurl
# crawlers includes schema.org Offer availability for parcel shipping.
TARGET_UA = "Mozilla/5.0 (compatible; Twitterbot/1.0)"

# List-price ceilings. A listing above these is not treated as available.
MAX_PRICE = {
    ("ps5_slim_disc", "new"): 649.99,
    ("ps5_slim_disc", "refurb"): 549.00,
    ("ps5_pro", "new"): 899.99,
    ("ps5_pro", "refurb"): 849.00,
}

SONY_API = (
    "https://api.direct.playstation.com/commercewebservices/"
    "ps-direct-us/products/productList?fields=BASIC&productCodes={codes}"
)
SONY_PRODUCTS = [
    {
        "item": "ps5_slim_disc",
        "product": "PS5 Slim Disc",
        "retailer": "PlayStation Direct",
        "source_key": "playstation_direct",
        "condition": "refurb",
        "code": "1000052246",
        "url": (
            "https://direct.playstation.com/en-us/buy-consoles/"
            "certified-refurbished-playstation5-console-model-group-slim"
        ),
    },
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "PlayStation Direct",
        "source_key": "playstation_direct",
        "condition": "refurb",
        "code": "1000057525",
        "url": (
            "https://direct.playstation.com/en-us/buy-consoles/"
            "certified-refurbished-playstation5-pro-console"
        ),
    },
    {
        "item": "ps5_slim_disc",
        "product": "PS5 Slim Disc",
        "retailer": "PlayStation Direct",
        "source_key": "playstation_direct",
        "condition": "new",
        "code": "1000049888",
        "url": "https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb",
    },
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "PlayStation Direct",
        "source_key": "playstation_direct",
        "condition": "new",
        "code": "1000050805",
        "url": "https://direct.playstation.com/en-us/buy-consoles/playstation5-pro-console",
    },
]

BESTBUY_PRODUCTS = [
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "Best Buy",
        "source_key": "bestbuy",
        "condition": "new",
        "sku": "6601524",
        "msrp": 899.99,
        "url": "https://www.bestbuy.com/product/playstation-5-pro-console-playstation-5/JXHQ3CX294",
    },
]

# Disc Slim, model 1000049888. Best Buy's own SKU for that new console.
BESTBUY_SLIM = {
    "item": "ps5_slim_disc",
    "product": "PS5 Slim Disc",
    "retailer": "Best Buy",
    "source_key": "bestbuy",
    "condition": "new",
    "sku": "12700852",
    "msrp": 649.99,
    "url": "https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/12700852",
}
# Austin proper, plus Round Rock and Cedar Park. Sunset Valley has no store of
# its own; South Austin (204) at 4970 W Highway 290 is the store on that side.
BESTBUY_STORES = [
    {"id": "1153", "name": "Mueller Airport", "zip": "78723"},
    {"id": "203", "name": "North Austin", "zip": "78759"},
    {"id": "2516", "name": "Southpark Meadows", "zip": "78748"},
    {"id": "204", "name": "South Austin", "zip": "78735"},
    {"id": "859", "name": "Round Rock", "zip": "78664"},
    {"id": "178", "name": "Cedar Park", "zip": "78613"},
]
BESTBUY_STORE_ZIPS = "78723"

TARGET_PRODUCTS = [
    {
        "item": "ps5_slim_disc",
        "product": "PS5 Slim Disc",
        "retailer": "Target",
        "source_key": "target",
        "condition": "new",
        "tcin": "90188801",
        "url": "https://www.target.com/p/playstation-5-console-slim/-/A-90188801",
    },
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "Target",
        "source_key": "target",
        "condition": "new",
        "tcin": "93620188",
        "url": "https://www.target.com/p/playstation-5-pro-console/-/A-93620188",
    },
]

# Target Austin East, 5621 N IH 35, Austin TX 78723. One store, not the ship-to-home row.
TARGET_STORE_ID = "1542"
TARGET_STORE_ZIP = "78723"
TARGET_STORE_STATE = "TX"
TARGET_STORE_KEY = "target_store_1542"
TARGET_STORE_LABEL = "Target (Airport Blvd store) in-store/pickup"
# Public web key embedded in Target's pages. Not a credential.
TARGET_KEY = "9f36aeafbe60771e321a7cc95a78140772ab3e96"
TARGET_FULFILLMENT = (
    "https://redsky.target.com/redsky_aggregations/v1/web/product_fulfillment_v1"
)
STORE_IN_STOCK = {"IN_STOCK", "LIMITED_STOCK"}

# At most $5 over list still counts. A higher price is not a hit.
NEAR_LIST = 5.00
# Walmart.com's own seller id. Marketplace sellers are not this id.
WALMART_SELLER_ID = "F55CDC31AB754BB68FE0B39041159D63"
WALMART_PRODUCTS = [
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "Walmart",
        "source_key": "walmart",
        "condition": "new",
        "item_id": "18235967161",
        "msrp": 899.99,
        "url": "https://www.walmart.com/ip/Sony-PlayStation-5-Pro-Console-PS5-Pro/18235967161",
    },
    {
        "item": "ps5_slim_disc",
        "product": "PS5 Slim Disc",
        "retailer": "Walmart",
        "source_key": "walmart",
        "condition": "new",
        "item_id": "17816601985",
        "msrp": 649.99,
        "url": "https://www.walmart.com/ip/PlayStation-5-Disc-Console-Slim/17816601985",
    },
]

# Micro Center Austin, 12707 N. Mopac Expy. storeid 215 renders "Austin Store".
MC_AUSTIN_STORE_ID = "215"
MC_AUSTIN_NAME = "austin"
MICROCENTER_PRODUCTS = [
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "Micro Center Austin (995068)",
        "source_key": "microcenter",
        "condition": "new",
        "listing": "995068",
        "sku": "995068",
        "msrp": 899.99,
        "url": (
            "https://www.microcenter.com/product/707655/"
            "sony-playstation-5-pro-console?storeid=215"
        ),
    },
    {
        "item": "ps5_pro",
        "product": "PS5 Pro",
        "retailer": "Micro Center Austin (775361)",
        "source_key": "microcenter",
        "condition": "new",
        "listing": "775361",
        "sku": "775361",
        "msrp": 899.99,
        "url": (
            "https://www.microcenter.com/product/686643/"
            "sony-playstation-5-pro-console?storeid=215"
        ),
    },
    {
        "item": "ps5_slim_disc",
        "product": "PS5 Slim Disc",
        "retailer": "Micro Center Austin (995076)",
        "source_key": "microcenter",
        "condition": "new",
        "listing": "995076",
        "sku": "995076",
        "msrp": 649.99,
        "url": (
            "https://www.microcenter.com/product/707656/"
            "sony-playstation-5-slim?storeid=215"
        ),
    },
]

IN_STOCK_SCHEMA = {"InStock", "LimitedAvailability", "PreOrder", "PreSale"}
OUT_STOCK_SCHEMA = {"OutOfStock", "SoldOut", "Discontinued", "InStoreOnly"}
BB_IN = {"ADD_TO_CART", "BUY_NOW", "PRE_ORDER", "PREORDER"}
BB_OUT = {"SOLD_OUT", "COMING_SOON", "NOT_AVAILABLE", "CHECK_STORES"}

_SSL = ssl.create_default_context()


def log(msg: str) -> None:
    """Short status line. Never pass the webhook secret or Authorization header."""
    print(msg, file=sys.stderr, flush=True)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def state_key(row: dict[str, Any]) -> str:
    key = f"{row['item']}|{row['source_key']}|{row['condition']}"
    listing = str(row.get("listing") or "")
    if listing:
        key += "|" + listing
    return key


def blank_row(meta: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    row = {
        "item": meta["item"],
        "product": meta["product"],
        "retailer": meta["retailer"],
        "source_key": meta["source_key"],
        "condition": meta["condition"],
        "url": meta["url"],
        "price": None,
        "in_stock": None,
        "ok": False,
        "note": None,
        "confirmed": False,
    }
    if meta.get("listing"):
        row["listing"] = meta["listing"]
    row.update(overrides)
    return row


def clean_price(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        price = float(str(value).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None
    if price <= 0 or price > 5000:
        return None
    return round(price, 2)


def apply_price_cap(row: dict[str, Any]) -> dict[str, Any]:
    if row.get("in_stock") is True and row.get("price") is not None:
        cap = MAX_PRICE.get((row["item"], row["condition"]))
        price = row["price"]
        if cap is not None and price > cap + 0.01:
            row["in_stock"] = False
            row["note"] = f"listed at {price} above cap {cap}"
    return row


class HttpResult:
    def __init__(self, status: Optional[int], body: bytes, error: Optional[str] = None):
        self.status = status
        self.body = body
        self.error = error

    def text(self) -> str:
        data = self.body
        if data[:2] == b"\x1f\x8b":
            try:
                import gzip

                data = gzip.decompress(data)
            except OSError:
                pass
        return data.decode("utf-8", "replace")


def http_request(
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    method: str = "GET",
    data: Optional[bytes] = None,
    timeout: int = REQUEST_TIMEOUT,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> HttpResult:
    hdrs = {
        "User-Agent": BROWSER_UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    open_fn = opener.open if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout, context=_SSL) as resp:
            return HttpResult(resp.getcode(), resp.read(BODY_LIMIT))
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read(8192)
        except Exception:
            pass
        return HttpResult(e.code, body, error=f"http_{e.code}")
    except Exception as e:
        timed_out = isinstance(e, TimeoutError) or "timed out" in str(e).lower()
        return HttpResult(None, b"", error="timeout" if timed_out else type(e).__name__)


def failure_row(meta: dict[str, Any], source: str, result: HttpResult) -> dict[str, Any]:
    if result.error == "timeout" or result.status is None:
        note = "timeout"
    elif result.status in (401, 403, 418, 429, 435):
        note = f"http_{result.status}"
    else:
        note = f"http_{result.status or 'error'}"
    log(f"{source} {note}")
    return blank_row(meta, note=note)


def check_sony() -> list[dict[str, Any]]:
    codes = ",".join(p["code"] for p in SONY_PRODUCTS)
    result = http_request(
        SONY_API.format(codes=codes),
        headers={
            "Accept": "application/json",
            "User-Agent": BROWSER_UA,
            "Origin": "https://direct.playstation.com",
            "Referer": "https://direct.playstation.com/en-us/",
        },
    )
    if result.status != 200:
        log(f"playstation_direct {result.error or 'http_' + str(result.status)}")
        note = "timeout" if result.error == "timeout" else f"http_{result.status or 'error'}"
        return [blank_row(m, note=note) for m in SONY_PRODUCTS]
    try:
        data = json.loads(result.text())
    except json.JSONDecodeError:
        log("playstation_direct bad_json")
        return [blank_row(m, note="bad_json") for m in SONY_PRODUCTS]
    if data.get("errors"):
        log("playstation_direct api_error")
        return [blank_row(m, note="api_error") for m in SONY_PRODUCTS]
    by_code = {p.get("code"): p for p in data.get("products") or []}
    rows = []
    for meta in SONY_PRODUCTS:
        product = by_code.get(meta["code"])
        if not product:
            rows.append(blank_row(meta, note="missing_from_api"))
            continue
        stock = (product.get("stock") or {}).get("stockLevelStatus") or ""
        price = clean_price((product.get("price") or {}).get("value"))
        if stock in ("inStock", "lowStock"):
            in_stock: Optional[bool] = True
        elif stock in ("outOfStock", "comingSoon"):
            in_stock = False
        else:
            in_stock = None
        rows.append(
            apply_price_cap(
                blank_row(
                    meta,
                    price=price,
                    in_stock=in_stock,
                    ok=True,
                    note=stock or None,
                )
            )
        )
    return rows


def check_bestbuy() -> list[dict[str, Any]]:
    meta = BESTBUY_PRODUCTS[0]
    sku = meta["sku"]
    url = "https://www.bestbuy.com/api/3.0/priceBlocks?skus=" + sku
    result = http_request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": BROWSER_UA,
            "Referer": "https://www.bestbuy.com/",
        },
    )
    if result.status != 200:
        return [failure_row(meta, "bestbuy", result)]
    try:
        items = json.loads(result.text())
    except json.JSONDecodeError:
        log("bestbuy bad_json")
        return [blank_row(meta, note="bad_json")]
    match = None
    if isinstance(items, list):
        for item in items:
            node = (item or {}).get("sku") or {}
            if str(node.get("skuId") or "") == sku:
                match = node
                break
    if not match:
        return [blank_row(meta, ok=True, in_stock=None, note="no_active_sku")]
    if match.get("error"):
        err = str(match.get("error"))
        note = "sku_inactive" if "INACTIVE" in err or "hidden" in err.lower() else "sku_error"
        return [blank_row(meta, ok=True, in_stock=None, note=note)]
    button = ((match.get("buttonState") or {}).get("buttonState") or "").upper()
    price = clean_price((match.get("price") or {}).get("currentPrice"))
    condition = (match.get("condition") or "new").lower()
    if condition not in ("new", ""):
        return [blank_row(meta, ok=True, in_stock=False, price=price, note=f"condition_{condition}")]
    path = match.get("url") or ""
    page = ("https://www.bestbuy.com" + path) if path.startswith("/") else meta["url"]
    if button in BB_IN:
        in_stock: Optional[bool] = True
    elif button in BB_OUT:
        in_stock = False
    else:
        in_stock = None
    return [
        apply_price_cap(
            blank_row(
                meta,
                url=page,
                price=price,
                in_stock=in_stock,
                ok=True,
                note=button or None,
            )
        )
    ]


def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _schema_name(value: Any) -> str:
    text = str(value or "")
    return text.rstrip("/").rsplit("/", 1)[-1]


def _offer_for_tcin(data: Any, tcin: str) -> Optional[dict[str, Any]]:
    for node in _walk(data):
        if _schema_name(node.get("@type")) != "Product":
            continue
        if str(node.get("sku") or "") != tcin:
            continue
        offers = node.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if isinstance(offers, dict) and offers:
            return offers
    return None


def _seo_label(text: str) -> Optional[str]:
    match = re.search(
        r'data-test="@web/pdp/SeoProductFulfillmentButtonId">\s*([^<]+?)\s*</p>',
        text,
    )
    if not match:
        return None
    return match.group(1).strip().lower()


def _parse_target_page(meta: dict[str, Any], text: str) -> dict[str, Any]:
    low = text.lower()
    if "perimeterx" in low or "access denied" in low or "/blocked" in low:
        if "application/ld+json" not in low:
            return blank_row(meta, note="blocked")
    offer = None
    for raw in re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        text,
        re.S,
    ):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        offer = _offer_for_tcin(data, meta["tcin"])
        if offer:
            break
    seo = _seo_label(text)
    if offer is None and seo is None:
        return blank_row(meta, note="unreadable")
    availability = _schema_name((offer or {}).get("availability"))
    delivery = _schema_name((offer or {}).get("availableDeliveryMethod"))
    price = clean_price((offer or {}).get("price"))
    if availability in IN_STOCK_SCHEMA:
        in_stock: Optional[bool] = True
    elif availability in OUT_STOCK_SCHEMA:
        in_stock = False
    elif seo in ("in stock", "pre-order", "preorder", "limited stock"):
        in_stock = True
    elif seo in ("out of stock", "sold out", "unavailable"):
        in_stock = False
    else:
        in_stock = None
    # Shipping, not store pickup. InStoreOnly and a pickup-only method are OOS.
    if in_stock is True and delivery in ("OnSitePickup", "InStoreOnly"):
        in_stock = False
        availability = "pickup_only"
    if seo == "out of stock" and in_stock is True:
        in_stock = False
        availability = "schema_seo_mismatch"
    note = availability or seo
    if delivery and note:
        note = f"{note}; {delivery}"
    return apply_price_cap(
        blank_row(meta, price=price, in_stock=in_stock, ok=in_stock is not None, note=note)
    )


def check_target() -> list[dict[str, Any]]:
    rows = []
    for meta in TARGET_PRODUCTS:
        result = http_request(
            meta["url"],
            headers={
                "Accept": "text/html,application/xhtml+xml",
                "User-Agent": TARGET_UA,
            },
        )
        if result.status != 200:
            rows.append(failure_row(meta, f"target {meta['tcin']}", result))
            continue
        text = result.text()
        if len(text) < 1000:
            log(f"target {meta['tcin']} short_body")
            rows.append(blank_row(meta, note="short_body"))
            continue
        row = _parse_target_page(meta, text)
        if row["note"] in ("blocked", "unreadable"):
            log(f"target {meta['tcin']} {row['note']}")
        rows.append(row)
    return rows


def target_store_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Same TCIN and product page as the ship-to-home row, with its own alert key."""
    return {
        "item": meta["item"],
        "product": meta["product"],
        "retailer": TARGET_STORE_LABEL,
        "source_key": TARGET_STORE_KEY,
        "condition": "new",
        "tcin": meta["tcin"],
        "url": meta["url"],
    }


def _target_store_url(tcin: str) -> str:
    return (
        f"{TARGET_FULFILLMENT}?key={TARGET_KEY}&tcin={tcin}"
        f"&store_id={TARGET_STORE_ID}&zip={TARGET_STORE_ZIP}"
        f"&state={TARGET_STORE_STATE}&pricing_store_id={TARGET_STORE_ID}"
    )


def _store_option(data: Any) -> Optional[dict[str, Any]]:
    if not isinstance(data, dict):
        return None
    product = (data.get("data") or {}).get("product") or {}
    fulfillment = product.get("fulfillment") or {}
    options = fulfillment.get("store_options") or []
    if not isinstance(options, list):
        return None
    for opt in options:
        if not isinstance(opt, dict):
            continue
        if str(opt.get("location_id")) != TARGET_STORE_ID:
            continue
        # A nearby backup (Cedar Park, for example) is not this store.
        if opt.get("search_response_store_type", "PRIMARY") == "BACKUP":
            continue
        return opt
    return None


def _store_qty(opt: dict[str, Any]) -> int:
    try:
        return int(float(opt.get("location_available_to_promise_quantity") or 0))
    except (TypeError, ValueError):
        return 0


def _fulfillment_price(data: Any) -> Optional[float]:
    if not isinstance(data, dict):
        return None
    product = (data.get("data") or {}).get("product") or {}
    price = product.get("price")
    if not isinstance(price, dict):
        return None
    return clean_price(price.get("current_retail") or price.get("formatted_current_price"))


def parse_target_store(state: Any, meta: dict[str, Any]) -> dict[str, Any]:
    """One store row from a product_fulfillment_v1 body.

    In stock only when store 1542 itself (not a backup) has pickup or in-store
    status IN_STOCK or LIMITED_STOCK and a positive quantity. A missing store
    entry or an unreadable body is unknown. `confirm_hits` rechecks a positive
    read after 2 seconds before it can alert.
    """
    store = target_store_meta(meta)
    if not isinstance(state, dict):
        log(f"target_store {meta['tcin']} bad_json")
        return blank_row(store, note="bad_json")
    if state.get("errors"):
        log(f"target_store {meta['tcin']} api_error")
        return blank_row(store, note="api_error")
    opt = _store_option(state)
    if opt is None:
        log(f"target_store {meta['tcin']} store_not_in_response")
        return blank_row(store, note="store_not_in_response")
    qty = _store_qty(opt)
    statuses: list[str] = []
    for key in ("in_store_only", "order_pickup", "in_store"):
        node = opt.get(key)
        raw = node.get("availability_status") if isinstance(node, dict) else ""
        status = str(raw or "").upper()
        if status:
            statuses.append(status)
    in_stock = any(status in STORE_IN_STOCK for status in statuses) and qty > 0
    note = ("/".join(statuses) + " " if statuses else "") + f"qty={qty}"
    return apply_price_cap(
        blank_row(
            store,
            price=_fulfillment_price(state),
            in_stock=in_stock,
            ok=True,
            note=note,
        )
    )


def check_target_store() -> list[dict[str, Any]]:
    """In-store and order-pickup at store 1542, after the ship-to-home check."""
    rows = []
    for meta in TARGET_PRODUCTS:
        store = target_store_meta(meta)
        try:
            result = http_request(
                _target_store_url(meta["tcin"]),
                headers={
                    "Accept": "application/json",
                    "Referer": meta["url"],
                    "Origin": "https://www.target.com",
                },
            )
        except Exception as e:
            log(f"target_store {meta['tcin']} failed: {type(e).__name__}")
            rows.append(blank_row(store, note="error"))
            continue
        if result.status != 200:
            rows.append(failure_row(store, f"target_store {meta['tcin']}", result))
            continue
        try:
            payload = json.loads(result.text())
        except json.JSONDecodeError:
            log(f"target_store {meta['tcin']} bad_json")
            rows.append(blank_row(store, note="bad_json"))
            continue
        rows.append(parse_target_store(payload, meta))
    return rows


def _near_list(price: Optional[float], msrp: float) -> Optional[bool]:
    if price is None:
        return None
    return round(price * 100) <= round(msrp * 100) + round(NEAR_LIST * 100)


def _is_block_page(text: str) -> bool:
    low = text.lower()
    marks = (
        "robot or human",
        "perimeterx",
        "press & hold",
        "attention required",
        "cf-browser-verification",
        "just a moment",
        "/blocked",
        "captcha-delivery",
    )
    return any(mark in low for mark in marks)


def _script_json(html: str, script_id: str) -> Optional[dict]:
    match = re.search(
        rf'<script[^>]*id="{re.escape(script_id)}"[^>]*>(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _json_ld_blocks(html: str) -> list[Any]:
    blocks = []
    for raw in re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        html,
        re.S,
    ):
        try:
            blocks.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return blocks


def _condition_is_new(value: Any) -> Optional[bool]:
    text = _schema_name(value).upper().replace("-", "_").replace(" ", "_")
    if not text:
        return None
    bad = ("REFURB", "RESTORED", "OPEN_BOX", "OPENBOX", "PREOWNED", "PRE_OWNED", "USED")
    if any(token in text for token in bad):
        return False
    if "NEW" in text:
        return True
    return None


def _seller_is_walmart(name: Any, seller_id: Any, seller_type: Any) -> Optional[bool]:
    """True for Walmart.com, False for a named other seller, None if unstated."""
    kind = str(seller_type or "").strip().upper()
    if kind in {"EXTERNAL", "MARKETPLACE", "THIRD_PARTY", "3P"}:
        return False
    if str(seller_id or "").strip().upper() == WALMART_SELLER_ID:
        return True
    if kind in {"INTERNAL", "WMT", "FIRST_PARTY", "1P"}:
        return True
    raw = str(name or "").strip().lower()
    if "marketplace" in raw or "third party" in raw or "third-party" in raw:
        return False
    norm = re.sub(r"[^a-z0-9.]", "", raw)
    if norm in {"walmart.com", "walmart"} or "walmart.com" in raw:
        return True
    if raw:
        return False
    return None


_SHIP_OR_PICKUP = {
    "SHIPPING",
    "DELIVERY",
    "UNSCHEDULED_DELIVERY",
    "PICKUP",
    "PICKUP_INSTORE",
    "STORE_PICKUP",
    "UNSCHEDULED_PICKUP",
    "PICKUP_CURBSIDE",
}
_CAN_BUY = {"IN_STOCK", "AVAILABLE", "LIMITED", "LIMITED_STOCK"}
_CANNOT_BUY = {"OUT_OF_STOCK", "NOT_AVAILABLE", "UNAVAILABLE", "SOLD_OUT", "NOT_SOLD"}


def _option_purchasable(opt: dict[str, Any]) -> Optional[bool]:
    kind = str(
        opt.get("type") or opt.get("fulfillmentType") or opt.get("fulfillmentMethod") or ""
    ).upper()
    if kind and kind not in _SHIP_OR_PICKUP:
        return None
    status = str(opt.get("availabilityStatus") or opt.get("availability") or "").upper()
    status = _schema_name(status)
    qty = opt.get("availableQuantity", opt.get("quantity", opt.get("availableQty")))
    try:
        qty_n = None if qty is None or qty == "" else float(qty)
    except (TypeError, ValueError):
        qty_n = None
    if qty_n is not None and qty_n <= 0:
        return False
    if status in _CAN_BUY:
        return True
    if status in _CANNOT_BUY:
        return False
    return None


def _status_purchasable(value: Any) -> Optional[bool]:
    status = _schema_name(value).upper()
    if status in _CAN_BUY or status in {"INSTOCK", "LIMITEDAVAILABILITY", "PREORDER", "PRESALE"}:
        return True
    if status in _CANNOT_BUY or status in {"OUTOFSTOCK", "SOLDOUT", "DISCONTINUED"}:
        return False
    return None


def _walmart_product(html: str) -> Optional[dict[str, Any]]:
    data = _script_json(html, "__NEXT_DATA__")
    if not data:
        return None
    node: Any = data
    for key in ("props", "pageProps", "initialData", "data", "product"):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node if isinstance(node, dict) else None


def _offer_from_product(product: dict[str, Any]) -> dict[str, Any]:
    price_info = product.get("priceInfo") if isinstance(product.get("priceInfo"), dict) else {}
    current = price_info.get("currentPrice") if isinstance(price_info.get("currentPrice"), dict) else {}
    price = clean_price(current.get("price") if current.get("price") is not None else current.get("priceString"))
    options = product.get("fulfillmentOptions") or product.get("fulfillmentOptionsList") or []
    purchasable: Optional[bool] = None
    if isinstance(options, list):
        seen = False
        ok = False
        for opt in options:
            if not isinstance(opt, dict):
                continue
            flag = _option_purchasable(opt)
            if flag is None:
                continue
            seen = True
            ok = ok or flag
        if seen:
            purchasable = ok
    if purchasable is None:
        purchasable = _status_purchasable(product.get("availabilityStatus") or product.get("availability"))
    condition = _condition_is_new(
        product.get("itemCondition") or product.get("condition") or product.get("offerType")
    )
    seller = _seller_is_walmart(
        product.get("sellerDisplayName") or product.get("sellerName"),
        product.get("sellerId") or product.get("catalogSellerId"),
        product.get("sellerType"),
    )
    return {"price": price, "purchasable": purchasable, "condition_new": condition, "seller": seller}


def _offers_from_html(html: str) -> list[dict[str, Any]]:
    found = []
    for block in _json_ld_blocks(html):
        for node in _walk(block):
            if not isinstance(node, dict):
                continue
            if _schema_name(node.get("@type")) != "Offer":
                continue
            seller = node.get("seller")
            seller_name = seller.get("name") if isinstance(seller, dict) else seller
            found.append(
                {
                    "price": clean_price(node.get("price")),
                    "purchasable": _status_purchasable(node.get("availability")),
                    "condition_new": _condition_is_new(node.get("itemCondition")),
                    "seller": _seller_is_walmart(seller_name, node.get("sellerId"), None),
                }
            )
    return found


def _finish_offer(meta: dict[str, Any], offer: dict[str, Any]) -> dict[str, Any]:
    """Turn one parsed offer into a row. Unknown stays unknown and does not alert."""
    price = offer.get("price")
    purchasable = offer.get("purchasable")
    seller = offer.get("seller")
    condition_new = offer.get("condition_new")
    if purchasable is False:
        return blank_row(meta, price=price, in_stock=False, ok=True, note="not_purchasable")
    if condition_new is False:
        return blank_row(meta, price=price, in_stock=False, ok=True, note="not_new")
    if seller is False:
        return blank_row(meta, price=price, in_stock=False, ok=True, note="not_walmart")
    if purchasable is None or seller is None or condition_new is False:
        return blank_row(meta, price=price, note="unreadable")
    near = _near_list(price, float(meta["msrp"]))
    if near is None:
        return blank_row(meta, price=price, note="price_missing")
    if not near:
        return blank_row(
            meta,
            price=price,
            in_stock=False,
            ok=True,
            note=f"listed at {price} above list {meta['msrp']}",
        )
    if condition_new is None:
        # These item ids are the new console. A missing condition is not an open box.
        pass
    return blank_row(meta, price=price, in_stock=True, ok=True, note="walmart_new")


def parse_walmart(html: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Walmart.com row for one item id.

    In stock only when Walmart.com itself is selling a new unit, the price is
    at most $5 over list, and shipping or pickup can be purchased. A bot wall
    or a page we cannot read is unknown. Marketplace and third-party sellers
    are not in stock.
    """
    if not html or _is_block_page(html):
        log(f"walmart {meta['item_id']} blocked")
        return blank_row(meta, note="blocked")
    product = _walmart_product(html)
    if product:
        return _finish_offer(meta, _offer_from_product(product))
    offers = _offers_from_html(html)
    if not offers:
        log(f"walmart {meta['item_id']} unreadable")
        return blank_row(meta, note="unreadable")
    walmart_offers = [offer for offer in offers if offer.get("seller") is True]
    pool = walmart_offers or offers
    chosen = None
    for offer in pool:
        if offer.get("purchasable") is True and offer.get("seller") is not False:
            chosen = offer
            break
    if chosen is None:
        chosen = pool[0]
    return _finish_offer(meta, chosen)


def check_walmart() -> list[dict[str, Any]]:
    rows = []
    for meta in WALMART_PRODUCTS:
        try:
            result = http_request(
                meta["url"],
                headers={
                    "Accept": "text/html,application/xhtml+xml",
                    "Referer": "https://www.walmart.com/",
                },
            )
        except Exception as e:
            log(f"walmart {meta['item_id']} failed: {type(e).__name__}")
            rows.append(blank_row(meta, note="error"))
            continue
        if result.status != 200:
            rows.append(failure_row(meta, f"walmart {meta['item_id']}", result))
            continue
        rows.append(parse_walmart(result.text(), meta))
    return rows


def _visible_text(html: str) -> str:
    text = re.sub(r"(?is)<script\b.*?>.*?</script>", " ", html)
    text = re.sub(r"(?is)<style\b.*?>.*?</style>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&#160;", " ")
    return re.sub(r"\s+", " ", text)


def _microcenter_price(html: str, text: str) -> Optional[float]:
    for pattern in (
        r'itemprop="price"[^>]*content="([0-9]+(?:\.[0-9]{1,2})?)"',
        r'content="([0-9]+(?:\.[0-9]{1,2})?)"[^>]*itemprop="price"',
        r'"price"\s*:\s*"([0-9]+(?:\.[0-9]{1,2})?)"',
    ):
        match = re.search(pattern, html, re.I)
        if match:
            price = clean_price(match.group(1))
            if price is not None:
                return price
    match = re.search(r"\$\s*([0-9]{2,4})\s*[.]\s*([0-9]{2})", text)
    if match:
        return clean_price(f"{match.group(1)}.{match.group(2)}")
    return None


def parse_microcenter(html: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Austin in-store row. Open-box counts are ignored.

    In stock only when this page is the Austin store, the new-unit count is
    above zero, and the price is at most $5 over list. Sold out is out of
    stock. A block, the wrong store, or a missing price on a positive count
    is unknown.
    """
    sku = meta["sku"]
    if not html or _is_block_page(html):
        log(f"microcenter {sku} blocked")
        return blank_row(meta, note="blocked")
    text = _visible_text(html)
    stock = re.search(
        r"(\d+)\s*\+?\s+NEW\s+IN\s+STOCK\s+at\s+(.+?)\s+Store",
        text,
        re.I,
    )
    sold = re.search(r"SOLD\s+OUT\s+at\s+(.+?)\s+Store", text, re.I)
    if stock:
        count = int(stock.group(1))
        store = stock.group(2)
    elif sold:
        count = 0
        store = sold.group(1)
    else:
        log(f"microcenter {sku} unreadable")
        return blank_row(meta, note="unreadable")
    if MC_AUSTIN_NAME not in store.lower():
        log(f"microcenter {sku} wrong_store")
        return blank_row(meta, note="wrong_store")
    price = _microcenter_price(html, text)
    if count <= 0:
        return blank_row(meta, price=price, in_stock=False, ok=True, note=f"new={count} at {store.strip()}")
    near = _near_list(price, float(meta["msrp"]))
    if near is None:
        log(f"microcenter {sku} price_missing")
        return blank_row(meta, note="price_missing")
    if not near:
        return blank_row(
            meta,
            price=price,
            in_stock=False,
            ok=True,
            note=f"listed at {price} above list {meta['msrp']}",
        )
    return blank_row(
        meta,
        price=price,
        in_stock=True,
        ok=True,
        note=f"new={count} at {store.strip()}",
    )


def check_microcenter() -> list[dict[str, Any]]:
    rows = []
    for meta in MICROCENTER_PRODUCTS:
        try:
            result = http_request(
                meta["url"],
                headers={
                    "Accept": "text/html,application/xhtml+xml",
                    "Referer": "https://www.microcenter.com/",
                    "Cookie": f"storeSelected={MC_AUSTIN_STORE_ID}",
                },
            )
        except Exception as e:
            log(f"microcenter {meta['sku']} failed: {type(e).__name__}")
            rows.append(blank_row(meta, note="error"))
            continue
        if result.status != 200:
            rows.append(failure_row(meta, f"microcenter {meta['sku']}", result))
            continue
        rows.append(parse_microcenter(result.text(), meta))
    return rows


def bestbuy_store_meta(product: dict[str, Any], store: dict[str, str]) -> dict[str, Any]:
    return {
        "item": product["item"],
        "product": product["product"],
        "retailer": f"Best Buy {store['name']}",
        "source_key": "bestbuy_store",
        "condition": "new",
        "listing": f"{product['sku']}:{store['id']}",
        "sku": product["sku"],
        "store_id": store["id"],
        "msrp": product["msrp"],
        "url": product["url"],
    }


def _bestbuy_store_products() -> list[dict[str, Any]]:
    rows = []
    for product in (BESTBUY_PRODUCTS[0], BESTBUY_SLIM):
        for store in BESTBUY_STORES:
            rows.append(bestbuy_store_meta(product, store))
    return rows


def _norm_store_id(value: Any) -> str:
    text = str(value or "").strip()
    if text.isdigit():
        return str(int(text))
    return text


def _walk_new_only(node: Any):
    """Walk JSON, skipping open-box and refurbished branches."""
    if isinstance(node, dict):
        yield node
        for key, value in node.items():
            folded = str(key).lower().replace("-", "").replace("_", "")
            if folded in {"openbox", "refurbished", "outlet", "clearance"}:
                continue
            yield from _walk_new_only(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_new_only(value)


def _bb_store_id(node: dict[str, Any]) -> Optional[str]:
    for key in ("storeId", "storeID", "locationId"):
        if node.get(key) not in (None, ""):
            return _norm_store_id(node.get(key))
    return None


def _bb_direct_available(node: dict[str, Any]) -> Optional[bool]:
    flags: list[bool] = []
    for key in ("pickupAvailable", "inStoreAvailability", "instoreAvailability", "ispuAvailable"):
        if isinstance(node.get(key), bool):
            flags.append(node[key])
    for key in ("pickup", "inStore", "instore", "ispu"):
        child = node.get(key)
        if isinstance(child, dict) and isinstance(child.get("available"), bool):
            flags.append(child["available"])
        elif isinstance(child, bool):
            flags.append(child)
    status = str(node.get("availabilityStatus") or node.get("pickupStatus") or "").upper()
    status = status.replace("-", "_").replace(" ", "_")
    if status in _CAN_BUY or status in {"INSTOCK", "AVAILABLE_TODAY"}:
        flags.append(True)
    elif status in _CANNOT_BUY:
        flags.append(False)
    button = node.get("buttonState")
    if isinstance(button, dict):
        button = button.get("buttonState")
    button = str(button or "").upper()
    if button in BB_IN:
        flags.append(True)
    elif button in BB_OUT:
        flags.append(False)
    qty = node.get("quantity", node.get("stock", node.get("onHand")))
    try:
        qty_n = None if qty is None or qty == "" else float(qty)
    except (TypeError, ValueError):
        qty_n = None
    if qty_n is not None and qty_n <= 0:
        return False
    if True in flags:
        return True
    if flags:
        return False
    return None


def _bb_price(data: Any) -> Optional[float]:
    for node in _walk_new_only(data):
        if not isinstance(node, dict):
            continue
        current = node.get("currentPrice")
        if isinstance(current, dict):
            price = clean_price(current.get("price") if current.get("price") is not None else current.get("priceString"))
            if price is not None:
                return price
        for key in ("currentPrice", "salePrice", "regularPrice", "price"):
            if isinstance(node.get(key), (int, float, str)):
                price = clean_price(node.get(key))
                if price is not None and key != "price":
                    return price
        if "currentPrice" not in node and isinstance(node.get("price"), (int, float, str)):
            # A bare price on a store or offer node, not an arbitrary nested amount.
            if _bb_store_id(node) or "sku" in node:
                price = clean_price(node.get("price"))
                if price is not None:
                    return price
    return None


def _bb_seller_ok(data: Any) -> Optional[bool]:
    names = []
    for node in _walk_new_only(data):
        if not isinstance(node, dict):
            continue
        for key in ("sellerName", "soldBy", "seller"):
            value = node.get(key)
            if isinstance(value, dict):
                value = value.get("name")
            if isinstance(value, str) and value.strip():
                names.append(value.strip().lower())
    if not names:
        return True
    if any(name in {"best buy", "bestbuy", "bestbuy.com"} or name.startswith("best buy") for name in names):
        return True
    return False


def _bb_is_new(node: dict[str, Any]) -> Optional[bool]:
    return _condition_is_new(node.get("condition") or node.get("itemCondition") or "")


def parse_bestbuy_stores(data: Any, meta: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per Austin-area store for a new Best Buy SKU.

    In stock only for pickup or in-store of a new Best Buy unit at most $5
    over list. Open-box branches are ignored. A store with no availability
    in the payload is unknown, not out of stock.
    """
    wanted = {store["id"]: store for store in BESTBUY_STORES}
    grouped: dict[str, list[dict[str, Any]]] = {store_id: [] for store_id in wanted}
    nodes = _walk_new_only(data) if isinstance(data, (dict, list)) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        store_id = _bb_store_id(node)
        if store_id in grouped:
            grouped[store_id].append(node)
    price = _bb_price(data)
    seller_ok = _bb_seller_ok(data)
    rows = []
    for store in BESTBUY_STORES:
        store_meta = bestbuy_store_meta(meta, store)
        found = grouped[store["id"]]
        if not found:
            rows.append(blank_row(store_meta, price=price, note="store_missing"))
            continue
        if any(_bb_is_new(node) is False for node in found) and not any(
            _bb_is_new(node) is True for node in found
        ):
            rows.append(blank_row(store_meta, price=price, in_stock=False, ok=True, note="not_new"))
            continue
        available: Optional[bool] = None
        for node in found:
            if _bb_is_new(node) is False:
                continue
            flag = _bb_direct_available(node)
            if flag is True:
                available = True
                break
            if flag is False and available is None:
                available = False
        if seller_ok is False:
            rows.append(blank_row(store_meta, price=price, in_stock=False, ok=True, note="not_bestbuy"))
            continue
        if available is None:
            rows.append(blank_row(store_meta, price=price, note="unreadable"))
            continue
        if available is False:
            rows.append(blank_row(store_meta, price=price, in_stock=False, ok=True, note="not_in_store"))
            continue
        near = _near_list(price, float(meta["msrp"]))
        if near is None:
            rows.append(blank_row(store_meta, note="price_missing"))
            continue
        if not near:
            rows.append(
                blank_row(
                    store_meta,
                    price=price,
                    in_stock=False,
                    ok=True,
                    note=f"listed at {price} above list {meta['msrp']}",
                )
            )
            continue
        rows.append(blank_row(store_meta, price=price, in_stock=True, ok=True, note="pickup_or_instore"))
    return rows


def _bestbuy_store_url(sku: str) -> str:
    store_ids = ",".join(store["id"] for store in BESTBUY_STORES)
    return (
        "https://www.bestbuy.com/fulfillment/buy/v1/fulfillment"
        f"?skus={sku}&zip={BESTBUY_STORE_ZIPS}&storeIds={store_ids}"
    )


def check_bestbuy_stores() -> list[dict[str, Any]]:
    """Pickup and in-store at the Austin-area Best Buy stores. Not the national button."""
    rows = []
    for product in (BESTBUY_PRODUCTS[0], BESTBUY_SLIM):
        sku = product["sku"]
        try:
            result = http_request(
                _bestbuy_store_url(sku),
                headers={
                    "Accept": "application/json",
                    "Referer": "https://www.bestbuy.com/",
                },
            )
        except Exception as e:
            log(f"bestbuy {sku} failed: {type(e).__name__}")
            for store in BESTBUY_STORES:
                rows.append(blank_row(bestbuy_store_meta(product, store), note="error"))
            continue
        if result.status != 200:
            if result.error == "timeout" or result.status is None:
                note = "timeout"
            elif result.status in (401, 403, 418, 429, 435):
                note = f"http_{result.status}"
            else:
                note = f"http_{result.status or 'error'}"
            log(f"bestbuy {sku} {note}")
            for store in BESTBUY_STORES:
                rows.append(blank_row(bestbuy_store_meta(product, store), note=note))
            continue
        text = result.text()
        if _is_block_page(text):
            log(f"bestbuy {sku} blocked")
            for store in BESTBUY_STORES:
                rows.append(blank_row(bestbuy_store_meta(product, store), note="blocked"))
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            log(f"bestbuy {sku} bad_json")
            for store in BESTBUY_STORES:
                rows.append(blank_row(bestbuy_store_meta(product, store), note="bad_json"))
            continue
        rows.extend(parse_bestbuy_stores(payload, product))
    return rows


CHECKERS = {
    "playstation_direct": check_sony,
    "bestbuy": check_bestbuy,
    "target": check_target,
    TARGET_STORE_KEY: check_target_store,
    "walmart": check_walmart,
    "microcenter": check_microcenter,
    "bestbuy_store": check_bestbuy_stores,
}


def check_all() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, fn in CHECKERS.items():
        try:
            rows.extend(fn())
        except Exception as e:
            log(f"{name} failed: {type(e).__name__}")
            metas = {
                "playstation_direct": SONY_PRODUCTS,
                "bestbuy": BESTBUY_PRODUCTS,
                "target": TARGET_PRODUCTS,
                TARGET_STORE_KEY: [target_store_meta(m) for m in TARGET_PRODUCTS],
                "walmart": WALMART_PRODUCTS,
                "microcenter": MICROCENTER_PRODUCTS,
                "bestbuy_store": _bestbuy_store_products(),
            }[name]
            rows.extend(blank_row(m, note="error") for m in metas)
    return rows


def _row_id(row: dict[str, Any]) -> tuple:
    return (row["item"], row["source_key"], row["condition"], str(row.get("listing") or ""))


def confirm_hits(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Re-query only sources that reported in stock. A second miss is not a hit."""
    if not any(r.get("in_stock") is True for r in rows):
        return rows
    time.sleep(RECHECK_PAUSE)
    fresh: dict[tuple, dict[str, Any]] = {}
    for source_key in {r["source_key"] for r in rows if r.get("in_stock") is True}:
        try:
            checked = CHECKERS[source_key]()
        except Exception as e:
            log(f"recheck {source_key} failed: {type(e).__name__}")
            checked = []
        for row in checked:
            fresh[_row_id(row)] = row
    out = []
    for row in rows:
        if row.get("in_stock") is not True:
            out.append(row)
            continue
        second = fresh.get(_row_id(row))
        if second and second.get("in_stock") is True:
            second = dict(second)
            second["confirmed"] = True
            out.append(second)
            continue
        if second and second.get("in_stock") is False:
            second = dict(second)
            second["confirmed"] = False
            log(f"recheck dropped {row['product']} {row['retailer']} {row['condition']}")
            out.append(second)
            continue
        dropped = dict(row)
        dropped["in_stock"] = None
        dropped["ok"] = False
        dropped["confirmed"] = False
        dropped["note"] = "unconfirmed"
        log(f"recheck unconfirmed {row['product']} {row['retailer']} {row['condition']}")
        out.append(dropped)
    return out


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "products": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log(f"state load failed ({type(e).__name__}); starting fresh")
        return {"version": 1, "products": {}}
    if not isinstance(data, dict):
        return {"version": 1, "products": {}}
    products = data.get("products")
    if not isinstance(products, dict):
        products = {}
    return {"version": 1, "products": products}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def status_details(row: dict[str, Any]) -> str:
    condition = "certified refurbished" if row["condition"] == "refurb" else "new"
    note = row.get("note") or ("inStock" if row.get("in_stock") else "outOfStock")
    return f"{note}; {condition}"


def build_payload(row: dict[str, Any], checked_at: str) -> dict[str, Any]:
    return {
        "product": row["product"],
        "retailer": row["retailer"],
        "url": row["url"],
        "price": row.get("price"),
        "status": status_details(row),
        "timestamp": checked_at,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_webhook(payload: dict[str, Any]) -> bool:
    url = (os.environ.get("PS5_WEBHOOK_URL") or WEBHOOK_URL_DEFAULT).strip()
    token = (os.environ.get("PS5_WEBHOOK_KEY") or "").strip()
    label = f"product={payload['product']} retailer={payload['retailer']}"
    if not url:
        log(f"webhook skipped: url unset {label}")
        return False
    if not token:
        log(f"webhook skipped: PS5_WEBHOOK_KEY unset {label}")
        return False
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    # Header is built here and never logged.
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, */*",
            "Authorization": "Bearer " + token,
            "User-Agent": "ps5-stock-watch/1.0",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=REQUEST_TIMEOUT) as resp:
            code = resp.getcode()
            resp.read(4096)
    except urllib.error.HTTPError as e:
        log(f"webhook http_{e.code} {label}")
        try:
            e.read(256)
        except Exception:
            pass
        return False
    except Exception as e:
        log(f"webhook error {type(e).__name__} {label}")
        return False
    if code < 200 or code >= 300:
        log(f"webhook http_{code} {label}")
        return False
    log(f"webhook posted http={code} {label}")
    return True


def apply_alerts(
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    checked_at: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    """Notify on a confirmed in-stock row whose saved state is not already in stock.

    Unknown results keep the previous boolean so a timeout cannot look like a
    sell-out and re-arm the alert. A failed post leaves the previous boolean
    too, so the next check retries. Dry-run does not write state.
    """
    products = state.setdefault("products", {})
    notices = []
    for row in rows:
        key = state_key(row)
        prev = products.get(key) if isinstance(products.get(key), dict) else {}
        prev_in = prev.get("in_stock")
        current = row.get("in_stock")
        if current is True and row.get("confirmed") is not True:
            current = None
        should = current is True and prev_in is not True
        payload = build_payload(row, checked_at) if should else None
        sent = False
        if should and payload is not None and not dry_run:
            sent = post_webhook(payload)
        row["would_notify"] = bool(should)
        if dry_run and should:
            row["notify"] = "dry"
        elif sent:
            row["notify"] = "sent"
        elif should:
            row["notify"] = "failed"
        else:
            row["notify"] = ""
        if should:
            notices.append({"sent": sent, "dry_run": dry_run, "payload": payload})
        if dry_run:
            continue
        if should and sent:
            record = {"in_stock": True, "last_alert": checked_at}
        elif should:
            record = {"in_stock": prev_in, "last_alert": prev.get("last_alert")}
        elif current is None:
            record = {"in_stock": prev_in, "last_alert": prev.get("last_alert")}
        else:
            record = {"in_stock": current, "last_alert": prev.get("last_alert")}
        record["last_checked"] = checked_at
        products[key] = record
    return notices


def status_word(flag: Optional[bool]) -> str:
    if flag is True:
        return "in_stock"
    if flag is False:
        return "out_of_stock"
    return "unknown"


def state_path() -> Path:
    return Path(os.environ.get("PS5_STATE_PATH") or STATE_PATH_DEFAULT)


def persist_state(path: Path, state: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        return
    try:
        save_state(path, state)
    except OSError as e:
        log(f"state save failed: {type(e).__name__}")


def execute(state: dict[str, Any], dry_run: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    checked_at = iso_now()
    rows = confirm_hits(check_all())
    notices = apply_alerts(state, rows, checked_at, dry_run)
    summary = {
        "checked_at": checked_at,
        "dry_run": dry_run,
        "results": [
            {
                "product": r["product"],
                "retailer": r["retailer"],
                "condition": r["condition"],
                "url": r["url"],
                "price": r["price"],
                "in_stock": r["in_stock"],
                "status": status_word(r["in_stock"]),
                "note": r.get("note"),
                "confirmed": r.get("confirmed"),
                "would_notify": r.get("would_notify", False),
            }
            for r in rows
        ],
        "notifications": notices,
    }
    return summary, rows


def emit_oneshot(summary: dict[str, Any]) -> None:
    for r in summary["results"]:
        price = "" if r["price"] is None else f"{r['price']:.2f}"
        extra = " | would_notify" if r["would_notify"] else ""
        print(
            f"{r['product']} | {r['retailer']} | {r['condition']} | {r['status']} | {price} | {r['note']}{extra}",
            flush=True,
        )
    print(json.dumps(summary, indent=2), flush=True)


def run(dry_run: bool) -> dict[str, Any]:
    path = state_path()
    state = load_state(path)
    summary, _rows = execute(state, dry_run)
    persist_state(path, state, dry_run)
    emit_oneshot(summary)
    return summary


def _seconds_setting(name: str, default: float, ceiling: Optional[float] = None) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        log(f"{name} invalid; using {default:g}")
        return default
    if value < 1:
        log(f"{name} invalid; using {default:g}")
        return default
    if ceiling is not None and value > ceiling:
        log(f"{name} above {ceiling:g}; using {ceiling:g}")
        return ceiling
    return value


def format_iteration(checked_at: str, rows: list[dict[str, Any]]) -> str:
    parts = []
    for row in rows:
        status = status_word(row.get("in_stock"))
        notify = row.get("notify")
        if notify == "sent":
            status += "+alert"
        elif notify == "failed":
            status += "+alert_failed"
        elif notify == "dry":
            status += "+would_alert"
        parts.append(f"{row['product']}/{row['retailer']}/{row['condition']}={status}")
    return checked_at + " " + " ".join(parts)


def run_loop(dry_run: bool) -> int:
    """Check until the budget is spent. State stays in `state` across passes.

    Source and iteration failures are logged and do not end the loop. The
    state file is rewritten after each pass so the Actions cache step can
    publish the latest copy when this process exits.
    """
    budget = _seconds_setting("PS5_LOOP_SECONDS", float(LOOP_BUDGET_SECONDS), float(LOOP_BUDGET_SECONDS))
    interval = _seconds_setting("PS5_INTERVAL_SECONDS", float(LOOP_INTERVAL_SECONDS))
    path = state_path()
    state = load_state(path)
    persist_state(path, state, dry_run)
    deadline = time.monotonic() + budget
    iterations = 0
    log(f"{iso_now()} loop start interval={interval:g}s budget={budget:g}s")
    while time.monotonic() < deadline:
        iterations += 1
        started = time.monotonic()
        try:
            summary, rows = execute(state, dry_run)
            log(format_iteration(summary["checked_at"], rows))
        except Exception as e:
            log(f"{iso_now()} iteration failed: {type(e).__name__}")
        persist_state(path, state, dry_run)
        next_start = started + interval
        now = time.monotonic()
        if next_start >= deadline or now >= deadline:
            break
        delay = next_start - now
        if delay > 0:
            time.sleep(delay)
    log(f"{iso_now()} loop end iterations={iterations}")
    return iterations


def env_dry_run() -> bool:
    return os.environ.get("PS5_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}


def main() -> int:
    parser = argparse.ArgumentParser(description="PS5 Slim Disc / Pro restock checker")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print status and skip the webhook. Does not update alert state.",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Check every 3 minutes for about 5h45m, then exit so Actions can chain.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Check once and exit. This is the default.",
    )
    args = parser.parse_args()
    dry_run = args.dry_run or env_dry_run()
    if args.loop and not args.once:
        run_loop(dry_run)
    else:
        run(dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
