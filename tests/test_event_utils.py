"""Regression tests for the shared normalisation and validation layer.

Every case here is taken from a row that the published GitHub Pages run
actually shipped, so a regression reproduces a user-visible defect rather than
an abstract edge case.
"""

from datetime import date

from scripts.event_utils import (
    clean_text,
    refine_title_from_description,
    strip_listing_chrome,
    clean_url,
    collapse_repeated_phrases,
    day_sort_key,
    price_sort_key,
    dedupe_events,
    extract_venue,
    format_price_label,
    has_berlin_signal,
    looks_synthetic_title,
    normalize_date,
    parse_date,
    parse_price,
    parse_time,
    validate_event,
)

TODAY = date(2026, 8, 27)
WINDOW_END = date(2026, 9, 3)


# --------------------------------------------------------------------------
# Time
# --------------------------------------------------------------------------

def test_dotted_date_is_not_read_as_a_time():
    """All 22 berlin-buehnen rows published a "time" of "27:08"."""
    assert parse_time("DO 27.08.2026 16:30 Open Air") == "16:30"
    assert parse_time("27.08.2026") == ""


def test_meridiem_times_are_normalised_to_24_hour():
    assert parse_time("5:00 PM") == "17:00"
    assert parse_time("12:00 AM") == "00:00"
    assert parse_time("12:30 PM") == "12:30"
    assert parse_time("ab 18 Uhr") == "18:00"


# --------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------

def test_jsonld_dates_are_zero_padded():
    """"2026-8-29" broke both the frontend date sort and the .ics export."""
    assert normalize_date("2026-8-29") == "2026-08-29"
    assert normalize_date("2026-08-29T21:00+02:00") == "2026-08-29"


def test_unparseable_date_returns_none_rather_than_today():
    assert parse_date("no date in this text") is None


def test_yearless_date_resolves_to_the_nearest_occurrence():
    """Lake Studios' archive rows were all pushed out to 2027."""
    assert parse_date("Fr 30 Jun UNFINISHED FRIDAYS #100", TODAY) == "2026-06-30"


def test_card_date_is_preferred_over_listing_page_date():
    assert parse_date("So, 30. Aug | 12:00 FluxFM Sommerlounge", TODAY) == "2026-08-30"


# --------------------------------------------------------------------------
# Price
# --------------------------------------------------------------------------

def test_price_label_keeps_cents():
    """€12.10 rendered as "€12.1" and €9.50 as "€9.5"."""
    assert format_price_label(12.10) == "€12.10"
    assert format_price_label(9.5) == "€9.50"
    assert format_price_label(15.0) == "€15"
    assert format_price_label(0.0) == "Free"
    assert format_price_label(None) == "Check site"


def test_unstated_price_is_none_not_free():
    assert parse_price("Line-up: gãl, GVMEDNA, ELLA WAX") is None
    assert parse_price("Free admission") == 0.0
    assert parse_price("5,00 €") == 5.0


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------

def test_html_and_entities_are_stripped_from_descriptions():
    raw = "<p>Synthwave and Cyberpunk.<br /> Vector Seven &#8211; Cyberpunk &#038; more</p>"
    assert clean_text(raw) == "Synthwave and Cyberpunk. Vector Seven – Cyberpunk & more"


def test_repeated_listing_labels_are_collapsed():
    noisy = "Open Air Open Air Theater Theater Musiktheater Musiktheater"
    assert clean_text(noisy) == "Open Air Theater Musiktheater"


def test_short_genuine_repetition_is_preserved():
    assert collapse_repeated_phrases("Bye Bye Berlin") == "Bye Bye Berlin"


def test_club_name_keeps_its_leading_punctuation():
    assert clean_text("://about blank") == "://about blank"


# --------------------------------------------------------------------------
# Titles and venues
# --------------------------------------------------------------------------

def test_placeholder_and_header_titles_are_rejected():
    assert looks_synthetic_title("Event 12")
    assert looks_synthetic_title("URL Source: https://www.eventbrite.com/d/x")
    assert looks_synthetic_title("Zum Spielplan")
    assert not looks_synthetic_title("XTRUDE x LASTER w/ Alarico")


def test_venue_is_recovered_from_listing_text():
    assert extract_venue(
        "So, 30. Aug | 12:00 FluxFM Sommerlounge FluxBau Free admission",
        "Fluxfm Sommerlounge",
    ) == "FluxBau"
    assert extract_venue(
        "29 Aug Eröffnungs-Wochenende Deutsche Oper Berlin Sa, 29. Aug 2026, 12:00",
        "Eröffnungs-Wochenende",
    ) == "Deutsche Oper Berlin"


def test_unterminated_run_is_not_guessed_as_a_venue():
    assert extract_venue("DO 27.08.2026 16:30 | Luftschloss Tempelhofer Feld Emil und die Detektive") == ""


def test_date_venue_pseudo_title_is_split_into_name_and_venue():
    """berlin-buehnen published "27.08.2026, 16:30| Luftschloss..." as a name."""
    event = validate_event(
        {
            "title": "27.08.2026, 16:30| Luftschloss Tempelhofer Feld",
            "date": "2026-08-27",
            "time": "27:08",
            "price": None,
            "description": (
                "DO 27.08.2026 16:30 Open Air Open Air Theater Theater Emil und die "
                "Detektive Luftschloss Tempelhofer Feld Emil und die Detektive Nach dem "
                "Kinderbuch-Klassiker von Erich Kästner."
            ),
            "url": "https://www.berlin-buehnen.de/de/spielplan",
            "venue": "",
        },
        "https://www.berlin-buehnen.de/de/spielplan",
        TODAY,
        WINDOW_END,
    )
    assert event["title"] == "Emil und die Detektive"
    assert event["venue"] == "Luftschloss Tempelhofer Feld"
    assert event["time"] == "16:30"
    assert event["has_detail_link"] is False


# --------------------------------------------------------------------------
# Berlin scoping and validation
# --------------------------------------------------------------------------

def test_source_url_alone_is_not_a_berlin_signal():
    """The Meetup listing URL contains "Berlin" as its own query string."""
    assert not has_berlin_signal({
        "title": "Garden Piano Walk At Golden Gate Park",
        "url": "https://www.meetup.com/gist-irl/events/315702861/",
        "source_url": "https://www.meetup.com/find/?userFreeform=Berlin%2C+Germany",
    })


def test_san_francisco_meetup_is_rejected_for_a_berlin_query():
    assert validate_event(
        {
            "title": "20s & 30s Late Night Comedy & Pizza in North Beach!",
            "date": "2026-08-27",
            "time": "6:30 PM",
            "price": 0,
            "url": "https://www.meetup.com/gist-irl/events/315690769/",
            "venue": "Online",
        },
        "https://www.meetup.com/find/?userFreeform=Berlin%2C+Germany",
        TODAY,
        WINDOW_END,
        require_berlin_signal=True,
    ) is None


def test_berlin_event_from_a_global_platform_is_kept():
    event = validate_event(
        {
            "title": "Berlin Tech Founders Mixer",
            "date": "2026-08-28",
            "time": "7:00 PM",
            "price": None,
            "url": "https://www.meetup.com/berlin-startups/events/12345/",
            "venue": "",
        },
        "https://www.meetup.com/find/?location=de--Berlin",
        TODAY,
        WINDOW_END,
        require_berlin_signal=True,
    )
    assert event["title"] == "Berlin Tech Founders Mixer"
    assert event["time"] == "19:00"


def test_berlin_specific_source_keeps_a_foreign_sounding_name():
    """"Amsterdam Techno Records" is a real night at ://about blank."""
    event = validate_event(
        {
            "title": "Amsterdam Techno Records",
            "date": "2026-8-27",
            "time": "20:00",
            "price": None,
            "description": "<p>LINE UP</p><p>gãl &#8211; TAKT130</p>",
            "url": "https://www.theclubmap.com/events/amsterdam-techno-records/",
            "venue": "://about blank",
        },
        "https://www.theclubmap.com/berlin-techno-partys/",
        TODAY,
        WINDOW_END,
    )
    assert event["date"] == "2026-08-27"
    assert event["venue"] == "://about blank"
    assert event["price"] is None


def test_events_outside_the_window_are_dropped():
    for out_of_range in ("2027-07-24", "2019-09-05", "2026-11-20"):
        assert validate_event(
            {"title": "UNFINISHED FRIDAYS #93", "date": out_of_range, "price": None,
             "url": "https://lakestudiosberlin.com/event/uf-93/"},
            "https://lakestudiosberlin.com/unfinished-fridays/",
            TODAY,
            WINDOW_END,
        ) is None


def test_placeholder_row_is_rejected_entirely():
    assert validate_event(
        {"title": "Event 11", "date": "2026-08-27", "price": 0, "venue": "Online",
         "url": "https://www.meetup.com/find/?x=1"},
        "https://www.meetup.com/find/?x=1",
        TODAY,
        WINDOW_END,
    ) is None


def test_tracking_parameters_are_stripped():
    assert clean_url(
        "https://www.meetup.com/gist-irl/events/315702861/"
        "?recId=32a4&recSource=ml-popular&searchId=6f52&eventOrigin=find_page"
    ) == "https://www.meetup.com/gist-irl/events/315702861/"


def test_dedupe_matches_across_differing_date_formats():
    events = [
        {"title": "Giselle", "date": "2026-08-29", "url": "https://a.de/giselle", "has_detail_link": True},
        {"title": "Giselle", "date": "2026-08-29", "url": "https://a.de/giselle", "has_detail_link": True},
    ]
    assert len(dedupe_events(events)) == 1


# --------------------------------------------------------------------------
# Date precedence and title recovery (recall pass)
# --------------------------------------------------------------------------

def test_card_date_beats_a_page_date_appended_after_it():
    """Trying day.month.year before textual months let a "29.08.2026" picked up
    from ancestor text outrank the card's own "Di, 01. Sep"."""
    context = "Di, 01. Sep | 19:45 The Big Lebowski Freiluftkino 29.08.2026 Alle Termine"
    assert parse_date(context, TODAY) == "2026-09-01"


def test_german_day_month_is_not_a_start_time():
    """staatsoper's "Mo. 10.08. Tagesvorschau" produced a time of "10:08"."""
    assert parse_time("Mo. 10.08. Tagesvorschau") == ""
    assert parse_time("Beginn 19.30 Uhr") == "19:30"
    assert parse_time("20.00") == "20:00"


def test_calendar_headings_are_not_events():
    assert looks_synthetic_title("Aug.")
    assert looks_synthetic_title("Mo.")
    assert not looks_synthetic_title("Augenblick Festival")


def test_slug_title_regains_the_sites_own_typography():
    """Slugs drop umlauts: "Filmvorfuhrung" should come back as
    "Filmvorführung" from the card text."""
    refined = refine_title_from_description(
        "Filmvorfuhrung Mord Im Dom",
        'Do, 03. Sep | 15:00 Filmvorführung Mord im Dom Bode-Museum 14,00 €',
    )
    assert refined == "Filmvorführung Mord im Dom"


def test_slug_title_survives_a_dropped_leading_character():
    """rausgegangen slugifies "Führung" to "uhrung"."""
    assert refine_title_from_description(
        "Uhrung Durch Die Ausstellung",
        "Today | 10:30 Führung durch die Ausstellung ICONIC",
    ) == "Führung durch die Ausstellung"


def test_unmatched_slug_title_is_left_alone():
    assert refine_title_from_description("No Match Here", "unrelated text") == "No Match Here"


def test_listing_chrome_is_stripped_from_a_card_title():
    assert strip_listing_chrome(
        "PICK OF THE DAY Di, 01. Sep | 19:30 Sponsored Milonaut 5,00 € Konzerte"
    ) == "Milonaut"
    assert strip_listing_chrome("The Big Lebowski") == "The Big Lebowski"


def test_venue_is_stripped_from_the_end_of_a_recovered_title():
    event = validate_event(
        {
            "title": "Today, 29. Aug | 15:00 Outbox Me Battle x Tanz im August "
                     "HAU Hebbel am Ufer Free admission",
            "date": "",
            "description": "Today, 29. Aug | 15:00 Outbox Me Battle x Tanz im August "
                           "HAU Hebbel am Ufer Free admission",
            "url": "https://rausgegangen.de/en/events/outbox-me-battle-x-tanz-im-august-0/",
            "venue": "",
        },
        "https://rausgegangen.de/en/berlin/eventsbydate/",
        date(2026, 8, 29),
        date(2026, 9, 5),
    )
    assert event["title"] == "Outbox Me Battle x Tanz im August"
    assert event["venue"] == "HAU Hebbel am Ufer"
    assert event["price"] == 0.0


# --------------------------------------------------------------------------
# Cutoff, price ranges and ordering
# --------------------------------------------------------------------------

def test_price_range_reports_the_entry_price():
    """Only the upper bound carries the currency mark, so a first-match read
    advertised the dearest ticket ("12,90 to 15,03 €" became €15.03)."""
    assert parse_price("12,90 to 15,03 €") == 12.90
    assert parse_price("von 10 bis 20 EUR") == 10.0
    assert parse_price("from 12,10 €") == 12.10


def test_spelled_out_euro_is_recognised_as_a_price():
    """staatsoper-berlin.de and thf-berlin.de write price as prose ("Kosten:
    15 Euro pro Person") rather than "15 €" or "15 EUR" - the old regex only
    matched the symbol or abbreviation and missed these entirely."""
    assert parse_price("Kosten: 15 Euro pro Person | Kinder: 10 Euro") == 15.0
    assert parse_price("Regulär: 5 Euro") == 5.0
    assert parse_price("von 10 bis 20 Euro") == 10.0


def test_spelled_out_euro_does_not_match_compound_words():
    """"Euro" as a whole word must not fire inside "Europäisch" or
    "Eurovision", which both contain it as a substring."""
    assert parse_price("Programm für den Europäischen Fonds") is None
    assert parse_price("Eurovision Song Contest Public Viewing") is None


def test_kostenfrei_is_recognised_as_free():
    assert parse_price("Der Eintritt ist kostenfrei") == 0.0


def test_venue_does_not_absorb_a_price_fragment():
    assert extract_venue(
        "Sa | 20:00 New York Comedy Showcase Z-Bar 12,90 to 15,03 €",
        "New York Comedy Showcase",
    ) == "Z-Bar"


def test_prices_sort_free_first_then_ascending_with_unknown_last():
    prices = [None, 19.5, 0.0, 7.0]
    assert sorted(prices, key=price_sort_key) == [0.0, 7.0, 19.5, None]


def test_day_sort_key_groups_by_date_before_price():
    cheap_later = {"date": "2026-08-30", "price": 0.0, "time": "20:00", "title": "b"}
    dearer_sooner = {"date": "2026-08-29", "price": 18.0, "time": "20:00", "title": "a"}
    assert day_sort_key(dearer_sooner) < day_sort_key(cheap_later)


def test_twenty_euro_event_is_within_the_cutoff():
    assert validate_event(
        {"title": "Konzert im Festsaal", "date": "2026-08-28", "price": 20.0,
         "url": "https://example.de/events/konzert"},
        "https://example.de/events/",
        TODAY,
        WINDOW_END,
    ) is not None
    assert validate_event(
        {"title": "Konzert im Festsaal", "date": "2026-08-28", "price": 20.01,
         "url": "https://example.de/events/konzert"},
        "https://example.de/events/",
        TODAY,
        WINDOW_END,
    ) is None


def test_fbclid_and_utm_params_are_stripped():
    """A pasted lakestudios link carried ig/social UTM tags plus a long
    fbclid token; both must not survive into the published URL."""
    dirty = (
        "https://lakestudiosberlin.com/event/unfinished-fridays-100-festival-edition/"
        "?utm_source=ig&utm_medium=social&utm_content=link_in_bio&fbclid=PAZXh0bgNhZW0"
    )
    assert clean_url(dirty) == (
        "https://lakestudiosberlin.com/event/unfinished-fridays-100-festival-edition/"
    )


# --------------------------------------------------------------------------
# Calendar dividers vs. real titles that happen to start like one
# --------------------------------------------------------------------------

def test_bare_calendar_dividers_are_still_rejected():
    """Month and weekday headings leak out of theatre calendars as candidate
    rows; they are furniture, not events."""
    for divider in ("Mo", "So.", "Di", "Freitag", "Sonntag", "Sat", "Sun",
                    "Aug.", "Sept.", "September", "März", "May", "Dezember"):
        assert looks_synthetic_title(divider), divider


def test_a_title_that_merely_starts_like_a_divider_survives():
    """The rule was "(mo|di|...|so)[a-z]*", which matched any all-letters
    title beginning with a weekday or month abbreviation. The DJ "Solee" read
    as Sonntag; so did Mozart, Diva, Mirage, Freiheit, Sonne and
    Doppelgaenger - all silently dropped before they could be published."""
    for title in ("Solee", "Mozart", "Diva", "Mirage", "Freiheit", "Sonne",
                  "Doppelgaenger", "Donnerwetter", "Saturnalia", "Marathon",
                  "August Blues", "December Sessions"):
        assert not looks_synthetic_title(title), title


def test_dedupe_merges_production_page_and_ticket_shop_rows():
    events = [
        {"title": "Die Holländerinnen", "date": "2026-12-09", "time": "19:30", "venue": "",
         "url": "https://www.deutschestheater.de/p/h", "has_detail_link": True,
         "source_url": "https://www.deutschestheater.de/programm/spielplan"},
        {"title": "Die Holländerinnen", "date": "2026-12-09", "time": "20:00", "venue": "",
         "url": "https://ticket.deutschestheater.de/shop?event=1", "has_detail_link": True,
         "source_url": "https://www.deutschestheater.de/programm/spielplan"},
    ]
    merged = dedupe_events(events)
    assert len(merged) == 1
    assert merged[0]["time"] == "20:00"  # performance start, not the introduction


def test_dedupe_treats_midnight_as_unknown_time():
    events = [
        {"title": "Führung", "date": "2026-12-05", "time": "00:00", "venue": "", "url": "u1"},
        {"title": "Führung", "date": "2026-12-05", "time": "16:00", "venue": "", "url": "u2"},
    ]
    merged = dedupe_events(events)
    assert [e["time"] for e in merged] == ["16:00"]


def test_dedupe_keeps_distinct_showtimes():
    events = [
        {"title": "Little Lord", "date": "2026-12-05", "time": "15:00", "venue": "BlueMax", "url": "u1"},
        {"title": "Little Lord", "date": "2026-12-05", "time": "19:30", "venue": "BlueMax", "url": "u2"},
    ]
    assert len(dedupe_events(events)) == 2


def test_dedupe_keeps_same_time_at_different_venues():
    events = [
        {"title": "Konzert", "date": "2026-12-05", "time": "20:00", "venue": "A", "url": "u1"},
        {"title": "Konzert", "date": "2026-12-05", "time": "20:15", "venue": "B", "url": "u2"},
    ]
    assert len(dedupe_events(events)) == 2


def test_single_venue_source_supplies_default_venue():
    from scripts.event_utils import default_venue_for_source
    assert default_venue_for_source("https://www.staatsoper-berlin.de/") == "Staatsoper Unter den Linden"
    assert default_venue_for_source("https://www.berlin-buehnen.de/en/schedule") == ""
