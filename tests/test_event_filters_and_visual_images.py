"""Comprehensive tests for keyword/title-price filters, community exclusions,
positive boosts, multidate collapsing, alias-jev visual image picking, and
community frontend behavior (.ics download + All matching removal).
"""

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.build_pages_site import build_site
from scripts.community_common import PRICE_STATUS_CONFIRMED_FREE, PRICE_STATUS_CONFIRMED_PAID
from scripts.community_issue import build_approved_issue, build_candidate_issue, build_reviewed_issue, public_latest
from scripts.community_prepare import discovery_pool
from scripts.community_select import selection_score
from scripts.event_filters import (
    community_exclusion_reason,
    filter_exclusion_reason,
    has_price_in_title,
    matched_excluded_keyword,
    matched_positive_keywords,
    positive_keyword_boost,
)
from scripts.jev_image_picker import enrich_events_with_jev_images, pick_best_image_with_jev
from scripts.score_events import collapse_multidate_events, exclusion_reason, score_and_filter_events, score_event

REPO = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 11)


def _ev(**overrides):
    base = {
        "title": "Sinfoniekonzert im Konzerthaus",
        "date": "2026-12-12",
        "time": "20:00",
        "price": 12.0,
        "description": "Klassisches Konzert in Mitte.",
        "venue": "Konzerthaus Berlin",
        "url": "https://example.de/events/konzert",
        "source_url": "https://example.de/programm",
        "has_detail_link": True,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Excluded keywords (all 37 across both batches, case-insensitive, title+desc)
# ---------------------------------------------------------------------------

ALL_EXCLUDED_SAMPLES = [
    ("markt", "Wintermarkt am Schloss", "Flohmarkt mit Musik"),
    ("karaoke", "KARAOKE Night Berlin", "Sing karaoke until late"),
    ("comedy", "English Comedy Night", "Standup comedy show"),
    ("lacht", "Berlin LACHT laut", "Heute lacht das Publikum"),
    ("slam", "Poetry Slam Berlin", "Offener Kalleslam Abend"),
    ("spiele", "Spieleabend im Kiez", "Brettspiele und Kartenspiele"),
    ("kneipe", "Klubkneipe am Freitag", "Gemütlicher Kneipenabend"),
    ("gay", "GAY Tea Dance", "Party for gay community"),
    ("work", "Afterwork Lounge", "Breathwork & Coworking evening"),
    ("flint", "FLINTA* Jam Session", "Only for FLINT participants"),
    ("run", "Sunday Run Club", "5k morning running meetup"),
    ("lesbian", "Lesbian Cinema Night", "Community lesbian meetup"),
    ("näh", "Näh-Café am Arnimplatz", "Gemeinsam Nähen und Reparieren"),
    ("sprachcafé", "Sprachcafé Deutsch B1", "Offenes Sprachcafe am Abend"),
    ("café", "Strick-Café am Nachmittag", "Kaffee im Nachbarschaftscafe"),
    ("ai", "AI Agents Meetup", "Building with ai tools"),
    ("series", "Winter Lecture Series", "Part of a monthly series"),
    ("quiz", "PUBQUIZ Special", "Bring friends for quiz night"),
    ("techno", "HARDTECHNO Rave", "Pure techno floor all night"),
    ("suche", "Schatzsuche durch Mitte", "Spurensuche in Berlin"),
    ("dating", "Speed Dating Berlin", "Evening dating event"),
    ("paar", "Paarzeit in Berlin", "Workshop für Paare"),
    ("bier", "Bierpong Turnier", "Großes Craftbier Tasting"),
    ("hike", "Grunewald Hike 18km", "Weekend hikers group"),
    ("supertalent", "Berliner Supertalent Show", "Supertalent Casting im Saal"),
    ("roma & sinti", "Berliner Roma & Sinti Festival", "Konzert der Sinti und Roma"),
    ("bingo", "CITY BINGO Tour", "Disco Bingo am Abend"),
    ("bb show", "THE BB SHOW 26", "Special bb-show night"),
    ("kirche", "Konzert in der Marienkirche", "Abendmusik in der Kirchengemeinde"),
    ("uwe", "Abend bei Uwe", "Uwe's Special Edition"),
    ("knitting", "Sunday Knitting Circle", "Relaxed knitting gathering"),
    ("glüh", "Winterglühen am Hof", "Glühweingarten ab 16 Uhr"),
    ("kippwoche", "Große Kippwoche", "BESTE Kippwoch Spezial"),
    ("tresor", "TRESOR Klubnacht", "Lineup im Tresor Keller"),
    ("club", "Social Reading Club", "New club event in town"),
    ("boxhopping", "Boxhopping Mondays", "Monthly box-hopping tour"),
    ("walk", "City Walk Charlottenburg", "Guided walking tour"),
]


@pytest.mark.parametrize("expected_kw,title_sample,desc_sample", ALL_EXCLUDED_SAMPLES)
def test_excluded_keywords_match_case_insensitively_in_title_and_description(
    expected_kw, title_sample, desc_sample
):
    assert matched_excluded_keyword(title_sample.upper(), "") == expected_kw
    assert matched_excluded_keyword(title_sample.lower(), "") == expected_kw
    assert matched_excluded_keyword("Unauffälliger Titel", desc_sample.upper()) == expected_kw
    assert matched_excluded_keyword("Unauffälliger Titel", desc_sample.lower()) == expected_kw
    assert exclusion_reason(_ev(title=title_sample)) == f"keyword:{expected_kw}"


@pytest.mark.parametrize(
    "safe_title,safe_desc",
    [
        ("Keramik Workshop für Anfänger", "Kreativer Mitmach-Workshop im Studio."),
        ("Fest im Mai", "Open Air Konzert in Friedrichshain. Details folgen."),
        ("Führung durch die Ausstellung", "Rundgang mit Brunch beim Rundfunk-Sinfonieorchester."),
        ("Sommer am Schlachtensee", "Abendkonzert unter freiem Himmel."),
        ("Berliner Festspiele: Hamlet", "Gastspiel der Kammerspiele mit großartigen Schauspielern."),
        ("Abend nach dem Roman von Hesse", "Aroma des Sommers auf der Bühne."),
        ("Richard Wagner: Die Walküre", "Große Oper im Opernhaus."),
        ("Konzert in der Nähe des Parks", "Ein näher betrachtetes Musikprogramm."),
        ("Besuche im Museum", "Für Besucher jeden Alters."),
        ("Der Barbier von Sevilla", "Neue Weine probieren nach der Oper."),
        ("INNOQ Technology Day", "Technische Vorträge zu moderner Software."),
        ("Ethik in der Kunst", "Podiumsdiskussion zu Kultur und Islam."),
    ],
)
def test_false_positive_words_are_not_filtered_out(safe_title, safe_desc):
    assert matched_excluded_keyword(safe_title, safe_desc) is None
    assert filter_exclusion_reason(_ev(title=safe_title, description=safe_desc)) is None


# ---------------------------------------------------------------------------
# Title-price filtering
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "priced_title",
    [
        "Eintritt €17,00",
        "BESTE Gezapftes 3 € bis 22 Uhr",
        "Charity Day Party Ab 11,01 €",
        "Konzert im Saal 15 EUR",
        "Special Night EUR 14",
        "Showcase $12 Entry",
        "Acoustic Night £10",
    ],
)
def test_titles_containing_prices_are_filtered_out(priced_title):
    assert has_price_in_title(priced_title) is True
    assert filter_exclusion_reason(_ev(title=priced_title)) == "title_price"
    assert exclusion_reason(_ev(title=priced_title)) == "title_price"


@pytest.mark.parametrize(
    "safe_title",
    ["1984", "68er Spätlese", "Free Yoga im Park", "Symphonie Nr. 9", "20 Jahre Jubiläum"],
)
def test_titles_without_explicit_currency_prices_survive(safe_title):
    assert has_price_in_title(safe_title) is False


# ---------------------------------------------------------------------------
# Community-only exclusions (tipi & theclubmap.com)
# ---------------------------------------------------------------------------

def test_tipi_and_theclubmap_excluded_from_community_only():
    tipi_ev = _ev(title="Pe Werner: Ne Prise Zimt", venue="TIPI AM KANZLERAMT")
    clubmap_ev = _ev(
        title="Subglow",
        url="https://www.theclubmap.com/events/subglow/",
        source_url="https://www.theclubmap.com/berlin-techno-partys/",
    )

    assert community_exclusion_reason(tipi_ev) == "community_location:tipi"
    assert community_exclusion_reason(clubmap_ev) == "community_provider:theclubmap.com"
    # General pipeline does not drop them for community-only rules.
    assert exclusion_reason(tipi_ev) is None
    assert exclusion_reason(clubmap_ev) is None

    kept_ev = _ev(title="Kammermusik im Palais", venue="Konzerthaus", url="https://example.de/e/1")
    pool = discovery_pool([tipi_ev, clubmap_ev, kept_ev], date(2026, 12, 7), date(2026, 12, 13))
    assert [e["title"] for e in pool] == ["Kammermusik im Palais"]


# ---------------------------------------------------------------------------
# Positive boost keywords
# ---------------------------------------------------------------------------

def test_positive_keywords_boost_personal_and_community_ranking():
    for kw, field_kwargs in [
        ("gestalten", {"title": "Gestalten mit Naturmaterial"}),
        ("live", {"title": "SYSTEM OLYMPIA *live"}),
        ("kulturquartier", {"title": "KONTEXT Abend", "venue": "silent green Kulturquartier"}),
        ("werk9", {"title": "Abendkonzert", "venue": "Werk9", "source_url": "https://werk9.de/kalender/"}),
        ("salon", {"title": "Abend im Roter Salon"}),
    ]:
        ev = _ev(**field_kwargs)
        assert kw in matched_positive_keywords(ev)
        assert positive_keyword_boost(ev) >= 18

    # "Olive" and "Alive" must NOT trigger "live".
    assert matched_positive_keywords(_ev(title="Olive Branch Alive Night", description="Alive music")) == []

    plain = _ev(title="Normales Abendprogramm", price=0.0, description="Eintritt frei", url="https://x.de/p")
    boosted = _ev(title="Abendprogramm im Salon", price=12.0, url="https://x.de/b")
    assert score_event(boosted, TODAY)["positive_boost"] == 18
    ordered = score_and_filter_events([plain, boosted], today=TODAY)
    assert [e["title"] for e in ordered] == ["Abendprogramm im Salon", "Normales Abendprogramm"]

    # Community selection also boosts matching events without importing score_events.
    c_plain = {
        "event_id": "ce-" + "0" * 24,
        "title": "Normales Treffen",
        "date": "2026-12-12",
        "time": "20:00",
        "venue": "Ort",
        "price_eur": 10.0,
        "price_status": PRICE_STATUS_CONFIRMED_PAID,
        "category": "culture",
        "description": "Beschreibung",
        "has_detail_link": True,
        "verification": {"status": "not_confirmed", "fields": {}},
    }
    c_boosted = dict(c_plain, event_id="ce-" + "1" * 24, title="Gestalten im Salon")
    assert selection_score(c_boosted) > selection_score(c_plain)


# ---------------------------------------------------------------------------
# Multi-date collapsing
# ---------------------------------------------------------------------------

def test_multidate_events_collapse_to_one_entry_with_additional_dates():
    raw = [
        _ev(
            title="La Bohème",
            date="2026-12-12",
            time="19:30",
            description="Ausverkauft · Oper",
            venue="Staatsoper Unter den Linden",
            url="https://staatsoper.de/boheme-12",
            image_url="",
        ),
        _ev(
            title="La Bohème",
            date="2026-12-16",
            time="19:30",
            description="Oper von Giacomo Puccini",
            venue="Staatsoper Unter den Linden",
            url="https://staatsoper.de/boheme-16",
            image_url="https://staatsoper.de/boheme.jpg",
        ),
        _ev(
            title="La Bohème",
            date="2026-12-19",
            time="19:30",
            description="Oper von Giacomo Puccini",
            venue="Staatsoper Unter den Linden",
            url="https://staatsoper.de/boheme-19",
            image_url="",
        ),
        # Generic title at two distinct venues stays separate per venue.
        _ev(
            title="Führung",
            date="2026-12-12",
            time="15:00",
            venue="Staatsoper Unter den Linden",
            url="https://staatsoper.de/tour-1",
        ),
        _ev(
            title="Führung",
            date="2026-12-12",
            time="16:00",
            venue="Deutsche Oper Berlin",
            url="https://deutscheoper.de/tour-1",
        ),
    ]
    scored = score_and_filter_events(raw, today=TODAY)
    boheme = [e for e in scored if e["title"] == "La Bohème"]
    assert len(boheme) == 1
    # Prefers earliest non-sold-out date (Dec 16) as primary and lists Dec 12 + Dec 19 in additional_dates.
    assert boheme[0]["date"] == "2026-12-16"
    assert boheme[0]["image_url"] == "https://staatsoper.de/boheme.jpg"
    assert [d["date"] for d in boheme[0]["additional_dates"]] == ["2026-12-12", "2026-12-19"]

    tours = [e for e in scored if e["title"] == "Führung"]
    assert len(tours) == 2

    # Community pipeline discovery_pool + issue + public_latest also collapse and preserve additional_dates.
    pool = discovery_pool(raw[:3], date(2026, 12, 7), date(2026, 12, 20))
    assert len(pool) == 1
    assert [d["date"] for d in pool[0]["additional_dates"]] == ["2026-12-16", "2026-12-19"]

    cand_issue = build_candidate_issue(
        [
            {
                **pool[0],
                "price_eur": 0.0,
                "price_status": PRICE_STATUS_CONFIRMED_FREE,
                "verification": {
                    "status": "matched",
                    "checked_at": "2026-12-10T10:00:00+01:00",
                    "official_source_url": "https://staatsoper.de/boheme-12",
                    "fields": {"title": "match", "date": "match", "time": "match", "venue": "match", "price": "match"},
                },
                "community": {"recommendation_reason": "Oper", "selection_score": 80, "price_priority": "free", "selection_status": "proposed"},
            }
        ],
        date(2026, 12, 7),
        date(2026, 12, 13),
        {},
    )
    reviewed = build_reviewed_issue(cand_issue, [{"event_id": pool[0]["event_id"], "decision": "approved"}])
    approved = build_approved_issue(reviewed, date(2026, 12, 7), date(2026, 12, 13))
    latest = public_latest(approved)
    assert [d["date"] for d in latest["events"][0]["additional_dates"]] == ["2026-12-16", "2026-12-19"]


# ---------------------------------------------------------------------------
# DuckDuckGo 10-image search + alias-clef (/v1/systemone) description picker
# ---------------------------------------------------------------------------

def test_jev_image_picker_queries_10_candidates_and_picks_visual_best(monkeypatch):
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.setenv("HELMHOLTZ_API_KEY", "test-helmholtz-key")
    monkeypatch.setenv("HELMHOLTZ_BASE_URL", "https://api.helmholtz-blablador.fz-juelich.de/v1")
    monkeypatch.setenv("JEV_MODEL", "alias-cleg")  # normalizes to alias-clef

    captured_calls = []

    def fake_search(title, count):
        assert count == 10
        return [
            {"image_url": f"https://img.example.de/{i}.jpg", "title": f"{title} {i}", "source": "duckduckgo"}
            for i in range(1, 11)
        ]

    def fake_prepare(cands, max_cands):
        return [
            {
                "image_url": c["image_url"],
                "title": c["title"],
                "source": "duckduckgo",
                "data_url": f"data:image/jpeg;base64,IMG{idx}",
            }
            for idx, c in enumerate(cands[:max_cands], start=1)
        ]

    class FakeTransport:
        def post(self, endpoint, headers, json, timeout):
            captured_calls.append((endpoint, headers, json))
            assert endpoint == "https://api.helmholtz-blablador.fz-juelich.de/v1/systemone"
            assert json["model"] == "alias-clef"
            assert json["state"]["event_description"] == "Puccini opera performance on the main stage."
            assert json["state"]["event_title"] == "La Bohème"
            assert len(json["images"]) == 10
            assert json["questions"]["best_image"]["type"] == "choice"
            assert len(json["questions"]["best_image"]["criteria"]) == 10
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {
                    "object": "structured_decision",
                    "model": "alias-clef",
                    "answers": {
                        "best_image": {
                            "type": "choice",
                            "choice": "7",
                            "confidence": 0.84,
                        }
                    },
                },
            )

    events = [
        {
            "title": "La Bohème",
            "description": "Puccini opera performance on the main stage.",
            "image_url": "",
        },
        {
            "title": "La Bohème",
            "description": "Puccini opera performance on the main stage.",
            "image_url": None,
        },  # duplicate title+description hits cache
        {"title": "Has Image", "image_url": "https://existing.example/p.jpg"},
    ]
    stats = enrich_events_with_jev_images(
        events,
        search_fn=fake_search,
        prepare_fn=fake_prepare,
        picker_fn=lambda t, cands, desc: pick_best_image_with_jev(
            t, cands, description=desc, transport=FakeTransport()
        ),
    )
    assert stats["status"] == "ok"
    assert stats["unique_titles_queried"] == 1
    assert stats["enriched"] == 2
    assert len(captured_calls) == 1
    assert events[0]["image_url"] == "https://img.example.de/7.jpg"
    assert events[0]["image_source"] == "jev_visual_search"
    assert events[0]["image_verified"] is True
    assert events[1]["image_url"] == "https://img.example.de/7.jpg"
    assert events[2]["image_url"] == "https://existing.example/p.jpg"


def test_jev_image_picker_handles_single_image_limit_fallback_and_missing_key(monkeypatch):
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.delenv("HELMHOLTZ_API_KEY", raising=False)
    monkeypatch.delenv("BLABLADOR_API_KEY", raising=False)
    monkeypatch.delenv("AGY_PROVIDER_API_KEY", raising=False)
    monkeypatch.delenv("JEV_MODEL", raising=False)
    monkeypatch.setattr("scripts.jev_image_picker._local_provider_config", lambda: {})

    ev = [{"title": "Konzert", "description": "Streichquartett am Abend.", "image_url": ""}]
    skipped = enrich_events_with_jev_images(ev)
    assert skipped["status"] == "skipped_no_key"
    assert ev[0]["image_url"] == ""

    cands = [
        {"image_url": f"https://img.example.de/{i}.jpg", "title": f"Cand {i}", "data_url": "data:image/jpeg;base64,AA"}
        for i in range(1, 4)
    ]

    class SingleImageOnlyTransport:
        def __init__(self):
            self.calls = 0

        def post(self, endpoint, headers, json, timeout):
            self.calls += 1
            assert endpoint == "https://api.helmholtz-blablador.fz-juelich.de/v1/systemone"
            assert json["model"] == "alias-clef"
            if len(json["images"]) > 1:
                return SimpleNamespace(status_code=400, text="At most 1 image per prompt allowed", json=lambda: {})
            prob_true = 0.92 if self.calls == 3 else 0.25  # 2nd candidate wins
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {
                    "answers": {
                        "fits_description": {
                            "type": "noul",
                            "answer": prob_true >= 0.5,
                            "probabilities": {"true": prob_true, "false": 1.0 - prob_true},
                            "confidence": max(prob_true, 1.0 - prob_true),
                        }
                    }
                },
            )

    picked = pick_best_image_with_jev(
        "Konzert",
        cands,
        description="Kammermusik mit Streichquartett im Saal.",
        api_key="test-key",
        base_url="https://api.helmholtz-blablador.fz-juelich.de/v1",
        transport=SingleImageOnlyTransport(),
    )
    assert picked is not None and picked["image_url"] == "https://img.example.de/2.jpg"


# ---------------------------------------------------------------------------
# Community HTML + JS frontend behavior (Pages artifact + Node execution)
# ---------------------------------------------------------------------------

def test_community_hides_all_matching_while_other_lanes_keep_it(tmp_path):
    site = tmp_path / "_site"
    scored = tmp_path / "events_scored.json"
    scored.write_text('{"count": 0, "events": []}', encoding="utf-8")
    report = build_site(REPO, site, scored_json=scored)
    assert report["ok"] is True

    comm_html = (site / "community" / "index.html").read_text(encoding="utf-8")
    assert "All matching events" not in comm_html
    assert 'id="selection"' not in comm_html
    assert 'href="#selection"' not in comm_html

    for slug in ("theater", "music", "tours"):
        lane_html = (site / slug / "index.html").read_text(encoding="utf-8")
        assert "All matching events" in lane_html
        assert 'id="selection"' in lane_html
        assert 'href="#selection"' in lane_html


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime required")
def test_community_js_exclusions_boosts_multidate_and_ics_download():
    js_path = (REPO / "community" / "assets" / "community.js").as_posix()
    script = f"""
global.window = {{ location: {{ href: "https://example.org/community/" }} }};
require({json.dumps(js_path)});
const api = global.window.BerlinCommunityLanes;

// 1. Community-only exclusions
if (!api.isExcludedFromCommunity({{ venue: "TIPI AM KANZLERAMT", title: "Show" }})) {{
  throw new Error("Expected Tipi to be excluded from community");
}}
if (!api.isExcludedFromCommunity({{ official_source_url: "https://www.theclubmap.com/berlin-techno-partys/", title: "Party" }})) {{
  throw new Error("Expected theclubmap.com to be excluded from community");
}}
if (api.isExcludedFromCommunity({{ venue: "Volksbühne", official_source_url: "https://volksbuehne-berlin.de/", title: "Theater" }})) {{
  throw new Error("Expected Volksbühne not to be excluded");
}}

// 2. Collapse multidate cards
const collapsed = api.collapseMultidateCards([
  {{ title: "Oper", date: "2026-12-12", time: "19:30", venue: "Haus", ticket_status: "sold_out" }},
  {{ title: "Oper", date: "2026-12-15", time: "19:30", venue: "Haus", ticket_status: "available", image_url: "https://x.de/img.jpg" }},
  {{ title: "Oper", date: "2026-12-18", time: "20:00", venue: "Haus", ticket_status: "available" }}
]);
if (collapsed.length !== 1 || collapsed[0].date !== "2026-12-15" || collapsed[0].additional_dates.length !== 2) {{
  throw new Error("Unexpected multidate collapse: " + JSON.stringify(collapsed));
}}

// 3. Positive keyword boost sorting
const sorted = api.sortCardsForDisplay([
  {{ title: "Normal Free", date: "2026-12-12", price_status: "confirmed_free", price_eur: 0, tags: ["general"], score: 80 }},
  {{ title: "Abend im Salon", date: "2026-12-18", price_status: "confirmed_paid", price_eur: 14, tags: ["general"], score: 65 }}
]);
if (sorted[0].title !== "Abend im Salon") {{
  throw new Error("Expected positive-boosted event first: " + JSON.stringify(sorted.map(x => x.title)));
}}

// 4. Per-card .ics builder (timed + all-day)
const timedIcs = api.buildEventICS({{
  title: "Abend im Salon, Berlin",
  date: "2026-12-12",
  time: "23:00",
  venue: "Roter Salon",
  district: "Mitte",
  recommendation_reason: "Live music; entry €10",
  event_url: "https://example.de/events/salon",
  additional_dates: [{{ date: "2026-12-19", time: "20:00" }}]
}});
if (!timedIcs.includes("BEGIN:VCALENDAR") || !timedIcs.includes("DTSTART;TZID=Europe/Berlin:20261212T230000") ||
    !timedIcs.includes("DTEND;TZID=Europe/Berlin:20261213T010000") || !timedIcs.includes("SUMMARY:Abend im Salon\\\\, Berlin")) {{
  throw new Error("Invalid timed ICS: " + timedIcs);
}}

const alldayIcs = api.buildEventICS({{ title: "Tag im Atelier", date: "2026-12-31", time: "" }});
if (!alldayIcs.includes("DTSTART;VALUE=DATE:20261231") || !alldayIcs.includes("DTEND;VALUE=DATE:20270101")) {{
  throw new Error("Invalid all-day ICS: " + alldayIcs);
}}

const fname = api.icsFilename({{ title: "Konzert im Salon!", date: "2026-12-12" }});
if (fname !== "konzert-im-salon-2026-12-12.ics") {{
  throw new Error("Unexpected ICS filename: " + fname);
}}
console.log("COMMUNITY_JS_OK");
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "COMMUNITY_JS_OK" in proc.stdout
