"""Resolve prices for events that would otherwise be published as "Check site".

Tiers, cheapest first, stopping at the first that yields an amount:

1. Eventim webshop JSON (``priceCategoryInfos``) - embedded in the static HTML of
   ticket shops such as ticket.deutschestheater.de, so no browser is needed.
2. schema.org JSON-LD ``offers`` scoped to the page's own Event node (never the
   Organization or related-event cards). A price of 0 is ignored unless the
   page text also says the event is free: Rausgegangen emits ``price: 0`` with
   only a ``validFrom``.
3. Berlin Bühnen's "Tickets 36 Euro ermäßigt 22 Euro" block.

Pages are fetched with a plain GET first; a 403/empty answer falls back to
Firecrawl, which is paced and capped because the plan allows ~40 requests/min.
Everything is opt-in (``max_fetches`` defaults to 0) and fail-closed: a page
that cannot be read leaves the event exactly as it was.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
PLAIN_TIMEOUT = 20
FIRECRAWL_PAUSE = 8.0  # seconds; keeps a run under the per-minute limit
PLAIN_PAUSE = 0.5

FREE_TEXT_RE = re.compile(
    r"eintritt\s+frei|freier\s+eintritt|kostenlos|free\s+(?:admission|entry)|gratis",
    re.IGNORECASE,
)
REDUCED_RE = re.compile(r"ermäßig|ermassig|reduced|concession", re.IGNORECASE)
STUDENT_RE = re.compile(r"schül|stud|azubi|student", re.IGNORECASE)
BUEHNEN_TOKEN_RE = re.compile(r"(ermäßigt\s*)?(\d+(?:[.,]\d{1,2})?)\s*Euro", re.IGNORECASE)


def is_shop_url(url: str) -> bool:
    parsed = urlparse(url or "")
    return (
        "eventim.webshop" in (url or "")
        or parsed.netloc.startswith("ticket.")
        or parsed.netloc.endswith("ticketlodge.de")
    )


def _kind(label: str) -> str:
    if STUDENT_RE.search(label):
        return "student"
    if REDUCED_RE.search(label):
        return "reduced"
    return "regular"


def _offer(kind: str, amount: float, source: str, url: str, observed_at: Any,
           *, label: str = "", maximum: Optional[float] = None,
           availability: str = "unknown") -> Dict[str, Any]:
    return dict(kind=kind, amount_eur=amount, price_max=amount if maximum is None else maximum,
                eligibility=label if kind != "regular" else "", availability=availability,
                evidence_url=url, observed_at=observed_at, source=source)


# --- tier 1: Eventim webshop ------------------------------------------------

def parse_eventim(html: str, url: str, observed_at: Any = None) -> List[Dict[str, Any]]:
    marker = '"priceCategoryInfos":['
    start = html.find(marker)
    if start < 0:
        return []
    try:
        categories, _ = json.JSONDecoder().raw_decode(html[start + len(marker) - 1:])
    except ValueError:
        return []
    offers: List[Dict[str, Any]] = []
    for category in categories:
        availability = "available" if category.get("available") else "sold_out"
        tiers = category.get("dl") or []
        for tier in tiers:
            try:
                amount = int(str(tier.get("price"))) / 100.0
            except (TypeError, ValueError):
                continue
            label = str(tier.get("title") or "")
            offers.append(_offer(_kind(label), amount, "eventim_shop", url, observed_at,
                                 label=label, availability=availability))
        if not tiers and isinstance(category.get("priceNumber"), (int, float)):
            offers.append(_offer("regular", float(category["priceNumber"]), "eventim_shop",
                                 url, observed_at, availability=availability))
    return offers


# --- tier 2: JSON-LD, scoped to the Event node ---------------------------------

def _event_nodes(node: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _event_nodes(item)
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if any(isinstance(k, str) and k.endswith("Event") for k in kinds):
            yield node
        for key in ("@graph", "subEvent"):
            if key in node:
                yield from _event_nodes(node[key])


def parse_jsonld(soup: BeautifulSoup, text: str, url: str,
                 observed_at: Any = None) -> tuple[List[Dict[str, Any]], List[str]]:
    """Return (offers with an amount, ticket-shop URLs advertised by offers)."""
    from scripts.ticket_evidence import structured_offers

    offers: List[Dict[str, Any]] = []
    shop_urls: List[str] = []
    page_says_free = bool(FREE_TEXT_RE.search(text))
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (TypeError, ValueError):
            continue
        for event in _event_nodes(data):
            raw = event.get("offers")
            for entry in raw if isinstance(raw, list) else [raw]:
                if isinstance(entry, dict) and entry.get("url"):
                    link = urljoin(url, str(entry["url"]))
                    if is_shop_url(link) and link not in shop_urls:
                        shop_urls.append(link)
            for offer in structured_offers(raw, url, observed_at):
                if offer.get("amount_eur") is None:
                    continue
                if offer["amount_eur"] == 0 and not page_says_free:
                    continue
                offers.append(offer)
    return offers, shop_urls


# --- tier 3: Berlin Bühnen --------------------------------------------------

def parse_buehnen(text: str, url: str, observed_at: Any = None) -> List[Dict[str, Any]]:
    if "berlin-buehnen.de" not in url:
        return []
    start = text.find("Tickets")
    if start < 0:
        return []
    offers: List[Dict[str, Any]] = []
    for match in BUEHNEN_TOKEN_RE.finditer(text[start:start + 160]):
        amount = float(match.group(2).replace(",", "."))
        kind = "reduced" if match.group(1) else "regular"
        offers.append(_offer(kind, amount, "detail_text", url, observed_at,
                             label="ermäßigt" if match.group(1) else ""))
    return offers


# --- orchestration -----------------------------------------------------------

def parse_detail(html: str, url: str, observed_at: Any = None) -> Dict[str, Any]:
    """Offers found on one page plus any ticket-shop pages worth following."""
    eventim = parse_eventim(html, url, observed_at)
    if eventim:
        return {"offers": eventim, "follow": []}
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ", strip=True)
    offers, shop_urls = parse_jsonld(soup, text, url, observed_at)
    if not offers:
        offers = parse_buehnen(text, url, observed_at)
    return {"offers": offers, "follow": shop_urls}


class Fetcher:
    """Plain GET first, Firecrawl as the capped fallback."""

    def __init__(self, max_fetches: int, max_firecrawl: int, client: Any = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.max_fetches = max_fetches
        self.max_firecrawl = max_firecrawl
        self.client = client
        self.sleep = sleep
        self.fetches = 0
        self.firecrawl_calls = 0
        self.cache: Dict[str, Optional[str]] = {}

    def exhausted(self) -> bool:
        return self.fetches >= self.max_fetches

    def get(self, url: str) -> Optional[str]:
        if url in self.cache:
            return self.cache[url]
        if self.exhausted():
            return None
        self.fetches += 1
        html = self._plain(url)
        if html is None and self.client is not None and getattr(self.client, "enabled", False) \
                and self.firecrawl_calls < self.max_firecrawl:
            self.firecrawl_calls += 1
            html = self.client.scrape_html(url)
            self.sleep(FIRECRAWL_PAUSE)
        self.cache[url] = html
        return html

    def _plain(self, url: str) -> Optional[str]:
        try:
            response = requests.get(url, headers={"User-Agent": USER_AGENT,
                                                  "Accept-Language": "de,en;q=0.8"},
                                    timeout=PLAIN_TIMEOUT)
        except requests.exceptions.RequestException as exc:
            logger.info("plain GET failed for %s: %s", url, exc)
            return None
        self.sleep(PLAIN_PAUSE)
        if response.status_code != 200 or not response.text.strip():
            return None
        return response.text


def candidate_urls(event: Dict[str, Any]) -> List[str]:
    """Detail pages worth trying, ticket shops first (they carry real prices)."""
    urls = [event.get("url") or ""]
    urls += [a for a in event.get("alternate_source_urls") or [] if is_shop_url(a)]
    urls = [u for u in dict.fromkeys(urls) if u and u != event.get("source_url")]
    return sorted(urls, key=lambda u: not is_shop_url(u))


def resolve_event(event: Dict[str, Any], fetcher: Fetcher, observed_at: Any = None) -> bool:
    """Attach offers found on the event's detail pages. True when any were added."""
    queue = candidate_urls(event)
    seen = set()
    while queue and not fetcher.exhausted():
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        html = fetcher.get(url)
        if not html:
            continue
        found = parse_detail(html, url, observed_at)
        if found["offers"]:
            event["offers"] = found["offers"]
            # Keep the row's own price in step so scoring and the price cap see it.
            event["price"] = min(o["amount_eur"] for o in found["offers"])
            return True
        queue = [u for u in found["follow"] if u not in seen] + queue
    return False


def resolve_prices(events: List[Dict[str, Any]], max_fetches: int = 0, max_firecrawl: int = 50,
                   client: Any = None, observed_at: Any = None,
                   sleep: Callable[[float], None] = time.sleep) -> Dict[str, int]:
    """Fill ``offers`` in place for unpriced events; returns counters for the run log."""
    stats = {"candidates": 0, "resolved": 0, "fetches": 0, "firecrawl_calls": 0}
    if max_fetches <= 0:
        return stats
    fetcher = Fetcher(max_fetches, max_firecrawl, client, sleep)
    for event in events:
        if event.get("price") is not None or event.get("offers") or not event.get("has_detail_link"):
            continue
        stats["candidates"] += 1
        if fetcher.exhausted():
            break
        if resolve_event(event, fetcher, observed_at):
            stats["resolved"] += 1
    stats["fetches"], stats["firecrawl_calls"] = fetcher.fetches, fetcher.firecrawl_calls
    return stats
