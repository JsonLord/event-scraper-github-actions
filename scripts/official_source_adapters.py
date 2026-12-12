"""Occurrence-bound adapters for canonical official programmes."""
from urllib.parse import urlsplit,urljoin
from bs4 import BeautifulSoup
import re
from datetime import date, timedelta
from zoneinfo import ZoneInfo
from scripts.event_utils import (
    clean_text,
    clean_url,
    normalize_date,
    parse_date,
    parse_time,
    looks_synthetic_title,
    parse_price,
)

BERLIN_TZ = ZoneInfo("Europe/Berlin")


def eventbrite_cards(soup, source_url, today=None):
    """Extract Berlin event cards from Eventbrite search/listing HTML."""
    cards = soup.select(
        'section.discover-vertical-event-card, div.discover-search-desktop-card, article'
    )
    if not cards:
        return None
    ref_today = today or date.today()
    seen = set()
    out = []
    for card in cards:
        link = card.select_one('a[href*="/e/"]')
        if not link or not link.get("href"):
            continue
        raw_href = urljoin(source_url, link["href"])
        parsed = urlsplit(raw_href)
        if parsed.scheme not in ("http", "https") or "/e/" not in parsed.path:
            continue
        event_url = clean_url(f"{parsed.scheme}://{parsed.netloc}{parsed.path}")
        if event_url in seen:
            continue
        heading = card.select_one("h2, h3")
        title = clean_text(heading.get_text(" ", strip=True)) if heading else ""
        if not title or looks_synthetic_title(title):
            continue

        paragraphs = [
            clean_text(p.get_text(" ", strip=True))
            for p in card.select("p")
            if clean_text(p.get_text(" ", strip=True))
        ]
        iso_date, event_time, venue, price = "", "", "", None
        for text in paragraphs:
            low = text.lower()
            if not iso_date:
                if re.search(r"\b(heute|today)\b", low):
                    iso_date = ref_today.isoformat()
                elif re.search(r"\b(morgen|tomorrow)\b", low):
                    iso_date = (ref_today + timedelta(days=1)).isoformat()
                else:
                    iso_date = parse_date(text) or ""
                if iso_date and not event_time:
                    event_time = parse_time(text)
            elif not venue and ("berlin" in low or "·" in text) and not any(
                skip in low for skip in ("follower", "speichern", "teilen", "save", "share")
            ):
                venue = text.split("·")[-1].strip() if "·" in text else text
            if price is None:
                price = parse_price(text)

        if not iso_date:
            continue
        seen.add(event_url)
        out.append(
            dict(
                title=title,
                date=iso_date,
                time=event_time,
                venue=clean_text(venue),
                url=event_url,
                source_url=source_url,
                price=price,
                description=card.get_text(" ", strip=True),
            )
        )
    return out or None


def berlin_buehnen_cards(soup, source_url):
    """Read public Hylo component hrefs, never neighbouring ticket links.

    Mobile and desktop markup repeat the same title/time within each card.
    Require those copies to agree rather than treating them as performances.
    """
    cards=soup.select('hylo-router-link.event-list-item[href]')
    if not cards:return None
    out=[]
    for card in cards:
        url=urljoin(source_url,card['href']);parsed=urlsplit(url)
        if (parsed.scheme!='https' or parsed.username or parsed.password or
            parsed.netloc not in ('www.berlin-buehnen.de','berlin-buehnen.de') or
            parsed.query or parsed.fragment or
            not re.fullmatch(r'/(?:de/spielplan|en/schedule)/[^/]+/events/\d+/',parsed.path)):
            continue
        titles={clean_text(h.get_text(' ',strip=True)) for h in card.select('h3')}
        stamps={t['datetime'].strip() for t in card.select('time[datetime]')}
        # The first desktop h4 is the venue; later h4s can be subtitles.
        venue=card.select_one('[slot="end"] h4')
        if len(titles)!=1 or len(stamps)!=1 or venue is None:continue
        title=next(iter(titles));stamp=next(iter(stamps))
        if not title or looks_synthetic_title(title) or not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}',stamp):continue
        day=normalize_date(stamp);start=parse_time(stamp)
        venue_name=clean_text(venue.get_text(' ',strip=True))
        if not day or not start or not venue_name:continue
        out.append(dict(title=title,date=day,time=start,venue=venue_name,
                        url=url,source_url=source_url,price=None,
                        description=card.get_text(' ',strip=True)))
    return out


def _parse_ufafabrik_day(cell) -> str:
    marker = cell.select_one("time.calendar-view-day__number[datetime]")
    if marker and marker.get("datetime"):
        day = normalize_date(marker["datetime"])
        if day:
            return day
    d = str(cell.get("data-calendar-view-day") or "").strip()
    m = str(cell.get("data-calendar-view-month") or "").strip()
    y = str(cell.get("data-calendar-view-year") or "").strip()
    if d.isdigit() and m.isdigit() and y.isdigit():
        year = int(y) + 2000 if len(y) == 2 else int(y)
        return normalize_date(f"{year:04d}-{int(m):02d}-{int(d):02d}") or ""
    return ""


def _ufafabrik_row_image(row, source_url: str) -> str:
    from scripts.image_utils import _best_from_srcset, looks_decorative, resolve_image_url

    box = row.select_one(".views-field-field-teaser-image")
    if not box:
        return ""
    for source in box.select("picture source"):
        cand = _best_from_srcset(source.get("srcset") or source.get("data-srcset") or "")
        if cand and not looks_decorative(cand):
            resolved = resolve_image_url(cand, source_url)
            if resolved:
                return resolved
    img = box.select_one("img")
    if img:
        for attr in ("data-src", "data-original", "srcset", "src"):
            raw = img.get(attr)
            if not raw:
                continue
            cand = _best_from_srcset(raw) if attr == "srcset" else raw
            if cand and not looks_decorative(cand, img.get("alt", ""), " ".join(img.get("class", []) or [])):
                resolved = resolve_image_url(cand, source_url)
                if resolved:
                    return resolved
    return ""


def ufafabrik_cards(soup, source_url):
    """Extract structured events from ufaFabrik's Drupal calendar Spielplan."""
    cells = soup.select("td[data-calendar-view-day]")
    if not cells:
        return None
    out = []
    for cell in cells:
        day = _parse_ufafabrik_day(cell)
        if not day:
            continue
        for row in cell.select("li.calendar-view-day__row"):
            title_link = row.select_one(".views-field-title a[href]")
            if not title_link or not title_link.get("href"):
                continue
            title = clean_text(title_link.get_text(" ", strip=True))
            if not title or looks_synthetic_title(title):
                continue
            event_url = clean_url(urljoin(source_url, title_link["href"]))
            parsed = urlsplit(event_url)
            if parsed.scheme not in ("http", "https") or (parsed.hostname or "").removeprefix("www.") != "ufafabrik.de":
                continue

            time_el = row.select_one(".views-field-field-time .field-content")
            start_time = parse_time(time_el.get_text(" ", strip=True)) if time_el else ""

            room_el = row.select_one(".views-field-field-venue .field-content")
            room = clean_text(room_el.get_text(" ", strip=True)) if room_el else ""
            venue = f"ufaFabrik | {room}" if room else "ufaFabrik"

            genre_el = row.select_one(".views-field-field-genre .field-content")
            genre = clean_text(genre_el.get_text(" ", strip=True)) if genre_el else ""
            subtitle_el = row.select_one(".views-field-field-subtitle .field-content")
            subtitle = clean_text(subtitle_el.get_text(" ", strip=True)) if subtitle_el else ""

            actions_el = row.select_one(".event-actions")
            actions_text = clean_text(actions_el.get_text(" ", strip=True)) if actions_el else ""
            status_hay = f"{title} {actions_text}"
            is_cancelled = bool(re.search(r"(?:\b(?:abgesagt|cancelled)\b|f(?:ä|ae)llt\s+(?:leider\s+)?aus)", status_hay, re.I))
            is_sold_out = bool(re.search(r"\b(?:ausverkauft|ausgebucht|sold[\s-]*out)\b", actions_text, re.I))
            availability = "sold_out" if is_sold_out else "available" if re.search(r"karten\s+kaufen", actions_text, re.I) else "unknown"

            offers = []
            price_parts = []
            has_free_marker = False
            for pblock in row.select(".views-field-field-prices .paragraph--type--event-price"):
                label_el = pblock.select_one(".field--name-field-name")
                val_el = pblock.select_one(".field--name-field-value")
                label = clean_text(label_el.get_text(" ", strip=True)) if label_el else ""
                raw_text = clean_text(val_el.get_text(" ", strip=True)) if val_el else ""
                raw_content = str(val_el.get("content") or "").strip() if val_el else ""

                val = None
                if re.search(r"\b(?:frei|kostenlos|gratis|free)\b", raw_text, re.I):
                    val = 0.0
                    has_free_marker = True
                elif raw_content:
                    try:
                        val = float(raw_content.replace(",", "."))
                    except ValueError:
                        val = parse_price(raw_text)
                if val is None and raw_text:
                    val = parse_price(raw_text)

                if val is None:
                    continue
                low_label = label.lower()
                if re.search(r"student|studierend", low_label):
                    kind = "student"
                elif re.search(r"ermäß|ermaess|reduced|kinder", low_label):
                    kind = "reduced"
                else:
                    kind = "regular"
                offers.append(
                    {
                        "kind": kind,
                        "amount_eur": val,
                        "price_max": val,
                        "eligibility": label,
                        "availability": availability,
                        "evidence_url": event_url,
                        "observed_at": None,
                        "source": "listing_card",
                    }
                )
                if val == 0.0 and (has_free_marker or re.search(r"\bfrei\b", raw_text, re.I)):
                    price_parts.append(f"{label} frei" if label else "Eintritt frei")
                else:
                    amt = f"{int(val)}" if float(val).is_integer() else f"{val:.2f}".replace(".", ",")
                    price_parts.append(f"{label} {amt} €" if label else f"{amt} €")

            amounts = [o["amount_eur"] for o in offers if o.get("amount_eur") is not None]
            if amounts:
                price = min(amounts)
                if price == 0.0 and not has_free_marker and not any(o["amount_eur"] == 0.0 for o in offers):
                    price = None
            else:
                price = None

            desc_bits = [bit for bit in (genre, subtitle, room, ", ".join(price_parts), actions_text) if bit]
            description = " · ".join(desc_bits)
            if has_free_marker and "eintritt frei" not in description.lower():
                description = (description + " · Eintritt frei").strip(" ·")

            record = {
                "title": title,
                "date": day,
                "time": start_time,
                "venue": venue,
                "category": genre,
                "url": event_url,
                "source_url": source_url,
                "price": price,
                "offers": offers,
                "event_status": "cancelled" if is_cancelled else "unknown",
                "description": description,
            }
            img_url = _ufafabrik_row_image(row, source_url)
            if img_url:
                record["image_url"] = img_url
                record["image_source"] = "event_card_image"
            out.append(record)
    return out


def official_programme_cards(html, source_url):
    """Canonical programme layouts; never use subtitle text as venue."""
    host=(urlsplit(source_url).hostname or '').removeprefix('www.')
    if host.startswith('eventbrite.'):
        return eventbrite_cards(BeautifulSoup(html,'lxml'), source_url)
    if host == 'ufafabrik.de':
        return ufafabrik_cards(BeautifulSoup(html,'lxml'), source_url)
    if host not in ('volksbuehne-berlin.de','berlin.museum','berlin-buehnen.de'): return None
    soup=BeautifulSoup(html,'lxml')
    if host=='berlin-buehnen.de':return berlin_buehnen_cards(soup,source_url)
    if host=='volksbuehne-berlin.de':
        cards=soup.select('li.activity')
    elif host=='berlin.museum':
        cards=soup.select('a.teaser')
    else:
        return None
    if not cards: return None
    out=[]
    for card in cards:
        if host=='volksbuehne-berlin.de':
            heading=card.select_one('.activity__title a[href]')
            marker=card.select_one('time[datetime]')
            venue=card.select_one('.activity__stage')
            note=card.select_one('.tickets')
            if not heading or not marker: continue
            stamp=marker['datetime'];url=urljoin(source_url,heading['href'])
            price=parse_price(note.get_text(' ',strip=True)) if note else None
        else:
            heading=card.select_one('.teaser-header h3')
            metadata=card.select('.teaser-copy > .row:first-child .zeplin-metadata')
            if not heading or len(metadata)!=2 or not card.get('href'): continue
            venue=metadata[0];stamp=metadata[1].get_text(' ',strip=True)
            url=urljoin(source_url,card['href'])
            # Copy may say free only for children/concessions. No public-price
            # inference from promotional prose or neighbouring event cards.
            price=None
        if not re.search(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}',stamp): continue
        if (urlsplit(url).hostname or '').removeprefix('www.')!=host: continue
        title_heading=BeautifulSoup(str(heading),'lxml')
        if host=='berlin.museum':
            # Availability badges are not part of the Event's name. Keep the
            # untouched card text below so negative evidence is retained.
            for badge in title_heading.select('span'):
                if re.fullmatch(r'(?:Ausverkauft|Abgesagt)\s*:',badge.get_text(' ',strip=True),re.I):badge.decompose()
        title=clean_text(title_heading.get_text(' ',strip=True))
        if looks_synthetic_title(title): continue
        out.append(dict(title=title,date=normalize_date(stamp),time=parse_time(stamp),
                        venue=clean_text(venue.get_text(' ',strip=True)) if venue else '',
                        url=url,source_url=source_url,price=price,
                        description=card.get_text(' ',strip=True)))
    return out
