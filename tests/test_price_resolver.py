import json
from pathlib import Path

from scripts.price_resolver import (
    Fetcher, candidate_urls, parse_detail, resolve_prices,
)

FIXTURES = Path(__file__).parent / "fixtures"
SHOP = "https://ticket.deutschestheater.de/eventim.webshop/webticket/shop?event=22136"


def page(url_html):
    return lambda self, url: url_html.get(url)


def test_eventim_shop_json_gives_normal_and_student_prices():
    html = (FIXTURES / "eventim_shop_excerpt.html").read_text()
    found = parse_detail(html, SHOP)
    amounts = {(o["kind"], o["amount_eur"]) for o in found["offers"]}
    assert amounts == {("regular", 18.0), ("student", 9.0)}
    assert all(o["source"] == "eventim_shop" for o in found["offers"])


def _ld(offers, extra=""):
    data = {"@type": "Event", "name": "X", "offers": offers}
    return ('<html><script type="application/ld+json">' + json.dumps(data)
            + "</script><body>" + extra + "</body></html>")


def test_jsonld_zero_price_ignored_without_free_text():
    found = parse_detail(_ld({"@type": "Offer", "price": 0, "priceCurrency": "EUR"},
                             "CLOTHING SWAP ENTRY 8€"), "https://rausgegangen.de/e/")
    assert found["offers"] == []


def test_jsonld_zero_price_kept_when_page_says_free():
    found = parse_detail(_ld({"@type": "Offer", "price": 0, "priceCurrency": "EUR"},
                             "Eintritt frei"), "https://x.de/e/")
    assert [o["amount_eur"] for o in found["offers"]] == [0.0]


def test_jsonld_ignores_organization_offers():
    data = [{"@type": "Organization", "offers": {"price": 5, "priceCurrency": "EUR"}}]
    html = '<script type="application/ld+json">' + json.dumps(data) + "</script>"
    assert parse_detail(html, "https://x.de/e/")["offers"] == []


def test_jsonld_offer_url_to_shop_is_followed():
    html = _ld({"@type": "Offer", "url": SHOP, "availability": "https://schema.org/InStock"})
    found = parse_detail(html, "https://www.volksbuehne-berlin.de/p/")
    assert found["offers"] == [] and found["follow"] == [SHOP]


def test_berlin_buehnen_tickets_block():
    html = ("<html><body>Holzmarktstraße 33 10243 Berlin Tickets 36 Euro ermäßigt 22 Euro "
            "25 Euro ermäßigt 15 Euro</body></html>")
    offers = parse_detail(html, "https://www.berlin-buehnen.de/en/schedule/x/events/1/")["offers"]
    assert {(o["kind"], o["amount_eur"]) for o in offers} == {
        ("regular", 36.0), ("reduced", 22.0), ("regular", 25.0), ("reduced", 15.0)}


def test_text_prices_are_not_scraped_on_other_hosts():
    html = "<html><body>You may also like €1.00 Vegan Potluck</body></html>"
    assert parse_detail(html, "https://www.meetup.com/g/events/1/")["offers"] == []


def test_candidate_urls_prefer_ticket_shop():
    event = {"url": "https://www.deutschestheater.de/p/x", "source_url": "https://www.deutschestheater.de/s",
             "alternate_source_urls": [SHOP, "https://www.deutschestheater.de/s"]}
    assert candidate_urls(event) == [SHOP, "https://www.deutschestheater.de/p/x"]


def test_resolver_is_off_by_default_and_fetches_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(Fetcher, "get", lambda self, url: called.append(url))
    events = [{"url": SHOP, "has_detail_link": True, "price": None}]
    assert resolve_prices(events)["fetches"] == 0 and not called


def test_resolver_fills_offers_and_price_and_follows_shop(monkeypatch):
    shop_html = (FIXTURES / "eventim_shop_excerpt.html").read_text()
    pages = {"https://www.volksbuehne-berlin.de/p/": _ld({"@type": "Offer", "url": SHOP}), SHOP: shop_html}
    monkeypatch.setattr(Fetcher, "get", lambda self, url: (setattr(self, "fetches", self.fetches + 1), pages.get(url))[1])
    events = [{"url": "https://www.volksbuehne-berlin.de/p/", "source_url": "https://www.volksbuehne-berlin.de/",
               "has_detail_link": True, "price": None}]
    stats = resolve_prices(events, max_fetches=5, sleep=lambda s: None)
    assert stats["resolved"] == 1 and events[0]["price"] == 9.0
    assert {o["amount_eur"] for o in events[0]["offers"]} == {18.0, 9.0}


def test_resolver_leaves_unreadable_pages_untouched(monkeypatch):
    monkeypatch.setattr(Fetcher, "get", lambda self, url: None)
    events = [{"url": SHOP, "has_detail_link": True, "price": None}]
    assert resolve_prices(events, max_fetches=3)["resolved"] == 0
    assert "offers" not in events[0] and events[0]["price"] is None


def test_fetch_budget_is_respected():
    f = Fetcher(max_fetches=1, max_firecrawl=0, sleep=lambda s: None)
    f._plain = lambda url: "<html></html>"
    f.get("https://a.de/1")
    assert f.get("https://a.de/2") is None and f.fetches == 1
