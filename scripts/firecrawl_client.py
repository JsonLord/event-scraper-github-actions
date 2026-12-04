"""Firecrawl v2 API client for bypassing edge bot challenges and JS-heavy listings."""
from __future__ import annotations

import logging
import os
from typing import Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_FIRECRAWL_ENDPOINT = "https://api.firecrawl.dev/v2/scrape"


class FirecrawlClient:
    """Thin, fail-closed client for Firecrawl's /v2/scrape endpoint."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        timeout: int = 60,
    ):
        self.api_key = (
            api_key if api_key is not None else os.environ.get("FIRECRAWL_API_KEY", "")
        ).strip()
        self.endpoint = (
            endpoint or os.environ.get("FIRECRAWL_API_ENDPOINT", DEFAULT_FIRECRAWL_ENDPOINT)
        ).strip()
        self.timeout = timeout
        self.enabled = bool(self.api_key)

    def scrape_html(self, url: str) -> Optional[str]:
        """Fetch rendered HTML for a URL using Firecrawl.

        Returns None immediately when FIRECRAWL_API_KEY is unset so local runs
        and unit tests never issue unexpected network calls.
        """
        if not self.enabled:
            logger.debug("Firecrawl skipped: FIRECRAWL_API_KEY is not set")
            return None

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "url": url,
            "formats": ["html"],
        }
        try:
            resp = requests.post(
                self.endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
        except requests.exceptions.RequestException as exc:
            logger.warning(f"Firecrawl request failed for {url}: {exc}")
            return None

        if resp.status_code != 200:
            logger.warning(
                f"Firecrawl returned HTTP {resp.status_code} for {url}: {resp.text[:200]}"
            )
            return None

        try:
            data = resp.json()
        except ValueError:
            logger.warning(f"Firecrawl returned invalid JSON for {url}")
            return None

        if not isinstance(data, dict) or not data.get("success"):
            logger.warning(f"Firecrawl scrape unsuccessful for {url}")
            return None

        html = (data.get("data") or {}).get("html") or ""
        if not isinstance(html, str) or not html.strip():
            logger.warning(f"Firecrawl returned empty HTML for {url}")
            return None

        logger.info(f"Firecrawl scraped {url} ({len(html)} bytes)")
        return html


def fetch_firecrawl_html(url: str, timeout: int = 60) -> Optional[str]:
    """Convenience helper to fetch rendered HTML via Firecrawl when configured."""
    return FirecrawlClient(timeout=timeout).scrape_html(url)
