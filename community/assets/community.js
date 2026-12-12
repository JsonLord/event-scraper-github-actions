/* Community & category-lane frontend.
 *
 * Supports two data modes:
 * 1. Scraper-backed category lanes (<body data-view="..." data-scored-url="../events_scored.json">):
 *    - community: participating workshops, culture, general
 *    - theater:   theater (including music & theater combinations)
 *    - music:     music & dancing only (music alone, dancing alone, or music + dancing;
 *                 any other tag combination such as music + theater is excluded)
 *    - tours:     guided tours
 * 2. Promoted editorial issue fallback (fetches latest.json when data-scored-url is absent).
 *    It never fetches draft review files, and no event data is hardcoded here.
 *
 * Everything is built with createElement/textContent rather than innerHTML:
 * titles, descriptions and reasons all come from scraped pages, and a venue
 * whose blurb contains markup should render as text, not execute.
 */
(function () {
  "use strict";

  var DATA_URL = "latest.json";
  var FREE_STATUSES = { confirmed_free: true, donation_based: true };
  var SOLD_OUT_RE = /ausverkauft|sold[\s-]*out|ausgebucht|fully booked|no tickets? left/i;

  var LANE_META = {
    community: {
      eyebrow: "Community · Workshops · Culture · General",
      heading: "Community picks in Berlin",
      sub: "Participating workshops, cultural exhibitions and general city gatherings."
    },
    theater: {
      eyebrow: "Berlin Stage · Schauspiel · Musiktheater",
      heading: "Theater in Berlin",
      sub: "Plays, drama, kabarett and music-theater productions up to €20."
    },
    music: {
      eyebrow: "Concerts · Club Nights · Dance",
      heading: "Music & Dance in Berlin",
      sub: "Pure music and dance listings — concerts, DJ sets, ballet and dance floors (excluding theater cross-overs)."
    },
    tours: {
      eyebrow: "Walks · Architecture · Exhibitions",
      heading: "Guided Tours in Berlin",
      sub: "City walks, museum tours, backstage visits and Kiezspaziergänge."
    }
  };

  var state = {
    mode: "issue",
    view: "community",
    issue: null,
    allEvents: [],
    events: [],
    search: "",
    freeOnly: false,
    availability: "hide"
  };

  // ------------------------------------------------------- tag & lane rules

  function normalizeTag(raw) {
    return String(raw || "").trim().toLowerCase();
  }

  // Extract content tags from a scored scraper event, ignoring location badges
  // ("near Charlottenburg") and schema.org attendance-mode URLs.
  function contentTags(rawEvent) {
    var list = Array.isArray(rawEvent.matched_categories) ? rawEvent.matched_categories : [];
    var cleaned = [];
    list.forEach(function (item) {
      var t = normalizeTag(item);
      if (!t || t === "near charlottenburg" || t.indexOf("http") === 0) return;
      if (cleaned.indexOf(t) === -1) cleaned.push(t);
    });
    if (!cleaned.length) {
      var fallback = String(rawEvent.category || "general").trim();
      if (!fallback || fallback.toLowerCase().indexOf("http") === 0) {
        cleaned.push("general");
      } else {
        fallback.split(",").forEach(function (part) {
          var t = normalizeTag(part);
          if (t && t !== "near charlottenburg" && cleaned.indexOf(t) === -1) {
            cleaned.push(t);
          }
        });
      }
    }
    return cleaned.length ? cleaned : ["general"];
  }

  function hasTag(tags, target) {
    return tags.indexOf(target) !== -1;
  }

  function matchesLane(tags, view, eventIsFree) {
    if (!tags || !tags.length) return false;
    if (view === "theater") {
      return hasTag(tags, "theater");
    }
    if (view === "music") {
      // Pure music and/or dancing tags only; any other tag (e.g. theater,
      // musical, culture, participating workshops, guided tours) is excluded.
      return tags.every(function (t) {
        return t === "music" || t === "dancing";
      });
    }
    if (view === "tours") {
      return hasTag(tags, "guided tours");
    }
    // Default "community" view: free participating workshops, plus culture & general.
    // Participating workshops on the community tab must be free; non-workshop
    // theater plays and guided tours stay on their own subpages.
    if (hasTag(tags, "participating workshops")) {
      return Boolean(eventIsFree);
    }
    var inCommunity = hasTag(tags, "culture") || hasTag(tags, "general");
    if (!inCommunity) return false;
    if (hasTag(tags, "theater") || hasTag(tags, "guided tours")) {
      return false;
    }
    return true;
  }

  function laneCategoryLabel(tags, view) {
    if (view === "music") {
      var hasM = hasTag(tags, "music");
      var hasD = hasTag(tags, "dancing");
      if (hasM && hasD) return "Music & dance";
      if (hasD) return "Dance";
      return "Music";
    }
    if (view === "theater") {
      if (hasTag(tags, "music") || hasTag(tags, "musical")) return "Music & theater";
      if (hasTag(tags, "dancing")) return "Dance & theater";
      if (hasTag(tags, "culture")) return "Culture & theater";
      return "Theater";
    }
    if (view === "tours") {
      if (hasTag(tags, "culture")) return "Museum & exhibition tours";
      if (hasTag(tags, "theater")) return "Backstage & theater tours";
      return "Guided tours";
    }
    if (hasTag(tags, "participating workshops")) return "Participating workshops";
    if (hasTag(tags, "culture")) return "Culture";
    return "General";
  }

  // -------------------------------------- exclusions, boosts & multi-dates

  var COMMUNITY_TIPI_RE = /\btipi\b/i;
  var COMMUNITY_CLUBMAP_RE = /(?:^|\.)theclubmap\.com$/i;

  var POSITIVE_PATTERNS = [
    /\b\w*gestalten\b/i,
    /\blive(?:musik\w*|konzert\w*|band\w*|set\w*|act\w*|show\w*|stream\w*)?\b/i,
    /\b\w*kulturquartier\w*\b/i,
    /\bwerk\s*9\b/i,
    /\b\w*salon\w*\b/i
  ];

  var GENERIC_MULTIDATE_TITLES = {
    fuhrung: true, fuehrung: true, guidedtour: true, vorfuhrung: true,
    nachtfuhrung: true, preperformancetour: true, guestconcert: true,
    openstage: true, konzert: true, concert: true, workshop: true,
    gastspiel: true, matinee: true
  };

  function foldKey(value) {
    return String(value || "")
      .toLowerCase()
      .replace(/ß/g, "ss")
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]/g, "");
  }

  function computePositiveBoost(event) {
    if (!event) return 0;
    if (typeof event.positive_boost === "number") return event.positive_boost;
    var hay = [
      event.title,
      event.venue,
      event.description,
      event.recommendation_reason,
      event.official_source_url,
      event.source_url,
      event.event_url,
      event.url
    ].concat(event.tags || []).join(" ");
    var hits = 0;
    POSITIVE_PATTERNS.forEach(function (pat) {
      if (pat.test(hay)) hits += 1;
    });
    if (!hits) return 0;
    return 18 + 6 * (hits - 1);
  }

  function isExcludedFromCommunity(ev) {
    if (!ev) return false;
    var hosts = [
      hostOf(ev.official_source_url || ev.source_url || ""),
      hostOf(ev.event_url || ev.url || "")
    ];
    for (var i = 0; i < hosts.length; i += 1) {
      if (hosts[i] && COMMUNITY_CLUBMAP_RE.test(hosts[i])) return true;
    }
    var hay = [
      ev.venue,
      ev.title,
      ev.recommendation_reason,
      ev.description,
      ev.event_url,
      ev.url,
      ev.official_source_url,
      ev.source_url
    ].join(" ");
    return COMMUNITY_TIPI_RE.test(hay);
  }

  function sameOccurrenceSlot(a, b) {
    if (!a || !b) return false;
    if ((a.date || "") !== (b.date || "")) return false;
    var t1 = String(a.time || "").trim();
    var t2 = String(b.time || "").trim();
    if (!t1 || t1 === "00:00" || !t2 || t2 === "00:00") return true;
    return t1 === t2;
  }

  function collapseMultidateCards(cards) {
    var groups = {};
    var order = [];
    (cards || []).forEach(function (card) {
      if (!card) return;
      var tkey = foldKey(card.title);
      var gkey = !tkey
        ? "__idx_" + order.length
        : (GENERIC_MULTIDATE_TITLES[tkey] ? tkey + "::" + foldKey(card.venue) : tkey);
      if (!groups[gkey]) {
        groups[gkey] = [];
        order.push(gkey);
      }
      groups[gkey].push(card);
    });

    var collapsed = [];
    order.forEach(function (gkey) {
      var occs = groups[gkey].slice().sort(function (a, b) {
        var da = (a.date || "9999-12-31") + " " + (a.time || "99:99");
        var db = (b.date || "9999-12-31") + " " + (b.time || "99:99");
        return da.localeCompare(db);
      });
      var available = occs.filter(function (c) { return !isSoldOut(c); });
      var primary = Object.assign({}, available.length ? available[0] : occs[0]);
      var existingExtra = Array.isArray(primary.additional_dates) ? primary.additional_dates.slice() : [];
      var seenSlots = [{ date: primary.date || "", time: primary.time || "" }];
      var extra = [];

      function pushSlot(occ) {
        if (!occ || !occ.date) return;
        for (var i = 0; i < seenSlots.length; i += 1) {
          if (sameOccurrenceSlot(occ, seenSlots[i])) return;
        }
        seenSlots.push({ date: occ.date || "", time: occ.time || "" });
        extra.push({
          date: occ.date || "",
          time: occ.time || "",
          url: occ.url || occ.event_url || "",
          venue: occ.venue || ""
        });
      }

      existingExtra.forEach(pushSlot);
      occs.forEach(function (occ) {
        if (!primary.image_url && occ.image_url) primary.image_url = occ.image_url;
        if ((occ.venue || "").length > (primary.venue || "").length) primary.venue = occ.venue;
        if ((occ.recommendation_reason || "").length > (primary.recommendation_reason || "").length) {
          primary.recommendation_reason = occ.recommendation_reason;
        }
        var boost = computePositiveBoost(occ);
        if (boost > (primary.positive_boost || 0)) primary.positive_boost = boost;
        if ((occ.score || 0) > (primary.score || 0)) primary.score = occ.score;
        pushSlot(occ);
      });

      extra.sort(function (a, b) {
        var da = (a.date || "") + " " + (a.time || "99:99");
        var db = (b.date || "") + " " + (b.time || "99:99");
        return da.localeCompare(db);
      });
      primary.additional_dates = extra;
      collapsed.push(primary);
    });
    return collapsed;
  }

  function sortCardsForDisplay(cards) {
    return (cards || []).slice().sort(function (a, b) {
      var ba = computePositiveBoost(a);
      var bb = computePositiveBoost(b);
      if ((ba > 0) !== (bb > 0)) return bb > 0 ? 1 : -1;
      if (ba !== bb) return bb - ba;
      var da = a.date || "9999-12-31";
      var db = b.date || "9999-12-31";
      if (da !== db) return da.localeCompare(db);
      var fa = isFree(a) ? 0 : (typeof a.price_eur === "number" ? 1 : 2);
      var fb = isFree(b) ? 0 : (typeof b.price_eur === "number" ? 1 : 2);
      if (fa !== fb) return fa - fb;
      if (fa === 1 && a.price_eur !== b.price_eur) return a.price_eur - b.price_eur;
      var sa = typeof a.score === "number" ? a.score : 0;
      var sb = typeof b.score === "number" ? b.score : 0;
      if (sa !== sb) return sb - sa;
      return (a.time || "99:99").localeCompare(b.time || "99:99");
    });
  }

  // ---------------------------------------------------------------- utils

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  var DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTH_NAMES = ["January", "February", "March", "April", "May", "June",
                     "July", "August", "September", "October", "November", "December"];

  function parseIsoDate(value) {
    var m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(String(value || "").trim());
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  }

  function fmtShortDay(value) {
    var d = parseIsoDate(value);
    if (!d) return "";
    return DAY_NAMES[d.getDay()].slice(0, 3) + " " + d.getDate() + "." + (d.getMonth() + 1) + ".";
  }

  function fmtRange(start, end) {
    var a = parseIsoDate(start), b = parseIsoDate(end);
    if (!a || !b) return "";
    var sameMonth = a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear();
    var left = a.getDate() + ". " + (sameMonth ? "" : MONTH_NAMES[a.getMonth()] + " ");
    return left + "\u2013 " + b.getDate() + ". " + MONTH_NAMES[b.getMonth()] + " " + b.getFullYear();
  }

  function fmtTimestamp(value) {
    if (!value) return "";
    var d = new Date(value);
    if (isNaN(d.getTime())) return String(value);
    return d.toLocaleString("en-GB", {
      day: "numeric", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin"
    }) + " (Berlin)";
  }

  function priceClass(event) {
    if (event.price_status === "confirmed_free") return "is-free";
    if (event.price_status === "donation_based") return "is-donation";
    if (event.price_status === "unknown") return "is-unknown";
    return "";
  }

  function priceBadgeClass(event) {
    if (event.price_status === "confirmed_free") return "badge badge-free";
    if (event.price_status === "donation_based") return "badge badge-donation";
    if (event.price_status === "unknown") return "badge badge-unknown";
    return "badge badge-paid";
  }

  function isFree(event) {
    return FREE_STATUSES[event.price_status] === true && !event.price_eur;
  }

  function isSoldOut(event) {
    if (event.ticket_status === "sold_out" || event.sold_out === true) return true;
    if (event.ticket_status === "available") return false;
    return SOLD_OUT_RE.test([event.recommendation_reason, event.price_label].join(" "));
  }

  function safeUrl(value) {
    if (!value) return "";
    try {
      var parsed = new URL(String(value), window.location.href);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
      return parsed.href;
    } catch (e) {
      return "";
    }
  }

  function hostOf(value) {
    var url = safeUrl(value);
    if (!url) return "";
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch (e) { return ""; }
  }

  function placeholderMark(title) {
    var words = String(title || "").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return "•";
    return words.slice(0, 2).map(function (w) { return w.charAt(0); }).join("");
  }

  function adaptScoredEvent(ev, view) {
    var tags = contentTags(ev);
    var near = Array.isArray(ev.matched_categories) &&
      ev.matched_categories.some(function (c) { return normalizeTag(c) === "near charlottenburg"; });
    var priceStatus = "confirmed_paid";
    if (ev.price_status === "free" || ev.price_status_canonical === "confirmed_free" ||
        ev.free_admission_confirmed || ev.price === 0) {
      priceStatus = "confirmed_free";
    } else if (ev.price_status_canonical === "donation_based" || ev.price_status === "donation_based") {
      priceStatus = "donation_based";
    } else if (ev.price === null || ev.price === undefined) {
      priceStatus = "unknown";
    }
    var priceLabel = ev.price_label ||
      (ev.price === 0 ? "Free" : (ev.price != null ? "€" + ev.price : "Check site"));
    var card = {
      title: ev.title,
      date: ev.date,
      time: ev.time || "",
      venue: ev.venue || "",
      district: near ? "Near Charlottenburg" : (ev.district || ""),
      event_url: ev.url || ev.event_url || "",
      official_source_url: ev.source_url || ev.official_source_url || ev.url || "",
      image_url: ev.image_url || "",
      recommendation_reason: ev.description || ev.recommendation_reason || "",
      price_eur: typeof ev.price === "number" ? ev.price : null,
      price_status: priceStatus,
      price_label: priceLabel,
      ticket_status: ev.ticket_status || "unknown",
      tags: tags,
      category_label: laneCategoryLabel(tags, view),
      score: typeof ev.score === "number" ? ev.score : 0,
      positive_keywords: Array.isArray(ev.positive_keywords) ? ev.positive_keywords : [],
      positive_boost: typeof ev.positive_boost === "number" ? ev.positive_boost : 0,
      additional_dates: Array.isArray(ev.additional_dates) ? ev.additional_dates : []
    };
    if (!card.positive_boost) {
      card.positive_boost = computePositiveBoost(card);
    }
    return card;
  }

  // -------------------------------------------------------- .ics calendar

  function icsEscape(text) {
    return String(text || "")
      .replace(/\\/g, "\\\\")
      .replace(/;/g, "\\;")
      .replace(/,/g, "\\,")
      .replace(/\r?\n/g, "\\n");
  }

  function icsSlugFilename(title) {
    var clean = String(title || "")
      .toLowerCase()
      .replace(/ß/g, "ss")
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "");
    return (clean || "berlin-event").slice(0, 48);
  }

  function icsFilename(event) {
    var slug = icsSlugFilename(event && event.title);
    var d = String((event && event.date) || "").trim().slice(0, 10);
    return d ? (slug + "-" + d + ".ics") : (slug + ".ics");
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function fmtIcsDate(d) {
    return String(d.getFullYear()) + pad2(d.getMonth() + 1) + pad2(d.getDate());
  }

  function fmtIcsDateTime(d) {
    return fmtIcsDate(d) + "T" + pad2(d.getHours()) + pad2(d.getMinutes()) + "00";
  }

  function fmtIcsUtcStamp(d) {
    return (
      String(d.getUTCFullYear()) +
      pad2(d.getUTCMonth() + 1) +
      pad2(d.getUTCDate()) +
      "T" +
      pad2(d.getUTCHours()) +
      pad2(d.getUTCMinutes()) +
      pad2(d.getUTCSeconds()) +
      "Z"
    );
  }

  function buildEventICS(event) {
    if (!event) return "";
    var baseDate = parseIsoDate(event.date);
    if (!baseDate) return "";
    var timeMatch = String(event.time || "").match(/(\d{1,2})[:.](\d{2})/);
    var slug = icsSlugFilename(event.title);
    var dateCompact = fmtIcsDate(baseDate);
    var uidSuffix = timeMatch ? (pad2(timeMatch[1]) + timeMatch[2]) : "allday";
    var lines = [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "PRODID:-//berlin-events//community-card//EN",
      "CALSCALE:GREGORIAN",
      "BEGIN:VEVENT",
      "UID:" + slug + "-" + dateCompact + "-" + uidSuffix + "@berlin-events",
      "DTSTAMP:" + fmtIcsUtcStamp(new Date())
    ];
    if (timeMatch) {
      var hh = Number(timeMatch[1]);
      var mm = Number(timeMatch[2]);
      var startDt = new Date(baseDate.getFullYear(), baseDate.getMonth(), baseDate.getDate(), hh, mm, 0);
      var endDt = new Date(baseDate.getFullYear(), baseDate.getMonth(), baseDate.getDate(), hh + 2, mm, 0);
      lines.push("DTSTART;TZID=Europe/Berlin:" + fmtIcsDateTime(startDt));
      lines.push("DTEND;TZID=Europe/Berlin:" + fmtIcsDateTime(endDt));
    } else {
      var nextDay = new Date(baseDate.getFullYear(), baseDate.getMonth(), baseDate.getDate() + 1);
      lines.push("DTSTART;VALUE=DATE:" + dateCompact);
      lines.push("DTEND;VALUE=DATE:" + fmtIcsDate(nextDay));
    }
    lines.push("SUMMARY:" + icsEscape(event.title || "Berlin Event"));
    var loc = [event.venue, event.district].filter(Boolean).join(", ");
    if (loc) lines.push("LOCATION:" + icsEscape(loc));
    var descParts = [];
    if (event.recommendation_reason) descParts.push(event.recommendation_reason);
    if (Array.isArray(event.additional_dates) && event.additional_dates.length) {
      var moreText = event.additional_dates.map(function (occ) {
        return (occ.date || "") + (occ.time ? " " + occ.time : "");
      }).filter(Boolean).join(", ");
      if (moreText) descParts.push("Further dates: " + moreText);
    }
    var link = safeUrl(event.event_url || event.url);
    if (link) descParts.push(link);
    if (descParts.length) lines.push("DESCRIPTION:" + icsEscape(descParts.join("\n")));
    if (link) lines.push("URL:" + link);
    lines.push("END:VEVENT");
    lines.push("END:VCALENDAR");
    return lines.join("\r\n") + "\r\n";
  }

  function downloadEventICS(event) {
    var ics = buildEventICS(event);
    if (!ics) return;
    var blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = icsFilename(event);
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  // -------------------------------------------------------------- card UI

  function buildMedia(event) {
    var media = el("div", "card-media");
    var src = safeUrl(event.image_url);

    if (src) {
      var img = document.createElement("img");
      img.src = src;
      img.alt = "";
      img.loading = "lazy";
      img.decoding = "async";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", function () {
        media.classList.add("is-placeholder");
        img.remove();
        media.appendChild(el("span", "placeholder-mark", placeholderMark(event.title)));
      });
      media.appendChild(img);
    } else {
      media.classList.add("is-placeholder");
      media.appendChild(el("span", "placeholder-mark", placeholderMark(event.title)));
    }

    var badges = el("div", "badge-row");
    badges.appendChild(el("span", priceBadgeClass(event), event.price_label || "Price"));
    if (isSoldOut(event)) {
      badges.appendChild(el("span", "badge badge-soldout", "Sold out"));
    }
    media.appendChild(badges);
    return media;
  }

  function fmtOccurrenceLabel(occ, primaryVenue) {
    var label = fmtShortDay(occ.date) + (occ.time ? " · " + occ.time : "");
    if (occ.venue && primaryVenue && occ.venue.toLowerCase() !== primaryVenue.toLowerCase()) {
      label += " (" + occ.venue + ")";
    }
    return label;
  }

  function buildMoreDatesNode(event, primaryLink) {
    var list = Array.isArray(event.additional_dates) ? event.additional_dates : [];
    if (!list.length) return null;

    function makeOccSpan(occ) {
      var text = fmtOccurrenceLabel(occ, event.venue);
      var occLink = safeUrl(occ.url);
      if (occLink && occLink !== primaryLink) {
        var a = document.createElement("a");
        a.href = occLink;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = text;
        return a;
      }
      return document.createTextNode(text);
    }

    if (list.length <= 3) {
      var p = el("p", "card-more-dates");
      p.appendChild(el("span", "more-dates-label", "Further dates: "));
      list.forEach(function (occ, idx) {
        if (idx > 0) p.appendChild(document.createTextNode(", "));
        p.appendChild(makeOccSpan(occ));
      });
      return p;
    }

    var details = el("details", "card-more-dates");
    var summary = document.createElement("summary");
    var preview = list.slice(0, 2).map(function (occ) {
      return fmtShortDay(occ.date) + (occ.time ? " " + occ.time : "");
    }).join(", ");
    summary.textContent = "Further dates (+" + list.length + "): " + preview + "…";
    details.appendChild(summary);
    var ul = el("ul", "more-dates-list");
    list.forEach(function (occ) {
      var li = document.createElement("li");
      li.appendChild(makeOccSpan(occ));
      ul.appendChild(li);
    });
    details.appendChild(ul);
    return details;
  }

  function buildCard(event) {
    var card = el("article", "card");
    card.appendChild(buildMedia(event));

    var body = el("div", "card-body");

    var when = fmtShortDay(event.date) + (event.time ? " · " + event.time : "");
    body.appendChild(el("p", "card-when", when));

    var link = safeUrl(event.event_url);
    var moreDates = buildMoreDatesNode(event, link);
    if (moreDates) body.appendChild(moreDates);

    var title = el("h3", "card-title");
    if (link) {
      var anchor = document.createElement("a");
      anchor.href = link;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      anchor.textContent = event.title || "Untitled event";
      title.appendChild(anchor);
    } else {
      title.textContent = event.title || "Untitled event";
    }
    body.appendChild(title);

    var where = el("p", "card-where");
    if (event.venue) where.appendChild(document.createTextNode(event.venue));
    if (event.district) {
      if (event.venue) where.appendChild(document.createTextNode(" · "));
      where.appendChild(el("span", "district", event.district));
    }
    if (!event.venue && !event.district) where.textContent = "Location to be confirmed";
    body.appendChild(where);

    if (event.tags && event.tags.length) {
      var tagRow = el("div", "tag-row");
      event.tags.forEach(function (t) {
        tagRow.appendChild(el("span", "tag-chip", t));
      });
      body.appendChild(tagRow);
    }

    if (event.recommendation_reason) {
      body.appendChild(el("p", "card-reason", event.recommendation_reason));
    }

    var foot = el("div", "card-foot");
    var footPrice = (event.price_label || "") + (isSoldOut(event) ? " · Sold out" : "");
    foot.appendChild(el("span", "card-price " + priceClass(event), footPrice));

    var actions = el("div", "card-actions");
    if (parseIsoDate(event.date)) {
      var icsBtn = el("button", "card-ics-btn", ".ics");
      icsBtn.type = "button";
      icsBtn.title = "Download calendar event (.ics)";
      icsBtn.setAttribute("aria-label", "Download .ics calendar file for " + (event.title || "event"));
      icsBtn.addEventListener("click", function () {
        downloadEventICS(event);
      });
      actions.appendChild(icsBtn);
    }
    if (link) {
      var out = document.createElement("a");
      out.className = "card-link";
      out.href = link;
      out.target = "_blank";
      out.rel = "noopener noreferrer";
      out.textContent = "Event page →";
      actions.appendChild(out);
    }
    if (actions.childNodes.length) {
      foot.appendChild(actions);
    }
    body.appendChild(foot);

    var host = hostOf(event.official_source_url || event.event_url);
    if (host) body.appendChild(el("span", "verified-note", "Source: " + host));

    card.appendChild(body);
    return card;
  }

  function fillGrid(id, events) {
    var grid = document.getElementById(id);
    if (!grid) return;
    grid.replaceChildren();
    events.forEach(function (event) { grid.appendChild(buildCard(event)); });
    toggleSection(id.replace(/-grid$/, ""), events.length > 0);
  }

  function toggleSection(id, show) {
    var node = document.getElementById(id);
    if (!node) return;
    node.hidden = !show;
    var navLink = document.querySelector('.hero-nav a[href="#' + id + '"]');
    if (navLink) navLink.hidden = !show;
  }

  // ------------------------------------------------------------ filtering

  function passesInteractiveFilters(event) {
    if (state.freeOnly && !isFree(event)) return false;
    var sold = isSoldOut(event);
    if (state.availability === "hide" && sold) return false;
    if (state.availability === "only" && !sold) return false;
    if (state.search) {
      var hay = [
        event.title,
        event.venue,
        event.district,
        event.recommendation_reason,
        event.price_label,
        sold ? "sold out ausverkauft" : ""
      ].concat(event.tags || []).join(" ").toLowerCase();
      if (hay.indexOf(state.search.toLowerCase()) === -1) return false;
    }
    return true;
  }

  // ------------------------------------------------------------ sections

  function renderCategories(events) {
    var host = document.getElementById("category-groups");
    if (!host) return;
    host.replaceChildren();

    var groups = {};
    events.forEach(function (event) {
      var label = event.category_label || "Other experiences";
      (groups[label] = groups[label] || []).push(event);
    });

    var PRIORITY = {
      "Participating workshops": 1,
      "Culture": 2,
      "General": 3
    };
    var labels = Object.keys(groups).sort(function (a, b) {
      var pa = PRIORITY[a] || 99;
      var pb = PRIORITY[b] || 99;
      if (pa !== pb) return pa - pb;
      if (groups[b].length !== groups[a].length) return groups[b].length - groups[a].length;
      return a.localeCompare(b);
    });

    labels.forEach(function (label) {
      var block = el("div", "category-block");
      var head = el("div", "section-head");
      head.appendChild(el("h3", null, label));
      var note = el("p", "section-note");
      note.textContent = groups[label].length === 1 ? "1 event" : groups[label].length + " events";
      head.appendChild(note);
      block.appendChild(head);
      var grid = el("div", "card-grid");
      groups[label].forEach(function (event) { grid.appendChild(buildCard(event)); });
      block.appendChild(grid);
      host.appendChild(block);
    });

    toggleSection("categories", events.length > 0 && labels.length > 1);
  }

  function renderVisible() {
    var events = sortCardsForDisplay(state.allEvents.filter(passesInteractiveFilters));
    state.events = events;

    var meta = LANE_META[state.view] || LANE_META.community;
    var eyebrowEl = document.getElementById("page-eyebrow");
    if (eyebrowEl && state.mode === "scored") eyebrowEl.textContent = meta.eyebrow;
    document.getElementById("week-heading").textContent =
      state.mode === "scored" ? meta.heading : "This week in Berlin";

    var dates = events.map(function (e) { return e.date; }).filter(Boolean).sort();
    var allDates = state.allEvents.map(function (e) { return e.date; }).filter(Boolean).sort();
    var rangeDates = dates.length ? dates : allDates;
    document.getElementById("week-range").textContent =
      rangeDates.length ? fmtRange(rangeDates[0], rangeDates[rangeDates.length - 1]) : "";

    var workshops = state.view === "community"
      ? events.filter(function (e) {
          return hasTag(e.tags || [], "participating workshops") && isFree(e);
        })
      : [];
    var free = events.filter(isFree);
    fillGrid("workshops-grid", workshops);
    fillGrid("free-grid", free);
    if (state.view === "community") {
      toggleSection("selection", false);
    } else {
      fillGrid("selection-grid", events);
    }
    fillGrid("affordable-grid", events.filter(function (e) { return !isFree(e); }));
    renderCategories(events);

    if (events.length) {
      document.getElementById("empty").hidden = true;
      document.getElementById("week-sub").textContent =
        meta.sub + " Showing " + events.length +
        (events.length === 1 ? " event" : " events") +
        (workshops.length ? " (" + workshops.length + " free workshops, " + free.length + " free total)." :
          (free.length ? " (" + free.length + " free)." : "."));
    } else {
      fillGrid("workshops-grid", []);
      fillGrid("free-grid", []);
      fillGrid("selection-grid", []);
      fillGrid("affordable-grid", []);
      toggleSection("categories", false);
      showEmpty(
        state.allEvents.length ? "No events match your current filters" : "No matching events right now",
        state.allEvents.length
          ? "Try clearing the search box, turning off Free only, or switching Availability to Show all."
          : "No events in this category lane were found in the latest Berlin synthesis."
      );
    }

    document.getElementById("status").replaceChildren();
  }

  function renderScoredPayload(payload) {
    state.mode = "scored";
    var raw = (payload && payload.events) || [];
    var adapted = [];
    raw.forEach(function (ev) {
      if (!ev || !ev.title || !ev.date) return;
      if (ev.event_status === "cancelled") return;
      var card = adaptScoredEvent(ev, state.view);
      if (!matchesLane(card.tags, state.view, isFree(card))) return;
      if (state.view === "community" && isExcludedFromCommunity(card)) return;
      adapted.push(card);
    });
    state.allEvents = collapseMultidateCards(adapted);

    var generated = payload && payload.generated_at ? payload.generated_at : "recently";
    document.getElementById("freshness").textContent =
      "Updated " + generated + " · " + state.allEvents.length +
      " events in this view (from " + raw.length + " scored Berlin events).";

    renderVisible();
  }

  function renderIssue(issue) {
    state.mode = "issue";
    state.issue = issue;
    var issueEvents = (issue.events || []).filter(function (event) {
      if (!event || !event.title || !event.date) return false;
      if (state.view === "community" && isExcludedFromCommunity(event)) return false;
      return true;
    });
    state.allEvents = collapseMultidateCards(issueEvents);
    var week = issue.issue_week || {};
    document.getElementById("freshness").textContent =
      "Published " + (fmtTimestamp(issue.published_at) || "recently") +
      " · week of " + (week.start || "?") + " to " + (week.end || "?") +
      " · " + state.allEvents.length + " approved events.";
    renderVisible();
  }

  var EMPTY_COPY = "No events matched this view in the current synthesis.";

  function showEmpty(heading, copy) {
    document.getElementById("status").replaceChildren();
    document.getElementById("empty").hidden = false;
    document.getElementById("empty-heading").textContent =
      heading || "No matching events right now";
    document.getElementById("empty-copy").textContent = copy || EMPTY_COPY;
  }

  function showError(message) {
    var status = document.getElementById("status");
    status.replaceChildren();
    status.appendChild(el("p", "status-error", message));
  }

  function wireControls() {
    var searchEl = document.getElementById("lane-search");
    if (searchEl) {
      searchEl.addEventListener("input", function (e) {
        state.search = e.target.value || "";
        renderVisible();
      });
    }
    var freeEl = document.getElementById("lane-free");
    if (freeEl) {
      freeEl.addEventListener("change", function (e) {
        state.freeOnly = Boolean(e.target.checked);
        renderVisible();
      });
    }
    var availEl = document.getElementById("lane-availability");
    if (availEl) {
      availEl.addEventListener("change", function (e) {
        state.availability = e.target.value || "hide";
        renderVisible();
      });
    }
  }

  // ----------------------------------------------------------------- boot

  function loadIssueFallback() {
    return fetch(DATA_URL, { cache: "no-cache" })
      .then(function (response) {
        if (response.status === 404) {
          showEmpty("No approved issue for this week yet");
          return null;
        }
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (issue) {
        if (!issue) return;
        if (!issue.events || !issue.events.length) {
          showEmpty("This week's issue contains no events");
          return;
        }
        renderIssue(issue);
      });
  }

  function load() {
    var body = document.body;
    state.view = (body && body.getAttribute("data-view")) || "community";
    var scoredUrl = body && body.getAttribute("data-scored-url");
    wireControls();

    if (scoredUrl) {
      fetch(scoredUrl, { cache: "no-cache" })
        .then(function (response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(renderScoredPayload)
        .catch(function (error) {
          showError("Could not load events (" + error.message + ").");
          showEmpty("The event data could not be read",
            "Could not load events_scored.json for this category page.");
        });
      return;
    }

    loadIssueFallback().catch(function (error) {
      showError("Could not load this week's picks (" + error.message + ").");
      showEmpty("The published data could not be read");
    });
  }

  if (typeof window !== "undefined") {
    window.BerlinCommunityLanes = {
      contentTags: contentTags,
      matchesLane: matchesLane,
      laneCategoryLabel: laneCategoryLabel,
      isExcludedFromCommunity: isExcludedFromCommunity,
      collapseMultidateCards: collapseMultidateCards,
      sortCardsForDisplay: sortCardsForDisplay,
      computePositiveBoost: computePositiveBoost,
      buildEventICS: buildEventICS,
      icsFilename: icsFilename
    };
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", load);
    } else {
      load();
    }
  }
})();
