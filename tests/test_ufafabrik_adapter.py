"""Tests for the ufaFabrik Drupal calendar Spielplan adapter and month boundary scraping."""

from datetime import date

from bs4 import BeautifulSoup

from scripts import generic_event_scraper as scraper
from scripts.event_utils import validate_events
from scripts.official_source_adapters import official_programme_cards, ufafabrik_cards
from scripts.ticket_evidence import enrich_evidence

SOURCE = "https://ufafabrik.de/spielplan.html"

SAMPLE_UFA_HTML = """
<html><body>
<main>
<table class="calendar-view-table calendar-view-month">
  <tbody>
    <tr>
      <td class="is-future saturday" data-calendar-view-day="12" data-calendar-view-month="12" data-calendar-view-year="26">
        <div class="calendar-view-day">
          <time class="calendar-view-day__number" datetime="2026-12-12CET00:00:00">12. Dezember</time>
          <ul class="calendar-view-day__rows">
            <li class="calendar-view-day__row">
              <div class="views-field-fieldset-1">
                <div class="views-field-field-time"><div class="field-content">20:00</div></div>
                <div class="views-field-field-venue"><div class="field-content">Varieté Salon</div></div>
                <div class="views-field-field-prices"><div class="field-content">
                  <div class="paragraph--type--event-price">
                    <div class="field--name-field-name">Vorverkauf</div>
                    <div class="field--name-field-value" content="18.00">€18,00</div>
                  </div>
                  <div class="paragraph--type--event-price">
                    <div class="field--name-field-name">Studenten</div>
                    <div class="field--name-field-value" content="12.00">€12,00</div>
                  </div>
                </div></div>
              </div>
              <div class="views-field-field-teaser-image">
                <picture>
                  <source media="all and (min-width: 1025px)" srcset="/sites/default/files/trio.jpg 1x" />
                  <img src="/sites/default/files/trio-small.jpg" alt="Trio Tihai" />
                </picture>
              </div>
              <div class="views-field-field-genre"><div class="field-content">Record-Release-Konzert</div></div>
              <div class="views-field-title"><span class="field-content"><a href="/veranstaltung/40100/trio-tihai">Trio Tihai</a></span></div>
              <div class="views-field-field-subtitle"><div class="field-content">Ein Abend im Salon</div></div>
              <div class="event-actions"><div class="buy-tickets"><a href="/node/1/booking">Karten kaufen</a></div></div>
            </li>
            <li class="calendar-view-day__row">
              <div class="views-field-fieldset-1">
                <div class="views-field-field-time"><div class="field-content">12:00</div></div>
                <div class="views-field-field-venue"><div class="field-content">Überdachte Freiluftbühne</div></div>
                <div class="views-field-field-prices"><div class="field-content">
                  <div class="paragraph--type--event-price">
                    <div class="field--name-field-name">Eintritt</div>
                    <div class="field--name-field-value" content="0.00">Frei</div>
                  </div>
                </div></div>
              </div>
              <div class="views-field-field-genre"><div class="field-content">Konzert</div></div>
              <div class="views-field-title"><span class="field-content"><a href="/veranstaltung/40984/winter-sound">Winter Sound</a></span></div>
              <div class="event-actions"></div>
            </li>
          </ul>
        </div>
      </td>
      <td class="is-future sunday" data-calendar-view-day="20" data-calendar-view-month="12" data-calendar-view-year="26">
        <div class="calendar-view-day">
          <time class="calendar-view-day__number" datetime="2026-12-20CET00:00:00">20. Dezember</time>
          <ul class="calendar-view-day__rows">
            <li class="calendar-view-day__row">
              <div class="views-field-fieldset-1">
                <div class="views-field-field-time"><div class="field-content">19:00</div></div>
                <div class="views-field-field-venue"><div class="field-content">Varieté Salon</div></div>
                <div class="views-field-field-prices"><div class="field-content">
                  <div class="paragraph--type--event-price">
                    <div class="field--name-field-name">Eintritt</div>
                    <div class="field--name-field-value" content="20.00">€20,00</div>
                  </div>
                </div></div>
              </div>
              <div class="views-field-title"><span class="field-content"><a href="/veranstaltung/40200/jane-mumford">Fällt leider aus! - Jane Mumford</a></span></div>
              <div class="event-actions"><div class="sold-out">Fällt aus</div></div>
            </li>
          </ul>
        </div>
      </td>
    </tr>
  </tbody>
</table>
</main>
</body></html>
"""


def test_ufafabrik_adapter_extracts_exact_times_venues_offers_images_and_cancellations():
    rows = official_programme_cards(SAMPLE_UFA_HTML, SOURCE)
    assert rows is not None and len(rows) == 3

    trio, free_ev, cancelled = rows
    assert trio["title"] == "Trio Tihai"
    assert trio["date"] == "2026-12-12"
    assert trio["time"] == "20:00"
    assert trio["venue"] == "ufaFabrik | Varieté Salon"
    assert trio["url"] == "https://ufafabrik.de/veranstaltung/40100/trio-tihai"
    assert trio["price"] == 12.0
    assert trio["image_url"] == "https://ufafabrik.de/sites/default/files/trio.jpg"
    assert [o["kind"] for o in trio["offers"]] == ["regular", "student"]
    assert all(o["availability"] == "available" for o in trio["offers"])

    assert free_ev["title"] == "Winter Sound"
    assert free_ev["price"] == 0.0
    enriched_free = enrich_evidence(free_ev)
    assert enriched_free["price_status"] == "free"
    assert enriched_free["free_admission_confirmed"] is True

    assert cancelled["event_status"] == "cancelled"
    assert enrich_evidence(cancelled)["event_status"] == "cancelled"

    # Full scrape_document pipeline produces zero heuristic price-tier junk rows.
    scraped = scraper.scrape_document(SAMPLE_UFA_HTML, SOURCE, "fixture")
    assert [r["title"] for r in scraped] == ["Trio Tihai", "Winter Sound", "Fällt leider aus! - Jane Mumford"]
    kept, _ = validate_events(scraped, SOURCE, date(2026, 12, 11), date(2026, 12, 25))
    assert len(kept) == 3
    assert all(r["has_detail_link"] for r in kept)


def test_ufafabrik_window_fetches_next_month_across_year_boundary(monkeypatch):
    seen_urls = []

    def fake_scrape(url):
        seen_urls.append(url)
        if url.endswith("202701"):
            return [
                {
                    "title": "Neujahrskonzert",
                    "date": "2027-01-03",
                    "time": "19:00",
                    "venue": "ufaFabrik | Theatersaal",
                    "url": "https://ufafabrik.de/veranstaltung/99999/neujahr",
                    "source_url": url,
                    "price": 15.0,
                }
            ]
        return [
            {
                "title": "Dezember Konzert",
                "date": "2026-12-28",
                "time": "20:00",
                "venue": "ufaFabrik | Varieté Salon",
                "url": "https://ufafabrik.de/veranstaltung/99998/dezember",
                "source_url": url,
                "price": 15.0,
            }
        ]

    monkeypatch.setattr(scraper, "scrape", fake_scrape)
    merged = scraper._scrape_ufafabrik_window(SOURCE, date(2026, 12, 24), date(2027, 1, 7))
    assert seen_urls == [SOURCE, "https://ufafabrik.de/program/202701"]
    assert len(merged) == 2
    assert all(ev["source_url"] == SOURCE for ev in merged)


def test_ufafabrik_cards_returns_none_when_calendar_table_absent():
    assert ufafabrik_cards(BeautifulSoup("<html><body><p>None</p></body></html>", "lxml"), SOURCE) is None
