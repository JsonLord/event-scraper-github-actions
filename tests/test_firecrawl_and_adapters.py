"""Tests for Firecrawl client, Eventbrite adapter, and Rausgegangen 2026 card parsing."""
from datetime import date
from types import SimpleNamespace

import requests
from bs4 import BeautifulSoup

from scripts.firecrawl_client import FirecrawlClient
from scripts.official_source_adapters import eventbrite_cards, official_programme_cards
from scripts.raus_html import parse_listing


def test_firecrawl_client_skips_when_no_key(monkeypatch):
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    called = []

    def fail_post(*args, **kwargs):
        called.append(True)
        raise AssertionError("Should not call network when key is unset")

    monkeypatch.setattr(requests, "post", fail_post)
    client = FirecrawlClient()
    assert not client.enabled
    assert client.scrape_html("https://example.com") is None
    assert not called


def test_firecrawl_client_returns_html_on_200(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-key")

    def fake_post(endpoint, headers, json, timeout):
        assert headers["Authorization"] == "Bearer fc-test-key"
        assert json == {"url": "https://rausgegangen.de/test", "formats": ["html"]}
        return SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {"success": True, "data": {"html": "<html><body>Hello</body></html>"}},
        )

    monkeypatch.setattr(requests, "post", fake_post)
    client = FirecrawlClient()
    assert client.enabled
    assert client.scrape_html("https://rausgegangen.de/test") == "<html><body>Hello</body></html>"


def test_firecrawl_client_handles_http_and_network_errors(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-key")
    monkeypatch.setattr(
        requests,
        "post",
        lambda *a, **kw: SimpleNamespace(status_code=429, text="rate limit", json=lambda: {}),
    )
    assert FirecrawlClient().scrape_html("https://example.com") is None

    def raise_err(*a, **kw):
        raise requests.exceptions.Timeout("boom")

    monkeypatch.setattr(requests, "post", raise_err)
    assert FirecrawlClient().scrape_html("https://example.com") is None


def test_eventbrite_cards_extracts_relative_dates_venues_and_dedupes():
    html = """
    <html><body>
      <section class="discover-vertical-event-card">
        <a href="https://www.eventbrite.de/e/its-gonna-rain-tickets-2001888242623?aff=ebdssbdestsearch">
          <h3>It's Gonna Rain</h3>
        </a>
        <p>morgen um 20:00 + 1 mehr</p>
        <p>Berlin · English Theatre Berlin</p>
        <p>Ab 15,00 €</p>
      </section>
      <section class="discover-vertical-event-card">
        <a href="https://www.eventbrite.de/e/its-gonna-rain-tickets-2001888242623?aff=other">
          <h3>It's Gonna Rain</h3>
        </a>
        <p>morgen um 20:00</p>
        <p>Berlin · English Theatre Berlin</p>
      </section>
      <article>
        <a href="https://www.eventbrite.com/e/standup-comedy-tickets-12345">
          <h2>Berlin Comedy Night</h2>
        </a>
        <p>heute um 20:30</p>
        <p>Berlin · Zosch</p>
        <p>Kostenlos</p>
      </article>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    rows = eventbrite_cards(
        soup,
        "https://www.eventbrite.de/d/germany--berlin/events--this-week/",
        today=date(2026, 12, 3),
    )
    assert rows is not None
    assert len(rows) == 2

    first, second = rows
    assert first["title"] == "It's Gonna Rain"
    assert first["date"] == "2026-12-04"
    assert first["time"] == "20:00"
    assert first["venue"] == "English Theatre Berlin"
    assert first["price"] == 15.0
    assert first["url"] == "https://www.eventbrite.de/e/its-gonna-rain-tickets-2001888242623"

    assert second["title"] == "Berlin Comedy Night"
    assert second["date"] == "2026-12-03"
    assert second["time"] == "20:30"
    assert second["venue"] == "Zosch"
    assert second["price"] == 0.0


def test_official_programme_cards_dispatches_eventbrite():
    html = """
    <article>
      <a href="https://www.eventbrite.de/e/test-event-tickets-999">
        <h3>Test Concert</h3>
      </a>
      <p>Sa., 5. Dez., 19:00</p>
      <p>Berlin · Kulturhaus</p>
    </article>
    """
    rows = official_programme_cards(
        html, "https://www.eventbrite.de/d/germany--berlin/events--this-week/"
    )
    assert rows is not None and len(rows) == 1
    assert rows[0]["title"] == "Test Concert"
    assert rows[0]["venue"] == "Kulturhaus"


def test_raus_html_parses_span_h5_and_14_day_window():
    source_url = (
        "https://rausgegangen.de/en/berlin/eventsbydate/"
        "?city=berlin&start_date=2026-12-03&end_date=2026-12-17"
    )
    html = """
    <html><body>
      <div class="tile">
        <a class="event-tile" href="https://rausgegangen.de/en/events/winter-jazz-berlin-0/">
          <div class="tile-subgrid-text">
            <p><span class="font-bold">14. Dec |</span><span>20:00</span></p>
            <span class="h5">Winter Jazz Berlin</span>
          </div>
          <div class="tile-info">
            <p class="text-sm text-bw-medium">Silent Green</p>
            <p class="text-sm text-primary">Free admission</p>
          </div>
        </a>
      </div>
    </body></html>
    """
    events = parse_listing(html, source_url)
    assert len(events) == 1
    assert events[0]["title"] == "Winter Jazz Berlin"
    assert events[0]["date"] == "2026-12-14"
    assert events[0]["time"] == "20:00"
    assert events[0]["venue"] == "Silent Green"
