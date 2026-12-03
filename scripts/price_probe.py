"""Probe whether Firecrawl-rendered detail pages reveal prices for 'Check site' events.

Read-only research tool: samples events whose price is unknown, fetches each
detail page through Firecrawl, and reports which extraction tier finds a price.
It never writes to data/. Needs FIRECRAWL_API_KEY; without it nothing is fetched.
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bs4 import BeautifulSoup  # noqa: E402

from scripts.firecrawl_client import FirecrawlClient  # noqa: E402
from scripts.ticket_evidence import structured_offers  # noqa: E402

PRICE_TEXT_RE = re.compile(
    r"(?:€\s?\d+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?\s?(?:€|EUR|Euro))", re.IGNORECASE
)
SOLD_OUT_RE = re.compile(r"ausverkauft|ausgebucht|sold[\s-]*out", re.IGNORECASE)
EVENTIM_RE = re.compile(r'"priceNumber":\s*([0-9.]+)')


def jsonld_blocks(soup: BeautifulSoup) -> list:
    blocks = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            blocks.append(json.loads(tag.string or ""))
        except (TypeError, ValueError):
            continue
    return blocks


def analyse(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    offers = structured_offers(jsonld_blocks(soup), url)
    amounts = sorted({o["amount_eur"] for o in offers if o.get("amount_eur") is not None})
    eventim = sorted({float(x) for x in EVENTIM_RE.findall(html)})
    text = soup.get_text(" ", strip=True)
    snippets = [
        text[max(0, m.start() - 40): m.end() + 25] for m in PRICE_TEXT_RE.finditer(text)
    ][:4]
    tier = (
        "jsonld" if amounts else "eventim_json" if eventim else "text" if snippets else "none"
    )
    return {
        "url": url,
        "tier": tier,
        "jsonld_amounts": amounts,
        "eventim_amounts": eventim,
        "text_snippets": snippets,
        "sold_out": bool(SOLD_OUT_RE.search(text)),
        "html_bytes": len(html),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="data/events_scored.json")
    parser.add_argument("--per-host", type=int, default=2)
    parser.add_argument("--pause", type=float, default=8.0, help="seconds between calls (Firecrawl rate limit)")
    parser.add_argument("--max-fetches", type=int, default=40)
    parser.add_argument("--out", default="price_probe_report.json")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    client = FirecrawlClient()
    if not client.enabled:
        print("FIRECRAWL_API_KEY not set; nothing to do")
        return 1

    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    events = data if isinstance(data, list) else data["events"]
    by_host = defaultdict(list)
    for event in events:
        if event.get("price_label") == "Check site" and event.get("has_detail_link"):
            by_host[urlparse(event["url"]).netloc].append(event["url"])

    rng = random.Random(7)
    picks = []
    for host, urls in sorted(by_host.items()):
        picks += rng.sample(sorted(set(urls)), min(args.per_host, len(set(urls))))
    picks = picks[: args.max_fetches]

    report = []
    for url in picks:
        html = client.scrape_html(url)
        time.sleep(args.pause)
        row = analyse(html, url) if html else {"url": url, "tier": "fetch_failed"}
        report.append(row)
        print(f"{urlparse(url).netloc:32} {row['tier']:12} "
              f"{row.get('jsonld_amounts') or row.get('eventim_amounts') or row.get('text_snippets', '')[:1]}")

    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = defaultdict(lambda: defaultdict(int))
    for row in report:
        summary[urlparse(row["url"]).netloc][row["tier"]] += 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
