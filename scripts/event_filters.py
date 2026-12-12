#!/usr/bin/env python3
"""Shared content filters applied across all Berlin event pipelines.

Filters out events when:
1. The event title contains an explicit price (e.g. "Eintritt €17,00", "3 €",
   "Ab 11,01 €", "15 EUR", "10 Euro", "$12").
2. The event title or description matches any excluded keyword (case-insensitive),
   using smart word/compound boundaries so short English tokens ("AI", "run")
   do not falsely match inside unrelated words ("Mai", "Open Air", "Führung")
   and "work" does not drop participating "workshop" events.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# Explicit price expressions inside an event title. Requires a currency symbol
# or currency word paired with a number so years ("1984"), dates ("11.-13.12."),
# and free labels ("Free Yoga") are never mistaken for ticket-tier titles.
TITLE_PRICE_RE = re.compile(
    r"(?:"
    r"(?:€|\$|£)\s*\d+(?:[.,]\d{1,2})?"
    r"|\d+(?:[.,]\d{1,2})?\s*(?:€|\$|£)"
    r"|\b\d+(?:[.,]\d{1,2})?\s*(?:EUR|Euros?|CHF|USD)\b"
    r"|\b(?:EUR|Euros?|CHF|USD)\s*\d+(?:[.,]\d{1,2})?\b"
    r")",
    re.IGNORECASE,
)

# Ordered (canonical_keyword_label, compiled_regex) pairs matched against
# event title and description (case-insensitive across uppercase & lowercase).
EXCLUDED_KEYWORD_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("markt", re.compile(r"\b\w*markt\w*\b", re.IGNORECASE)),
    ("karaoke", re.compile(r"\b\w*karaoke\w*\b", re.IGNORECASE)),
    ("comedy", re.compile(r"\b\w*comedy\w*\b", re.IGNORECASE)),
    # Leading boundary keeps "Schlacht" / "Schlachtensee" from matching "lacht".
    ("lacht", re.compile(r"\blacht\w*\b", re.IGNORECASE)),
    # Exclude "Islam" / "islamisch" while catching "Slam", "Poetryslam", "Kalleslam".
    ("slam", re.compile(r"\b(?!islam\w*\b)\w*slam\w*\b", re.IGNORECASE)),
    # Catch game nights ("Spiele", "Spieleabend", "Brettspiele", "Spiele-Nachmittag")
    # while keeping stage/theatre terms ("Berliner Festspiele", "Kammerspiele", "Schauspieler").
    (
        "spiele",
        re.compile(
            r"\b(?!(?:fest|kammer|gast|schau|hör|hoer|bei|wort|gedanken|licht)spiele\w*\b)"
            r"(?:\w*spiele|spiele(?:abend\w*|nachmittag\w*|nacht\w*|treff\w*|runde\w*|bar\w*|caf[eé]\w*)?)\b",
            re.IGNORECASE,
        ),
    ),
    ("kneipe", re.compile(r"\b\w*kneipe\w*\b", re.IGNORECASE)),
    ("gay", re.compile(r"\bgay(?:s|bar\w*|party\w*|night\w*|club\w*)?\b", re.IGNORECASE)),
    # Match "work", "afterwork", "coworking", "networking", "breathwork", "workout",
    # etc., while explicitly preserving "workshop" / "workshops" / "*workshop*".
    ("work", re.compile(r"\b(?!\w*workshop\w*\b)\w*work\w*\b", re.IGNORECASE)),
    # Matches "FLINT", "FLINTA", "FLINTA*".
    ("flint", re.compile(r"\bflint\w*\b", re.IGNORECASE)),
    # Whole-word / run-compound forms so German "-rung" nouns ("Führung", "Wanderung"),
    # "Rundfunk", "Grunewald", and "Brunch" are never dropped.
    (
        "run",
        re.compile(
            r"\b(?:(?:re-|out|fun|night|morning|trail|park|social|beer|coffee)?run(?:s|ner|ners|ning)?)\b",
            re.IGNORECASE,
        ),
    ),
    ("lesbian", re.compile(r"\b\w*lesbian\w*\b", re.IGNORECASE)),
    # Match "Näh-Café", "Nähen", "Nähkurs", "Nähwerkstatt", etc., without
    # matching German proximity phrases like "in der Nähe" or "näher".
    (
        "näh",
        re.compile(
            r"\bn(?:ä|ae)h(?:en|kurs\w*|caf[eé]\w*|treff\w*|werkstatt\w*|maschine\w*|"
            r"abend\w*|stube\w*|kreis\w*|atelier\w*|club\w*|bar\w*)?\b",
            re.IGNORECASE,
        ),
    ),
    # Placed before "café" so exclusion reporting names "sprachcafé" distinctly.
    ("sprachcafé", re.compile(r"\b\w*sprachcaf(?:é|e)\w*\b", re.IGNORECASE)),
    # Match both accented "Café" and unaccented "Cafe" plus compounds ("Strick-Café").
    ("café", re.compile(r"\b\w*caf(?:é|e)\w*\b", re.IGNORECASE)),
    # Whole-word "AI" so "Mai", "Open Air", "Friedrichshain", "Details" survive.
    ("ai", re.compile(r"\bai\b", re.IGNORECASE)),
    ("series", re.compile(r"\bseries\b", re.IGNORECASE)),
    ("quiz", re.compile(r"\b\w*quiz\w*\b", re.IGNORECASE)),
    # Match "Techno", "Hardtechno", "Technonacht" without matching "Technology" / "technisch".
    ("techno", re.compile(r"\b(?!(?:technolog|technisch)\w*\b)\w*techno\w*\b", re.IGNORECASE)),
    # Match "Suche", "Schatzsuche", "Spurensuche" without matching "Besuche" / "Besucher".
    ("suche", re.compile(r"\b(?!besuche\b)\w*suche\b", re.IGNORECASE)),
    ("dating", re.compile(r"\b\w*dating\w*\b", re.IGNORECASE)),
    ("paar", re.compile(r"\bpaar(?:e|en|zeit\w*|abend\w*|beratung\w*|tanz\w*)?\b", re.IGNORECASE)),
    # Match "Bier", "Biergarten", "Bierpong", "Craftbier", "Freibier" without
    # matching German "-bieren" verbs ("probieren") or "Der Barbier von Sevilla".
    (
        "bier",
        re.compile(
            r"\b(?:craft|fass|frei|weizen|keller|haus|fest)?bier"
            r"(?:e|es|en|s|garten\w*|gärten\w*|gaerten\w*|pong\w*|tasting\w*|"
            r"verkostung\w*|brau\w*|fest\w*|abend\w*|bar\w*|halle\w*|keller\w*|"
            r"zelt\w*|stube\w*)?\b",
            re.IGNORECASE,
        ),
    ),
    # Extra exclusions (batch 2)
    ("hike", re.compile(r"\b(?:\w*hike\w*|hik(?:ers?|ing))\b", re.IGNORECASE)),
    ("supertalent", re.compile(r"\b\w*supertalent\w*\b", re.IGNORECASE)),
    # Explicitly requires "Roma & Sinti" / "Sinti & Roma" so "Roman" / "Aroma" survive.
    (
        "roma & sinti",
        re.compile(
            r"\b(?:roma\s*(?:&|und|and|/|\+)\s*sinti|sinti\s*(?:&|und|and|/|\+)\s*roma)\b",
            re.IGNORECASE,
        ),
    ),
    ("bingo", re.compile(r"\b\w*bingo\w*\b", re.IGNORECASE)),
    ("bb show", re.compile(r"\bbb[\s-]+show\w*\b", re.IGNORECASE)),
    ("kirche", re.compile(r"\b\w*kirche\w*\b", re.IGNORECASE)),
    ("uwe", re.compile(r"\buwe(?:['’]?s)?\b", re.IGNORECASE)),
    ("knitting", re.compile(r"\b\w*knitting\w*\b", re.IGNORECASE)),
    ("glüh", re.compile(r"\b\w*gl(?:ü|ue)h\w*\b", re.IGNORECASE)),
    # Catches both "Kippwoche" and real Berlin listing spelling "Kippwoch".
    ("kippwoche", re.compile(r"\b\w*kippwoch(?:e[n]?)?\w*\b", re.IGNORECASE)),
    ("tresor", re.compile(r"\b\w*tresor\w*\b", re.IGNORECASE)),
    ("club", re.compile(r"\b\w*club\w*\b", re.IGNORECASE)),
    ("boxhopping", re.compile(r"\b\w*box[\s-]*hopping\w*\b", re.IGNORECASE)),
    # Matches Walk/Walks/Walking/Citywalk while sparing Wagner's "Die Walküre".
    ("walk", re.compile(r"\b(?!walk(?:ü|ue)re\w*\b)\w*walk(?:s|ing|ers?)?\b", re.IGNORECASE)),
)

COMMUNITY_EXCLUDED_VENUE_RE = re.compile(r"\btipi\b", re.IGNORECASE)
COMMUNITY_EXCLUDED_HOST_RE = re.compile(r"(?:^|\.)theclubmap\.com$", re.IGNORECASE)

POSITIVE_KEYWORD_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("gestalten", re.compile(r"\b\w*gestalten\b", re.IGNORECASE)),
    ("live", re.compile(r"\blive(?:musik\w*|konzert\w*|band\w*|set\w*|act\w*|show\w*|stream\w*)?\b", re.IGNORECASE)),
    ("kulturquartier", re.compile(r"\b\w*kulturquartier\w*\b", re.IGNORECASE)),
    ("werk9", re.compile(r"\bwerk\s*9\b", re.IGNORECASE)),
    ("salon", re.compile(r"\b\w*salon\w*\b", re.IGNORECASE)),
)
POSITIVE_FIRST_BONUS = 18
POSITIVE_EXTRA_BONUS = 6


def has_price_in_title(title: Any) -> bool:
    """True when an event title contains an explicit numeric currency price."""
    text = str(title or "").strip()
    if not text:
        return False
    return bool(TITLE_PRICE_RE.search(text))


def matched_excluded_keyword(title: Any, description: Any = "") -> Optional[str]:
    """Return the first excluded keyword matched across title or description, or None."""
    haystack = f"{title or ''} {description or ''}"
    if not haystack.strip():
        return None
    for label, pattern in EXCLUDED_KEYWORD_PATTERNS:
        if pattern.search(haystack):
            return label
    return None


def filter_exclusion_reason(event: Dict[str, Any]) -> Optional[str]:
    """Return an exclusion reason string if ``event`` should be filtered out, else None."""
    if not isinstance(event, dict):
        return None
    title = event.get("title") or ""
    if has_price_in_title(title):
        return "title_price"
    description = event.get("description") or event.get("recommendation_reason") or ""
    kw = matched_excluded_keyword(title, description)
    if kw:
        return f"keyword:{kw}"
    return None


def community_exclusion_reason(event: Dict[str, Any]) -> Optional[str]:
    """Return a community-only exclusion reason (e.g. tipi, theclubmap.com), or None."""
    if not isinstance(event, dict):
        return None
    for field in ("source_url", "official_source_url", "listing_url", "url", "event_url"):
        raw = str(event.get(field) or "").strip()
        if not raw:
            continue
        try:
            host = (urlparse(raw).hostname or "").lower()
        except ValueError:
            host = ""
        if host and COMMUNITY_EXCLUDED_HOST_RE.search(host):
            return "community_provider:theclubmap.com"
    haystack = " ".join(
        str(event.get(field) or "")
        for field in (
            "venue",
            "title",
            "description",
            "recommendation_reason",
            "url",
            "event_url",
            "source_url",
        )
    )
    if COMMUNITY_EXCLUDED_VENUE_RE.search(haystack):
        return "community_location:tipi"
    return None


def matched_positive_keywords(event: Dict[str, Any]) -> List[str]:
    """Return deduplicated positive-boost keywords matched on an event."""
    if not isinstance(event, dict):
        return []
    haystack = " ".join(
        str(event.get(field) or "")
        for field in (
            "title",
            "venue",
            "description",
            "recommendation_reason",
            "category",
            "source_url",
            "url",
        )
    )
    if not haystack.strip():
        return []
    matched: List[str] = []
    for label, pattern in POSITIVE_KEYWORD_PATTERNS:
        if pattern.search(haystack):
            matched.append(label)
    return matched


def positive_keyword_boost(event: Dict[str, Any]) -> int:
    """Total ranking boost for positive keywords matched on an event."""
    matches = matched_positive_keywords(event)
    if not matches:
        return 0
    return POSITIVE_FIRST_BONUS + POSITIVE_EXTRA_BONUS * (len(matches) - 1)
