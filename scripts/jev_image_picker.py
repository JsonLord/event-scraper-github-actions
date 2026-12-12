#!/usr/bin/env python3
"""Visual fallback image discovery for events without artwork.

For events missing ``image_url``:
1. Searches the event title (with description keyword fallback) via DuckDuckGo
   Image Search (with graceful fallback to Openverse / Wikimedia Commons when
   DuckDuckGo challenges a datacenter IP) to retrieve 10 candidate images.
2. Downloads and verifies the candidate raster images so broken links and
   non-image responses never reach the model or the published site, encoding
   compact base64 data URIs so GPU compute nodes never need external egress.
3. Queries the lightweight Helmholtz ``alias-clef`` (``clef-flash``) System-1
   structured decision endpoint (``/v1/systemone``) with zero output tokens to
   visually pick the single candidate image that best represents the event
   description and title, attaching it to the event record.

Like ``image_utils.py``, every entry point here is non-fatal decoration:
missing credentials, network timeouts, or API errors never invalidate or drop
an event.
"""

from __future__ import annotations

import base64
import inspect
import io
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from image_utils import looks_decorative, resolve_image_url

logger = logging.getLogger(__name__)
logging.getLogger("ddgs").setLevel(logging.CRITICAL)
logging.getLogger("primp").setLevel(logging.CRITICAL)

DEFAULT_JEV_BASE_URL = "https://api.helmholtz-blablador.fz-juelich.de/v1"
DEFAULT_JEV_MODEL = "alias-clef"
DEFAULT_CANDIDATE_COUNT = 10
DEFAULT_MAX_EVENTS = 300

IMAGE_DOWNLOAD_TIMEOUT = (3.05, 8.0)
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
# Keep base64 payloads compact so 10 images fit comfortably inside /v1/systemone's
# 16k context window (~3-5k input tokens total, 0 output tokens).
COMPACT_IMAGE_THRESHOLD_BYTES = 180 * 1024
VISION_TIMEOUT = (8.0, 45.0)

RASTER_CONTENT_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BOT_USER_AGENT = (
    "BerlinEventScraper/1.0 "
    "(https://github.com/JsonLord/event-scraper-github-actions)"
)

_DDG_CONSECUTIVE_FAILURES = 0
_DDG_CIRCUIT_OPEN_THRESHOLD = 1


def _strip_jsonc_comments(raw: str) -> str:
    text = re.sub(r"^\s*//.*$", "", raw, flags=re.MULTILINE)
    return re.sub(r",\s*([}\]])", r"\1", text)


def _local_provider_config() -> Dict[str, str]:
    """Read local OpenCode / Hermes Helmholtz config when env vars are unset."""
    opencode_raw = os.environ.get("OPENCODE_CONFIG_PATH", "").strip()
    opencode_path = (
        Path(opencode_raw)
        if opencode_raw
        else Path.home() / ".config" / "opencode" / "opencode.jsonc"
    )
    if opencode_path.is_file():
        try:
            data = json.loads(_strip_jsonc_comments(opencode_path.read_text(encoding="utf-8")))
            helmholtz = ((data.get("provider") or {}).get("helmholtz")) or {}
            if isinstance(helmholtz, dict):
                opts = helmholtz.get("options") if isinstance(helmholtz.get("options"), dict) else {}
                base_url = str(opts.get("baseURL") or helmholtz.get("baseURL") or "").strip()
                api_key = str(opts.get("apiKey") or helmholtz.get("apiKey") or "").strip()
                if api_key in ("__APIKEY_ENV__", "__ABSENT__"):
                    api_key = ""
                out: Dict[str, str] = {}
                if base_url:
                    out["base_url"] = base_url
                if api_key:
                    out["api_key"] = api_key
                if out:
                    return out
        except (OSError, ValueError):
            pass

    hermes_path = Path.home() / ".hermes" / "config.yaml"
    if hermes_path.is_file():
        try:
            import yaml

            cfg = yaml.safe_load(hermes_path.read_text(encoding="utf-8")) or {}
            model_cfg = cfg.get("model") if isinstance(cfg, dict) else {}
            if isinstance(model_cfg, dict):
                out = {}
                if model_cfg.get("base_url"):
                    out["base_url"] = str(model_cfg["base_url"]).strip()
                if model_cfg.get("api_key"):
                    out["api_key"] = str(model_cfg["api_key"]).strip()
                if out:
                    return out
        except Exception:  # noqa: BLE001
            pass
    return {}


def resolve_jev_config(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
) -> Dict[str, str]:
    """Resolve (api_key, base_url, model) for the vision-capable ``alias-jev`` endpoint."""
    try:
        from dotenv import load_dotenv

        load_dotenv(override=False)
    except Exception:  # noqa: BLE001
        pass

    resolved_key = (
        api_key
        if api_key is not None
        else (
            os.environ.get("HELMHOLTZ_API_KEY")
            or os.environ.get("JEV_API_KEY")
            or os.environ.get("BLABLADOR_API_KEY")
            or os.environ.get("AGY_PROVIDER_API_KEY")
            or ""
        )
    ).strip()

    resolved_url = (
        base_url
        if base_url is not None
        else (
            os.environ.get("JEV_BASE_URL")
            or os.environ.get("HELMHOLTZ_BASE_URL")
            or os.environ.get("AGY_PROVIDER_BASE_URL")
            or ""
        )
    ).strip()

    if not resolved_key or not resolved_url:
        local_cfg = _local_provider_config()
        if not resolved_key:
            resolved_key = local_cfg.get("api_key", "")
        if not resolved_url:
            resolved_url = local_cfg.get("base_url", "")

    if not resolved_url:
        resolved_url = DEFAULT_JEV_BASE_URL

    raw_model = (
        model if model is not None else (os.environ.get("JEV_MODEL") or DEFAULT_JEV_MODEL)
    ).strip() or DEFAULT_JEV_MODEL
    if raw_model.lower() in ("alias-cleg", "alias-jev"):
        resolved_model = DEFAULT_JEV_MODEL
    else:
        resolved_model = raw_model

    return {
        "api_key": resolved_key,
        "base_url": resolved_url.rstrip("/"),
        "model": resolved_model,
    }


def _normalize_candidate(
    image_url: Any,
    thumbnail_url: Any = "",
    title: Any = "",
    source: str = "duckduckgo",
) -> Optional[Dict[str, str]]:
    url = resolve_image_url(str(image_url or "").strip(), "")
    if not url or url.lower().endswith(".svg"):
        return None
    if looks_decorative(url, str(title or "")):
        return None
    thumb = resolve_image_url(str(thumbnail_url or "").strip(), "")
    if thumb and (thumb.lower().endswith(".svg") or looks_decorative(thumb)):
        thumb = ""
    return {
        "image_url": url,
        "thumbnail_url": thumb,
        "title": str(title or "").strip()[:140],
        "source": source,
    }


def _search_duckduckgo_ddgs(query: str, limit: int) -> List[Dict[str, str]]:
    """Primary DuckDuckGo Image Search via ``ddgs``."""
    try:
        from ddgs import DDGS
    except Exception:  # noqa: BLE001
        return []
    try:
        raw_items = list(
            DDGS().images(
                query,
                region="de-de",
                safesearch="moderate",
                max_results=max(limit * 2, 20),
                backend="duckduckgo",
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("ddgs DuckDuckGo image search unavailable for %r: %s", query, type(exc).__name__)
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        cand = _normalize_candidate(
            item.get("image"),
            item.get("thumbnail"),
            item.get("title"),
            source="duckduckgo",
        )
        if not cand or cand["image_url"] in seen:
            continue
        seen.add(cand["image_url"])
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def _search_duckduckgo_http(query: str, limit: int, session=None) -> List[Dict[str, str]]:
    """Direct HTTP DuckDuckGo ``i.js`` image search (never solves challenges)."""
    try:
        import requests
    except Exception:  # noqa: BLE001
        return []

    http = session or requests.Session()
    try:
        landing = http.get(
            "https://duckduckgo.com/",
            params={"q": query},
            headers={"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9,en;q=0.8"},
            timeout=IMAGE_DOWNLOAD_TIMEOUT,
        )
        match = re.search(r"""vqd=['"]?([\d-]+)['"]?""", landing.text or "")
        if not match:
            return []
        resp = http.get(
            "https://duckduckgo.com/i.js",
            params={
                "o": "json",
                "q": query,
                "l": "de-de",
                "vqd": match.group(1),
                "p": "1",
            },
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, */*",
                "Referer": "https://duckduckgo.com/",
            },
            timeout=IMAGE_DOWNLOAD_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        if not isinstance(payload, dict) or "challenge" in payload:
            return []
        results = payload.get("results") or []
    except Exception:  # noqa: BLE001
        return []

    out: List[Dict[str, str]] = []
    seen = set()
    for item in results:
        if not isinstance(item, dict):
            continue
        cand = _normalize_candidate(
            item.get("image"),
            item.get("thumbnail"),
            item.get("title"),
            source="duckduckgo",
        )
        if not cand or cand["image_url"] in seen:
            continue
        seen.add(cand["image_url"])
        out.append(cand)
        if len(out) >= limit:
            break
    return out


_STOP_QUERY_WORDS = frozenset(
    {
        "und",
        "oder",
        "der",
        "die",
        "das",
        "den",
        "dem",
        "des",
        "ein",
        "eine",
        "einer",
        "einem",
        "mit",
        "für",
        "von",
        "vom",
        "aus",
        "bei",
        "beim",
        "zum",
        "zur",
        "auf",
        "im",
        "in",
        "am",
        "an",
        "the",
        "and",
        "for",
        "with",
        "from",
        "live",
        "berlin",
        "berliner",
        "open",
        "teil",
        "part",
        "uhr",
        "vol",
        "edition",
        "special",
        "abend",
        "night",
        "show",
        "day",
        "tag",
        "uk",
        "de",
        "en",
    }
)


def _fallback_query_variants(query: str) -> List[str]:
    """Generate progressive query relaxations so boolean-AND image APIs yield 10 candidates."""
    variants: List[str] = []

    def _add(val: str) -> None:
        norm = " ".join(val.split()).strip()
        if len(norm) >= 2 and norm not in variants:
            variants.append(norm)

    no_brackets = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", query)
    cleaned = re.sub(r"[*•|/\\–—―:;!?,.\"“”„'’]+", " ", no_brackets)
    _add(cleaned)
    _add(query)

    for seg in re.split(r"\s*(?:[:|–—/]| - )\s*", no_brackets):
        seg_clean = re.sub(r"[*•\"“”„'’!?,.]+", " ", seg)
        _add(seg_clean)

    words = [
        w
        for w in re.findall(r"[A-Za-zÄÖÜäöüß0-9]{3,}", cleaned)
        if w.lower() not in _STOP_QUERY_WORDS
    ]
    if len(words) >= 2:
        _add(f"{words[0]} {words[1]}")
    for word in sorted(words, key=len, reverse=True)[:3]:
        _add(word)
    return variants


def _search_open_image_fallbacks(query: str, limit: int, session=None) -> List[Dict[str, str]]:
    """Keyless fallback (Openverse + Wikimedia Commons) if DuckDuckGo blocks datacenter IPs."""
    try:
        import requests
    except Exception:  # noqa: BLE001
        return []

    getter = session.get if session is not None else requests.get
    out: List[Dict[str, str]] = []
    seen = set()
    variants = _fallback_query_variants(query)

    for variant in variants[:1]:
        if len(out) >= limit:
            return out
        try:
            resp = getter(
                "https://api.openverse.org/v1/images/",
                params={"q": variant, "page_size": min(max(limit, 10), 20)},
                headers={"User-Agent": BOT_USER_AGENT},
                timeout=IMAGE_DOWNLOAD_TIMEOUT,
            )
            if resp.status_code == 200:
                for item in (resp.json().get("results") or []):
                    if not isinstance(item, dict):
                        continue
                    cand = _normalize_candidate(
                        item.get("url"),
                        item.get("thumbnail"),
                        item.get("title"),
                        source="openverse",
                    )
                    if cand and cand["image_url"] not in seen:
                        seen.add(cand["image_url"])
                        out.append(cand)
                        if len(out) >= limit:
                            return out
        except Exception:  # noqa: BLE001
            pass

    for variant in variants:
        if len(out) >= limit:
            return out
        try:
            resp = getter(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": f"{variant} filetype:bitmap",
                    "gsrnamespace": "6",
                    "gsrlimit": str(max(limit, 12)),
                    "prop": "imageinfo",
                    "iiprop": "url|mime",
                    "iiurlwidth": "640",
                    "format": "json",
                },
                headers={"User-Agent": BOT_USER_AGENT},
                timeout=IMAGE_DOWNLOAD_TIMEOUT,
            )
            if resp.status_code == 200:
                pages = ((resp.json().get("query") or {}).get("pages")) or {}
                for page in pages.values():
                    if not isinstance(page, dict):
                        continue
                    info = ((page.get("imageinfo") or [{}])[0]) or {}
                    mime = str(info.get("mime") or "").lower()
                    if mime and mime not in RASTER_CONTENT_TYPES:
                        continue
                    cand = _normalize_candidate(
                        info.get("thumburl") or info.get("url"),
                        info.get("thumburl"),
                        str(page.get("title") or "").removeprefix("File:"),
                        source="wikimedia",
                    )
                    if cand and cand["image_url"] not in seen:
                        seen.add(cand["image_url"])
                        out.append(cand)
                        if len(out) >= limit:
                            return out
        except Exception:  # noqa: BLE001
            pass

    return out


def _description_search_phrase(description: str) -> str:
    """Extract a concise visual search phrase from an event description when title search is sparse."""
    cleaned = re.sub(r"https?://\S+", " ", str(description or ""))
    cleaned = re.sub(r"\b\d{1,2}[.:]\d{2}(?:[.:]\d{2,4})?\b", " ", cleaned)
    noise = _STOP_QUERY_WORDS | {
        "tickets",
        "ticket",
        "eintritt",
        "frei",
        "free",
        "eur",
        "euro",
        "mon",
        "tue",
        "wed",
        "thu",
        "fri",
        "sat",
        "sun",
        "montag",
        "dienstag",
        "mittwoch",
        "donnerstag",
        "freitag",
        "samstag",
        "sonntag",
    }
    words: List[str] = []
    seen_w: set[str] = set()
    for w in re.findall(r"[A-Za-zÄÖÜäöüß]{4,}", cleaned):
        wl = w.lower()
        if wl in noise or wl in seen_w:
            continue
        seen_w.add(wl)
        words.append(w)
        if len(words) >= 4:
            break
    return " ".join(words)


def search_images_for_title(
    title: str,
    count: int = DEFAULT_CANDIDATE_COUNT,
    session=None,
    *,
    description: str = "",
) -> List[Dict[str, str]]:
    """Retrieve up to ``count`` (default 10) candidate images for an event title (with description fallback)."""
    global _DDG_CONSECUTIVE_FAILURES
    query = " ".join(str(title or "").split()).strip()
    if not query or count <= 0:
        return []

    # Request a small buffer above `count` so download/content-type verification
    # still leaves 10 valid visual candidates whenever available.
    target = max(count, DEFAULT_CANDIDATE_COUNT)
    fetch_pool = target + 5

    candidates: List[Dict[str, str]] = []
    seen: set[str] = set()

    use_ddg = session is not None or _DDG_CONSECUTIVE_FAILURES < _DDG_CIRCUIT_OPEN_THRESHOLD
    if use_ddg:
        candidates = _search_duckduckgo_ddgs(query, fetch_pool)
        seen = {c["image_url"] for c in candidates}

        if len(candidates) < target:
            for cand in _search_duckduckgo_http(query, fetch_pool, session=session):
                if cand["image_url"] not in seen:
                    seen.add(cand["image_url"])
                    candidates.append(cand)
                    if len(candidates) >= fetch_pool:
                        break

        if session is None:
            if candidates:
                _DDG_CONSECUTIVE_FAILURES = 0
            else:
                _DDG_CONSECUTIVE_FAILURES += 1

    if len(candidates) < target:
        for cand in _search_open_image_fallbacks(query, fetch_pool, session=session):
            if cand["image_url"] not in seen:
                seen.add(cand["image_url"])
                candidates.append(cand)
                if len(candidates) >= fetch_pool:
                    break

    if len(candidates) < target and description:
        desc_phrase = _description_search_phrase(description)
        if desc_phrase and desc_phrase.lower() != query.lower():
            for cand in _search_open_image_fallbacks(desc_phrase, fetch_pool, session=session):
                if cand["image_url"] not in seen:
                    seen.add(cand["image_url"])
                    candidates.append(cand)
                    if len(candidates) >= fetch_pool:
                        break

    return candidates


def _download_raster_bytes(
    url: str,
    session=None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> Optional[Tuple[bytes, str]]:
    """Download bounded raster image bytes and return ``(raw_bytes, mime_type)``."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        import requests
    except Exception:  # noqa: BLE001
        return None

    getter = session.get if session is not None else requests.get
    ua = (
        BOT_USER_AGENT
        if any(host in url.lower() for host in ("wikimedia.org", "wikipedia.org", "openverse.org"))
        else USER_AGENT
    )
    try:
        response = getter(
            url,
            timeout=IMAGE_DOWNLOAD_TIMEOUT,
            stream=True,
            allow_redirects=True,
            headers={
                "User-Agent": ua,
                "Accept": "image/jpeg,image/png,image/webp,image/gif,image/*;q=0.8",
            },
        )
        with response:
            if response.status_code >= 400:
                return None
            content_type = (
                (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            )
            if content_type == "image/jpg":
                content_type = "image/jpeg"
            if content_type not in RASTER_CONTENT_TYPES:
                return None
            length_header = response.headers.get("Content-Length")
            if length_header:
                try:
                    if int(length_header) > max_bytes:
                        return None
                except ValueError:
                    pass
            chunks: List[bytes] = []
            total = 0
            for chunk in response.iter_content(16384):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            raw = b"".join(chunks)
            if len(raw) < 256:
                return None
            return raw, content_type
    except Exception:  # noqa: BLE001
        return None


def _compact_data_url(raw: bytes, mime: str) -> str:
    """Encode image bytes as a compact base64 data URI for multimodal vision calls."""
    if len(raw) > COMPACT_IMAGE_THRESHOLD_BYTES:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((512, 512))
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=78, optimize=True)
                raw = buf.getvalue()
                mime = "image/jpeg"
        except Exception:  # noqa: BLE001
            pass
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _prepare_single_candidate(
    cand: Dict[str, str],
    fetch_bytes: Callable[[str], Optional[Tuple[bytes, str]]],
) -> Optional[Dict[str, str]]:
    image_url = cand.get("image_url") or ""
    downloaded = fetch_bytes(image_url)
    if not downloaded:
        return None
    raw_bytes, mime = downloaded
    visual_bytes, visual_mime = raw_bytes, mime
    thumb_url = cand.get("thumbnail_url") or ""
    if len(raw_bytes) > COMPACT_IMAGE_THRESHOLD_BYTES and thumb_url and thumb_url != image_url:
        thumb_dl = fetch_bytes(thumb_url)
        if thumb_dl and len(thumb_dl[0]) < len(raw_bytes):
            visual_bytes, visual_mime = thumb_dl
    return {
        "image_url": image_url,
        "title": cand.get("title") or "",
        "source": cand.get("source") or "duckduckgo",
        "data_url": _compact_data_url(visual_bytes, visual_mime),
    }


def prepare_visual_candidates(
    candidates: Sequence[Dict[str, str]],
    max_candidates: int = DEFAULT_CANDIDATE_COUNT,
    session=None,
    downloader: Optional[Callable[[str], Optional[Tuple[bytes, str]]]] = None,
) -> List[Dict[str, str]]:
    """Verify candidate URLs and attach ``data_url`` for up to ``max_candidates`` (10) images."""
    if not candidates or max_candidates <= 0:
        return []
    fetch_bytes = downloader or (lambda u: _download_raster_bytes(u, session=session))

    if downloader is None and session is None and len(candidates) > 1:
        from concurrent.futures import ThreadPoolExecutor

        pool_slice = list(candidates[: max_candidates + 5])
        with ThreadPoolExecutor(max_workers=min(6, len(pool_slice))) as pool:
            results = list(pool.map(lambda c: _prepare_single_candidate(c, fetch_bytes), pool_slice))
        prepared = [item for item in results if item is not None]
        return prepared[:max_candidates]

    prepared = []
    for cand in candidates:
        if len(prepared) >= max_candidates:
            break
        item = _prepare_single_candidate(cand, fetch_bytes)
        if item is not None:
            prepared.append(item)
    return prepared


def _parse_choice_index(content: str, max_index: int) -> Optional[int]:
    """Parse a 1-based ``best_index`` from a vision model response."""
    if not content or max_index <= 0:
        return None
    # Strip reasoning blocks (<think>...</think>) emitted by reasoning models.
    cleaned = re.sub(r"<think>.*?</think>", " ", content, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()

    for blob in [cleaned] + re.findall(r"\{[^{}]*\}", cleaned):
        try:
            parsed = json.loads(blob)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            for key in ("best_index", "index", "choice", "selected", "pick"):
                val = parsed.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    if 1 <= val <= max_index:
                        return val
                    if val == 0:
                        return None
                elif isinstance(val, str) and val.strip().isdigit():
                    num = int(val.strip())
                    if 1 <= num <= max_index:
                        return num
                    if num == 0:
                        return None

    key_match = re.search(r'"?(?:best_index|index|choice|pick)"?\s*[:=]\s*(\d+)', cleaned, re.I)
    if key_match:
        num = int(key_match.group(1))
        return num if 1 <= num <= max_index else None

    numbers = [int(m) for m in re.findall(r"\b(\d{1,2})\b", cleaned)]
    for num in numbers:
        if 1 <= num <= max_index:
            return num
    return None


def _parse_score_value(content: str) -> float:
    if not content:
        return -1.0
    cleaned = re.sub(r"<think>.*?</think>", " ", content, flags=re.DOTALL | re.IGNORECASE).strip()
    for blob in [cleaned] + re.findall(r"\{[^{}]*\}", cleaned):
        try:
            parsed = json.loads(blob)
            if isinstance(parsed, dict) and "score" in parsed:
                return float(parsed["score"])
        except (ValueError, TypeError):
            continue
    match = re.search(r'"?score"?\s*[:=]\s*(\d+(?:\.\d+)?)', cleaned, re.I)
    if match:
        return float(match.group(1))
    num = re.search(r"\b(10|\d(?:\.\d+)?)\b", cleaned)
    return float(num.group(1)) if num else -1.0


def _extract_message_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    msg = (choices[0] or {}).get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "output_text", None)
        ]
        return "\n".join(parts)
    return ""


def _systemone_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/systemone"):
        return trimmed
    if trimmed.endswith("/v1"):
        return f"{trimmed}/systemone"
    return f"{trimmed}/v1/systemone"


def _parse_systemone_choice(payload: Any, max_index: int) -> Optional[int]:
    """Extract a 1-based choice index from a ``/v1/systemone`` structured decision payload."""
    if not isinstance(payload, dict) or max_index <= 0:
        return None
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        return None
    best = answers.get("best_image")
    if not isinstance(best, dict):
        return None
    raw_choice = best.get("choice")
    if isinstance(raw_choice, int) and not isinstance(raw_choice, bool):
        return raw_choice if 1 <= raw_choice <= max_index else None
    if isinstance(raw_choice, str):
        token = raw_choice.strip()
        if token.lower() in ("none", "0", ""):
            return None
        if token.isdigit():
            idx = int(token)
            return idx if 1 <= idx <= max_index else None
    return None


def pick_best_image_with_jev(
    title: str,
    visual_candidates: Sequence[Dict[str, str]],
    *,
    description: str = "",
    venue: str = "",
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    transport=None,
) -> Optional[Dict[str, str]]:
    """Use ``alias-clef`` (``/v1/systemone``) to pick the candidate image matching the event description best."""
    if not visual_candidates:
        return None
    cfg = resolve_jev_config(api_key=api_key, base_url=base_url, model=model)
    if not cfg["api_key"]:
        return None

    is_live_transport = transport is None
    if transport is None:
        try:
            import requests as transport  # type: ignore[no-redef]
        except Exception:  # noqa: BLE001
            return None

    endpoint = _systemone_url(cfg["base_url"])
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    clean_title = " ".join(str(title or "").split()).strip()
    clean_desc = " ".join(str(description or "").split()).strip()[:800]
    clean_venue = " ".join(str(venue or "").split()).strip()[:160]

    state_payload: Dict[str, Any] = {
        "event_description": clean_desc or clean_title,
        "event_title": clean_title,
    }
    if clean_venue:
        state_payload["venue"] = clean_venue

    criteria: Dict[str, str] = {
        str(idx): (
            f"Attached image #{idx}"
            + (f" ({cand['title'][:80]})" if cand.get("title") else "")
            + " best visually represents event_description and event_title."
        )
        for idx, cand in enumerate(visual_candidates, start=1)
    }
    if len(visual_candidates) == 1:
        criteria["none"] = "Attached image #1 is decorative, broken, or unrelated to event_description."

    body: Dict[str, Any] = {
        "model": cfg["model"],
        "state": state_payload,
        "images": [cand["data_url"] for cand in visual_candidates],
        "questions": {
            "best_image": {
                "type": "choice",
                "instructions": (
                    f"Inspect the {len(visual_candidates)} attached candidate images "
                    f"(1..{len(visual_candidates)} in attachment order) and choose the single image "
                    "whose visual content best matches event_description (and event_title) in state. "
                    "Prefer clear, relevant subject/stage/event photography or artwork; "
                    "avoid unrelated photos, generic logos, watermarks, or unreadable text banners."
                ),
                "criteria": criteria,
            }
        },
    }

    resp = None
    max_attempts = 3 if is_live_transport else 2
    for attempt in range(max_attempts):
        try:
            resp = transport.post(endpoint, headers=headers, json=body, timeout=VISION_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            logger.warning("alias-clef systemone request failed for %r: %s", clean_title, type(exc).__name__)
            return None

        if resp.status_code in (429, 502, 503, 504) and attempt + 1 < max_attempts:
            if is_live_transport:
                time.sleep(1.0 * (attempt + 1))
            continue
        break

    if resp is None:
        return None

    if resp.status_code == 200:
        try:
            payload = resp.json()
        except ValueError:
            return None
        choice = _parse_systemone_choice(payload, len(visual_candidates))
        if choice is not None:
            return visual_candidates[choice - 1]
        return None

    # Fallback with alias-clef itself (never large models) if an upstream limit
    # rejects a multi-image batch (e.g., per-call image count or context ceiling):
    # score each candidate image individually with alias-clef's `score` question.
    err_preview = (getattr(resp, "text", "") or "")[:300].lower()
    if resp.status_code == 400 and len(visual_candidates) > 1 and any(
        hint in err_preview for hint in ("per prompt", "at most", "too many images", "limit-mm", "image", "token")
    ):
        best_cand: Optional[Dict[str, str]] = None
        best_prob = -1.0
        for cand in visual_candidates:
            single_body = {
                "model": cfg["model"],
                "state": state_payload,
                "images": [cand["data_url"]],
                "questions": {
                    "fits_description": {
                        "type": "noul",
                        "instructions": (
                            "Does the attached image visually represent event_description "
                            "(and event_title) well as artwork for a Berlin cultural events guide?"
                        ),
                    }
                },
            }
            try:
                single_resp = transport.post(
                    endpoint, headers=headers, json=single_body, timeout=VISION_TIMEOUT
                )
                if single_resp.status_code != 200:
                    continue
                ans = ((single_resp.json().get("answers") or {}).get("fits_description")) or {}
                probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
                yes_prob = float(probs.get("true", probs.get("yes", 0.0)) or 0.0)
                if yes_prob == 0.0 and ans.get("answer") is True:
                    yes_prob = float(ans.get("confidence") or 0.5)
                if yes_prob > best_prob:
                    best_prob = yes_prob
                    best_cand = cand
            except Exception:  # noqa: BLE001
                continue
        if best_cand is not None and best_prob > 0.0:
            return best_cand

    logger.warning("alias-clef returned HTTP %s for %r", resp.status_code, clean_title)
    return None


def _call_custom_picker(
    picker_fn: Callable[..., Optional[Dict[str, str]]],
    title: str,
    visual_candidates: Sequence[Dict[str, str]],
    description: str,
) -> Optional[Dict[str, str]]:
    try:
        params = list(inspect.signature(picker_fn).parameters.values())
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        positional = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if accepts_varargs or len(positional) >= 3:
            return picker_fn(title, visual_candidates, description)
    except (TypeError, ValueError):
        pass
    return picker_fn(title, visual_candidates)


def enrich_events_with_jev_images(
    events: Iterable[Dict[str, Any]],
    *,
    candidate_count: int = DEFAULT_CANDIDATE_COUNT,
    max_events: Optional[int] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    search_fn: Optional[Callable[..., List[Dict[str, str]]]] = None,
    prepare_fn: Optional[Callable[[Sequence[Dict[str, str]], int], List[Dict[str, str]]]] = None,
    picker_fn: Optional[Callable[..., Optional[Dict[str, str]]]] = None,
) -> Dict[str, Any]:
    """Populate missing ``image_url`` fields across ``events`` using 10-image search + ``alias-clef``."""
    event_list = list(events or [])
    limit = (
        int(os.environ.get("JEV_IMAGE_MAX_EVENTS", str(DEFAULT_MAX_EVENTS)) or 0)
        if max_events is None
        else int(max_events)
    )
    missing = [e for e in event_list if isinstance(e, dict) and not e.get("image_url") and e.get("title")]

    stats: Dict[str, Any] = {
        "missing_total": len(missing),
        "unique_titles_queried": 0,
        "enriched": 0,
        "status": "ok",
    }
    if not missing or limit <= 0:
        stats["status"] = "nothing_to_enrich" if not missing else "disabled"
        return stats

    cfg = resolve_jev_config(api_key=api_key, base_url=base_url, model=model)
    if picker_fn is None and not cfg["api_key"]:
        stats["status"] = "skipped_no_key"
        return stats

    def _do_search(t: str, n: int, desc: str) -> List[Dict[str, str]]:
        if search_fn is not None:
            return search_fn(t, n)
        return search_images_for_title(t, count=n, description=desc)

    do_prepare = prepare_fn or (lambda cands, n: prepare_visual_candidates(cands, max_candidates=n))

    def _do_pick(
        t: str,
        cands: Sequence[Dict[str, str]],
        desc: str,
        ven: str,
    ) -> Optional[Dict[str, str]]:
        if picker_fn is not None:
            return _call_custom_picker(picker_fn, t, cands, desc)
        return pick_best_image_with_jev(
            t,
            cands,
            description=desc,
            venue=ven,
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            model=cfg["model"],
        )

    def _event_cache_key(ev: Dict[str, Any]) -> Tuple[str, str, str, str]:
        t = " ".join(str(ev.get("title") or "").split()).strip()
        desc = " ".join(str(ev.get("description") or "").split()).strip()
        ven = " ".join(str(ev.get("venue") or "").split()).strip()
        ck = f"{t.lower()}||{desc[:240].lower()}" if desc else t.lower()
        return ck, t, desc, ven

    unique_queries: List[Tuple[str, str, str, str]] = []
    seen_keys: set[str] = set()
    for event in missing:
        ck, title, desc, ven = _event_cache_key(event)
        if not title:
            continue
        if ck not in seen_keys:
            if len(unique_queries) >= limit:
                continue
            seen_keys.add(ck)
            unique_queries.append((ck, title, desc, ven))

    stats["unique_titles_queried"] = len(unique_queries)

    def _resolve_query(item: Tuple[str, str, str, str]) -> Tuple[str, Optional[Dict[str, str]]]:
        ck, t, desc, ven = item
        try:
            raw_candidates = _do_search(t, candidate_count, desc)
            visual_candidates = do_prepare(raw_candidates, candidate_count)
            chosen = _do_pick(t, visual_candidates, desc, ven) if visual_candidates else None
        except Exception as exc:  # noqa: BLE001 - decoration must never fail the pipeline
            logger.warning("Visual image enrichment error for %r: %s", t, type(exc).__name__)
            chosen = None
        return ck, chosen

    cache: Dict[str, Optional[Dict[str, str]]] = {}
    is_live_network = search_fn is None and prepare_fn is None and picker_fn is None
    if is_live_network and len(unique_queries) > 1:
        # Warm the DuckDuckGo circuit breaker on the first item before fanning out
        # across the 4 alias-clef backend instances.
        first_ck, first_choice = _resolve_query(unique_queries[0])
        cache[first_ck] = first_choice
        if len(unique_queries) > 1:
            from concurrent.futures import ThreadPoolExecutor

            workers = min(4, len(unique_queries) - 1)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for ck, chosen in pool.map(_resolve_query, unique_queries[1:]):
                    cache[ck] = chosen
    else:
        for item in unique_queries:
            ck, chosen = _resolve_query(item)
            cache[ck] = chosen

    checked_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    for event in missing:
        ck, title, _, _ = _event_cache_key(event)
        if not title:
            continue
        winner = cache.get(ck)
        if winner and winner.get("image_url"):
            event["image_url"] = winner["image_url"]
            event["image_source"] = "jev_visual_search"
            event["image_verified"] = True
            event["image_checked_at"] = checked_at
            stats["enriched"] += 1

    return stats
