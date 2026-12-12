#!/usr/bin/env python3
"""Visual fallback image discovery for events without artwork.

For events missing ``image_url``:
1. Searches the event title via DuckDuckGo Image Search (with graceful fallback
   to Openverse / Wikimedia Commons when DuckDuckGo challenges a datacenter IP)
   to retrieve 10 candidate images.
2. Downloads and verifies the candidate raster images so broken links and
   non-image responses never reach the model or the published site, encoding
   compact base64 data URIs so the vision model never needs external internet
   egress from GPU compute nodes.
3. Queries the OpenAI-compatible vision endpoint ``alias-jev`` (Helmholtz
   Blablador by default) to visually pick the single candidate that best
   represents the event title, attaching it to the event record.

Like ``image_utils.py``, every entry point here is non-fatal decoration:
missing credentials, network timeouts, or API errors never invalidate or drop
an event.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from image_utils import looks_decorative, resolve_image_url

logger = logging.getLogger(__name__)

DEFAULT_JEV_BASE_URL = "https://api.helmholtz-blablador.fz-juelich.de/v1"
DEFAULT_JEV_MODEL = "alias-jev"
DEFAULT_CANDIDATE_COUNT = 10
DEFAULT_MAX_EVENTS = 200

IMAGE_DOWNLOAD_TIMEOUT = (3.05, 8.0)
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
# Keep base64 payloads compact so 10 images fit comfortably inside API gateway
# body limits (~30-60 KB per image).
COMPACT_IMAGE_THRESHOLD_BYTES = 240 * 1024
VISION_TIMEOUT = (8.0, 90.0)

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

    resolved_model = (
        model if model is not None else (os.environ.get("JEV_MODEL") or DEFAULT_JEV_MODEL)
    ).strip() or DEFAULT_JEV_MODEL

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


def _search_open_image_fallbacks(query: str, limit: int, session=None) -> List[Dict[str, str]]:
    """Keyless fallback (Openverse + Wikimedia Commons) if DuckDuckGo blocks datacenter IPs."""
    try:
        import requests
    except Exception:  # noqa: BLE001
        return []

    getter = session.get if session is not None else requests.get
    out: List[Dict[str, str]] = []
    seen = set()

    try:
        resp = getter(
            "https://api.openverse.org/v1/images/",
            params={"q": query, "page_size": min(max(limit * 2, 10), 20)},
            headers={"User-Agent": "BerlinEventScraper/1.0"},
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

    try:
        resp = getter(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": str(max(limit * 2, 12)),
                "prop": "imageinfo",
                "iiprop": "url|mime",
                "iiurlwidth": "640",
                "format": "json",
            },
            headers={
                "User-Agent": (
                    "BerlinEventScraper/1.0 "
                    "(https://github.com/JsonLord/event-scraper-github-actions)"
                )
            },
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


def search_images_for_title(
    title: str,
    count: int = DEFAULT_CANDIDATE_COUNT,
    session=None,
) -> List[Dict[str, str]]:
    """Retrieve up to ``count`` (default 10) candidate images for an event title."""
    query = " ".join(str(title or "").split()).strip()
    if not query or count <= 0:
        return []

    # Request a small buffer above `count` so download/content-type verification
    # still leaves 10 valid visual candidates whenever available.
    target = max(count, DEFAULT_CANDIDATE_COUNT)
    fetch_pool = target + 5

    candidates = _search_duckduckgo_ddgs(query, fetch_pool)
    seen = {c["image_url"] for c in candidates}

    if len(candidates) < target:
        for cand in _search_duckduckgo_http(query, fetch_pool, session=session):
            if cand["image_url"] not in seen:
                seen.add(cand["image_url"])
                candidates.append(cand)
                if len(candidates) >= fetch_pool:
                    break

    if len(candidates) < target:
        for cand in _search_open_image_fallbacks(query, fetch_pool, session=session):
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
    try:
        response = getter(
            url,
            timeout=IMAGE_DOWNLOAD_TIMEOUT,
            stream=True,
            allow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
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


def prepare_visual_candidates(
    candidates: Sequence[Dict[str, str]],
    max_candidates: int = DEFAULT_CANDIDATE_COUNT,
    session=None,
    downloader: Optional[Callable[[str], Optional[Tuple[bytes, str]]]] = None,
) -> List[Dict[str, str]]:
    """Verify candidate URLs and attach ``data_url`` for up to ``max_candidates`` (10) images."""
    fetch_bytes = downloader or (lambda u: _download_raster_bytes(u, session=session))
    prepared: List[Dict[str, str]] = []
    for cand in candidates:
        if len(prepared) >= max_candidates:
            break
        image_url = cand.get("image_url") or ""
        downloaded = fetch_bytes(image_url)
        if not downloaded:
            continue
        raw_bytes, mime = downloaded
        # If the full image is large and a separate thumbnail URL exists, prefer
        # the smaller thumbnail bytes for the prompt when Pillow isn't resizing,
        # while keeping the verified full `image_url` for publication.
        visual_bytes, visual_mime = raw_bytes, mime
        thumb_url = cand.get("thumbnail_url") or ""
        if len(raw_bytes) > COMPACT_IMAGE_THRESHOLD_BYTES and thumb_url and thumb_url != image_url:
            thumb_dl = fetch_bytes(thumb_url)
            if thumb_dl and len(thumb_dl[0]) < len(raw_bytes):
                visual_bytes, visual_mime = thumb_dl
        prepared.append(
            {
                "image_url": image_url,
                "title": cand.get("title") or "",
                "source": cand.get("source") or "duckduckgo",
                "data_url": _compact_data_url(visual_bytes, visual_mime),
            }
        )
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


def _chat_completions_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/chat/completions"):
        return trimmed
    if trimmed.endswith("/v1"):
        return f"{trimmed}/chat/completions"
    return f"{trimmed}/v1/chat/completions"


def pick_best_image_with_jev(
    title: str,
    visual_candidates: Sequence[Dict[str, str]],
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    transport=None,
) -> Optional[Dict[str, str]]:
    """Ask the vision-capable ``alias-jev`` endpoint to choose the best candidate image."""
    if not visual_candidates:
        return None
    cfg = resolve_jev_config(api_key=api_key, base_url=base_url, model=model)
    if not cfg["api_key"]:
        return None

    if transport is None:
        try:
            import requests as transport  # type: ignore[no-redef]
        except Exception:  # noqa: BLE001
            return None

    endpoint = _chat_completions_url(cfg["base_url"])
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    user_content: List[Dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Event title: {title}\n"
                f"Inspect the {len(visual_candidates)} candidate images below (1..{len(visual_candidates)}) "
                "and pick the single image that visually represents this event title best."
            ),
        }
    ]
    for idx, cand in enumerate(visual_candidates, start=1):
        caption = f" ({cand['title']})" if cand.get("title") else ""
        user_content.append({"type": "text", "text": f"Candidate {idx}{caption}:"})
        user_content.append(
            {
                "type": "image_url",
                "image_url": {"url": cand["data_url"]},
            }
        )

    body = {
        "model": cfg["model"],
        "temperature": 0.0,
        "max_tokens": 256,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a visual curator for a Berlin cultural events guide. "
                    "Select the candidate image (1..N) that best visually represents the event title. "
                    "Prefer clear, relevant photography or stage/event artwork; avoid unrelated photos, "
                    "generic logos, watermarks, or unreadable text banners. "
                    'Reply ONLY with JSON: {"best_index": <integer 1..N>}.'
                ),
            },
            {"role": "user", "content": user_content},
        ],
    }

    try:
        resp = transport.post(endpoint, headers=headers, json=body, timeout=VISION_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        logger.warning("alias-jev vision request failed for %r: %s", title, type(exc).__name__)
        return None

    if resp.status_code == 200:
        try:
            text = _extract_message_text(resp.json())
        except ValueError:
            text = ""
        choice = _parse_choice_index(text, len(visual_candidates))
        if choice is not None:
            return visual_candidates[choice - 1]
        return None

    # Automatic fallback when a vLLM deployment restricts images-per-prompt (e.g. 1 image per call).
    err_preview = (getattr(resp, "text", "") or "")[:300].lower()
    if resp.status_code == 400 and any(
        hint in err_preview for hint in ("per prompt", "at most", "too many images", "limit-mm", "image")
    ):
        best_cand: Optional[Dict[str, str]] = None
        best_score = -1.0
        for cand in visual_candidates:
            single_body = {
                "model": cfg["model"],
                "temperature": 0.0,
                "max_tokens": 128,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Score from 0 to 10 how well this image visually represents the Berlin event title. "
                            'Reply ONLY with JSON: {"score": <number 0..10>}.'
                        ),
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"Event title: {title}"},
                            {"type": "image_url", "image_url": {"url": cand["data_url"]}},
                        ],
                    },
                ],
            }
            try:
                single_resp = transport.post(
                    endpoint, headers=headers, json=single_body, timeout=VISION_TIMEOUT
                )
                if single_resp.status_code != 200:
                    continue
                score = _parse_score_value(_extract_message_text(single_resp.json()))
                if score > best_score:
                    best_score = score
                    best_cand = cand
            except Exception:  # noqa: BLE001
                continue
        if best_cand is not None and best_score > 0:
            return best_cand

    logger.warning("alias-jev returned HTTP %s for %r", resp.status_code, title)
    return None


def enrich_events_with_jev_images(
    events: Iterable[Dict[str, Any]],
    *,
    candidate_count: int = DEFAULT_CANDIDATE_COUNT,
    max_events: Optional[int] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    search_fn: Optional[Callable[[str, int], List[Dict[str, str]]]] = None,
    prepare_fn: Optional[Callable[[Sequence[Dict[str, str]], int], List[Dict[str, str]]]] = None,
    picker_fn: Optional[Callable[[str, Sequence[Dict[str, str]]], Optional[Dict[str, str]]]] = None,
) -> Dict[str, Any]:
    """Populate missing ``image_url`` fields across ``events`` using 10-image search + ``alias-jev``."""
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

    do_search = search_fn or (lambda t, n: search_images_for_title(t, count=n))
    do_prepare = prepare_fn or (lambda cands, n: prepare_visual_candidates(cands, max_candidates=n))
    do_pick = picker_fn or (
        lambda t, cands: pick_best_image_with_jev(
            t,
            cands,
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            model=cfg["model"],
        )
    )

    cache: Dict[str, Optional[Dict[str, str]]] = {}
    checked_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    for event in missing:
        title = " ".join(str(event.get("title") or "").split()).strip()
        if not title:
            continue
        cache_key = title.lower()
        if cache_key not in cache:
            if stats["unique_titles_queried"] >= limit:
                continue
            stats["unique_titles_queried"] += 1
            try:
                raw_candidates = do_search(title, candidate_count)
                visual_candidates = do_prepare(raw_candidates, candidate_count)
                chosen = do_pick(title, visual_candidates) if visual_candidates else None
            except Exception as exc:  # noqa: BLE001 - decoration must never fail the pipeline
                logger.warning("Visual image enrichment error for %r: %s", title, type(exc).__name__)
                chosen = None
            cache[cache_key] = chosen

        winner = cache.get(cache_key)
        if winner and winner.get("image_url"):
            event["image_url"] = winner["image_url"]
            event["image_source"] = "jev_visual_search"
            event["image_verified"] = True
            event["image_checked_at"] = checked_at
            stats["enriched"] += 1

    return stats
