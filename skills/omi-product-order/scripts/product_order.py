#!/usr/bin/env python3
"""Use a buyer's OmniCart session to order and hand off to desktop Agent Pay."""

import argparse
import json
import os
import shutil
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(path, *, auth=False, post=False, body=None):
    origin = os.environ.get("OMNICART_ORDER_BASE_URL", "http://127.0.0.1:8006").rstrip("/")
    parsed = urlsplit(origin)
    loopback = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parsed.hostname or parsed.username is not None or parsed.path or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not loopback)):
        raise ValueError("OMNICART_ORDER_BASE_URL must be an HTTPS or loopback origin")
    headers = {"Accept": "application/json"}
    if auth:
        token = os.environ.get("OMNICART_ORDER_SESSION_TOKEN")
        if not token:
            raise ValueError("Set OMNICART_ORDER_SESSION_TOKEN using the buyer's existing session")
        headers["Authorization"] = "Bearer " + token
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    req = Request(origin + path, data=payload, headers=headers, method="POST" if post else "GET")
    with build_opener(NoRedirect).open(req, timeout=15) as response:
        return json.load(response)


def order_view(order):
    view = {key: order.get(key) for key in (
        "order_id", "status", "amount_fen", "mode", "items", "expired", "cancel_requested", "trade_no",
    )}
    view["shipping_region"] = {
        key: order["address"].get(key) for key in ("province", "city", "district")
    } if order.get("address") else None
    return view


def handoff(path):
    cli = shutil.which("alipay-bot")
    if not cli or (os.name == "nt" and not cli.lower().endswith(".exe")):
        raise ValueError("Install the official alipay-bot CLI in the Agent host first")
    order = request(path + "/confirm", auth=True, post=True, body={"confirmed": True})
    if order["status"] != "pending":
        return order_view(order)
    url = order.get("checkout_url") or ""
    parsed = urlsplit(url)
    gateways = {"production": "openapi.alipay.com", "sandbox": "openapi-sandbox.dl.alipaydev.com"}
    gateway = gateways.get(order["mode"])
    if not gateway or (parsed.scheme, parsed.netloc, parsed.path) != ("https", gateway, "/gateway.do"):
        raise ValueError("Order has no supported Alipay cashier URL. Check the original order before retrying.")
    amount = order["amount_fen"]
    titles = "、".join(item["title"] for item in order["items"])
    cli_env = {key: value for key, value in os.environ.items() if key != "OMNICART_ORDER_SESSION_TOKEN"}
    try:
        result = subprocess.run([
            cli, "trigger-payment-signal", "--json", "--payment-link", url,
            "--merchant-info", f"欧米 {titles}"[:200], "--amount", f"{amount // 100}.{amount % 100:02d}",
        ], capture_output=True, check=True, timeout=30, env=cli_env)
        response = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("Alipay handoff could not be confirmed. Check the original order before retrying.") from None
    link = response.get("paymentLink") if isinstance(response, dict) else None
    if not isinstance(link, str) or not link.strip():
        raise ValueError("Alipay returned no paymentLink. Check the original order before retrying.")
    return {"order_id": order["order_id"], "paymentLink": link}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("search").add_argument("keyword")
    commands.add_parser("product").add_argument("product_id")
    purchase = commands.add_parser("quote")
    purchase.add_argument("product_id")
    purchase.add_argument("--sku")
    purchase.add_argument("--quantity", type=int, choices=range(1, 100), default=1, metavar="1-99")
    for command in ("handoff", "status", "refresh"):
        sub = commands.add_parser(command)
        sub.add_argument("order_id", type=UUID)
        if command == "handoff":
            sub.add_argument("--confirmed", action="store_true", required=True)
    args = parser.parse_args()
    base = "/api/cart-payments/orders"
    try:
        if args.command == "search":
            result = request("/api/products?" + urlencode({"keyword": args.keyword, "page_size": 8}))
            result = [{key: item[key] for key in ("product_id", "title", "price")} for item in result["items"]]
        elif args.command == "product":
            result = request("/api/products/" + quote(args.product_id, safe=""))
            if "product_id" not in result:
                raise ValueError("Product not found")
            result = {key: result[key] for key in ("product_id", "title", "price", "skus")}
        elif args.command == "quote":
            result = order_view(request(base, auth=True, post=True, body={"purchase": {
                "product_id": args.product_id, "sku_id": args.sku, "quantity": args.quantity,
            }}))
        else:
            path = f"{base}/{args.order_id.hex}"
            if args.command == "handoff":
                result = handoff(path)
            elif args.command == "refresh":
                result = order_view(request(path + "/refresh", auth=True, post=True))
            else:
                result = order_view(request(path, auth=True))
    except HTTPError as exc:
        detail = exc.reason
        try:
            detail = json.load(exc).get("detail", detail)
        except (ValueError, AttributeError):
            pass
        parser.exit(1, f"OmniCart HTTP {exc.code}: {detail}\n")
    except URLError:
        parser.exit(1, "OmniCart request failed. Check connectivity and the original order.\n")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
