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


def test_berlin_buehnen_adapter_accepts_en_schedule_paths():
    html = """
    <hylo-router-link class="event-list-item"
      href="/en/schedule/opening-tanznacht-forum-2026/events/380061/">
      <time datetime="2026-12-04 18:00"></time>
      <h3>Opening: Tanznacht Forum 2026</h3>
      <div slot="end">
        <h4>Tanzfabrik Berlin STAGE</h4>
        <h3>Opening: Tanznacht Forum 2026</h3>
      </div>
    </hylo-router-link>
    """
    rows = official_programme_cards(
        html, "https://www.berlin-buehnen.de/en/schedule?date=2026-12-04&starttime=18:00"
    )
    assert rows is not None and len(rows) == 1
    assert rows[0]["title"] == "Opening: Tanznacht Forum 2026"
    assert rows[0]["date"] == "2026-12-04"
    assert rows[0]["time"] == "18:00"
    assert rows[0]["venue"] == "Tanzfabrik Berlin STAGE"
    assert rows[0]["url"] == "https://www.berlin-buehnen.de/en/schedule/opening-tanznacht-forum-2026/events/380061/"


def test_date_horizon_14_days_weekday_evening_and_weekend_full(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from scripts import generic_event_scraper as scraper

    assert scraper.MAX_HORIZON_DAYS == 14

    calls = []

    def fake_scrape(url):
        calls.append(url)
        q = parse_qs(urlsplit(url).query)
        day = q["date"][0]
        is_evening = q.get("starttime") == ["18:00"]
        if is_evening:
            return [
                {
                    "title": f"Evening Show {day}",
                    "date": day,
                    "time": "19:30",
                    "price": None,
                    "category": "",
                    "description": "",
                    "url": f"https://www.berlin-buehnen.de/en/schedule/evening-{day}/events/1/",
                    "venue": "Berliner Ensemble",
                    "source_url": url,
                },
                {
                    "title": f"Shared 18:00 Show {day}",
                    "date": day,
                    "time": "18:00",
                    "price": None,
                    "category": "",
                    "description": "",
                    "url": f"https://www.berlin-buehnen.de/en/schedule/shared-{day}/events/2/",
                    "venue": "Volksbühne",
                    "source_url": url,
                },
            ]
        return [
            {
                "title": f"Matinee {day}",
                "date": day,
                "time": "14:00",
                "price": None,
                "category": "",
                "description": "",
                "url": f"https://www.berlin-buehnen.de/en/schedule/matinee-{day}/events/3/",
                "venue": "Schaubühne",
                "source_url": url,
            },
            {
                "title": f"Shared 18:00 Show {day}",
                "date": day,
                "time": "18:00",
                "price": None,
                "category": "",
                "description": "",
                "url": f"https://www.berlin-buehnen.de/en/schedule/shared-{day}/events/2/",
                "venue": "Volksbühne",
                "source_url": url,
            },
        ]

    monkeypatch.setattr(scraper, "scrape", fake_scrape)
    # 2026-12-03 is a Thursday; 14-day horizon spans Dec 3 .. Dec 17 (15 dates):
    # Weekends in range: Dec 5 (Sat), Dec 6 (Sun), Dec 12 (Sat), Dec 13 (Sun) -> 4 weekend days
    # Weekdays in range: 11 weekdays -> 11*1 + 4*2 = 19 fetches total.
    events = scraper.scrape_date_horizon(
        "https://www.berlin-buehnen.de/en/schedule",
        days=14,
        start_day=date(2026, 12, 3),
        weekday_evening_param="starttime=18:00",
    )

    assert len(calls) == 19
    by_day = {}
    for u in calls:
        q = parse_qs(urlsplit(u).query)
        by_day.setdefault(q["date"][0], []).append(q.get("starttime", [None])[0])

    assert len(by_day) == 15
    for day_str, starttimes in by_day.items():
        if date.fromisoformat(day_str).weekday() >= 5:
            assert starttimes == [None, "18:00"], f"Weekend {day_str} should fetch full + evening"
        else:
            assert starttimes == ["18:00"], f"Weekday {day_str} should fetch evening only"

    # 11 weekdays * 2 evening events + 4 weekends * 3 unique events (shared 18:00 deduped) = 34
    assert len(events) == 34
    assert {e["source_url"] for e in events} == {"https://www.berlin-buehnen.de/en/schedule"}


def test_eventon_berlin_only_filters_other_cities_and_recovers_venues():
    from scripts.generic_event_scraper import _from_eventon

    records = [
        {
            "title": {"rendered": "Heideglühen #44"},
            "link": "https://www.theclubmap.com/events/heidegluehen-44/",
            "content": {"rendered": "<p>Techno in Berlin</p>"},
            "meta": {"evcal_srow": "1796486400", "_evcal_location_name": "", "_evcal_location_city": ""},
            "event_type": [995],
            "_embedded": {
                "wp:term": [
                    [{"taxonomy": "event_location", "name": "Heideglühen"}],
                    [{"taxonomy": "event_type", "slug": "berlin-party", "name": "BERLIN PARTY TIPS"}],
                ]
            },
        },
        {
            "title": {"rendered": "YOTO x AFRO HEAT"},
            "link": "https://www.theclubmap.com/events/yoto-afro-heat/",
            "content": {"rendered": "<p>Party</p>"},
            "meta": {"evcal_srow": "1796486400", "_evcal_location_name": "", "_evcal_location_city": ""},
            "event_type": [1018],
            "_embedded": {
                "wp:term": [
                    [{"taxonomy": "event_location", "name": "YOTO"}],
                    [{"taxonomy": "event_type", "slug": "hamburg-party", "name": "HAMBURG"}],
                ]
            },
        },
        {
            "title": {"rendered": "Pimpernel All Night Long"},
            "link": "https://www.theclubmap.com/events/pimpernel/",
            "content": {"rendered": "<p>Club night</p>"},
            "meta": {"evcal_srow": "1796486400", "_evcal_location_name": "Pimpernel", "_evcal_location_city": "München"},
            "event_type": [995],
            "_embedded": {"wp:term": []},
        },
    ]

    events = _from_eventon(
        records,
        "https://www.theclubmap.com/berlin-techno-partys/",
        berlin_only=True,
        berlin_type_ids=[995],
    )
    assert len(events) == 1
    assert events[0]["title"] == "Heideglühen #44"
    assert events[0]["venue"] == "Heideglühen"
