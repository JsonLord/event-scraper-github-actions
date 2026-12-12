#!/usr/bin/env python3
"""Assemble the GitHub Pages artifact from the repository's source files.

The existing workflows built the site with a handful of ``cp`` commands
inlined in YAML. That works for one page and stops working the moment there
are two: the community page must be public while its candidate files must
not, and a rule expressed as "copy this directory" cannot express that.

So the artifact is assembled here, by an explicit allowlist. Two things follow
from that choice, and both are tested:

  * The root product keeps working exactly as before - same ``index.html``,
    same ``events_scored.json``, same ``.nojekyll``.
  * Only *approved* community data is copied. A candidate or reviewed file
    has no path into the artifact at all, so publication cannot happen by
    accident when a new staging file appears.

Usage:
    python scripts/build_pages_site.py --site-dir _site --scored-json docs/events_scored.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def copy_file(source: Path, destination: Path, required: bool = True,
              notes: Optional[List[str]] = None) -> bool:
    if not source.is_file():
        if required:
            raise FileNotFoundError(f"required source file is missing: {source}")
        if notes is not None:
            notes.append(f"skipped (absent): {source}")
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True


def copy_tree(source: Path, destination: Path, notes: Optional[List[str]] = None) -> int:
    """Copy a directory's files; returns how many were copied."""
    if not source.is_dir():
        if notes is not None:
            notes.append(f"skipped (absent): {source}")
        return 0
    copied = 0
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    return copied


def empty_latest() -> Dict[str, Any]:
    return {
        "schema_version": "1.0",
        "issue_week": {"start": None, "end": None, "timezone": "Europe/Berlin"},
        "generated_at": None,
        "published_at": None,
        "count": 0,
        "events": [],
    }


LANE_PAGES: Dict[str, Dict[str, str]] = {
    "theater": {
        "title": "Berlin Theater Events — Plays &amp; Stage",
        "eyebrow": "Berlin Stage · Schauspiel · Musiktheater",
        "heading": "Theater in Berlin",
        "sub": "Plays, drama, kabarett and music-theater productions up to €20.",
    },
    "music": {
        "title": "Berlin Music &amp; Dance Events — Concerts, Club Nights &amp; Dance",
        "eyebrow": "Concerts · Club Nights · Dance",
        "heading": "Music &amp; Dance in Berlin",
        "sub": "Pure music and dance listings — concerts, DJ sets, ballet and dance floors (excluding theater cross-overs).",
    },
    "tours": {
        "title": "Berlin Guided Tours — Walks, Exhibitions &amp; Backstage",
        "eyebrow": "Walks · Architecture · Exhibitions",
        "heading": "Guided Tours in Berlin",
        "sub": "City walks, museum tours, backstage visits and Kiezspaziergänge.",
    },
}


LANE_SELECTION_SECTION = """  <section id="selection" class="section" hidden aria-labelledby="selection-heading">
    <div class="section-head">
      <h2 id="selection-heading">All matching events</h2>
      <p class="section-note" id="selection-note">Ordered by day, free events first.</p>
    </div>
    <div class="card-grid" id="selection-grid"></div>
  </section>"""


def render_lane_page(template: str, slug: str, *, nested: bool = False) -> str:
    """Derive a category-lane page (/theater/, /music/, /tours/) from community/index.html.

    ``nested=False`` renders ``/<slug>/index.html`` (one level under site root);
    ``nested=True`` renders ``/community/<slug>/index.html`` (two levels deep),
    rewriting relative asset and navigation paths so both URL styles work on a
    GitHub Pages subpath deployment.
    """
    meta = LANE_PAGES[slug]
    html = template.replace(
        "<title>Berlin Community Events — Workshops, Culture &amp; General</title>",
        f"<title>{meta['title']}</title>",
    )
    html = html.replace('data-view="community"', f'data-view="{slug}"')
    html = html.replace(
        '<p class="eyebrow" id="page-eyebrow">Community · Workshops · Culture · General</p>',
        f'<p class="eyebrow" id="page-eyebrow">{meta["eyebrow"]}</p>',
    )
    html = html.replace(
        '<h1 id="week-heading">Community picks in Berlin</h1>',
        f'<h1 id="week-heading">{meta["heading"]}</h1>',
    )
    html = html.replace(
        '<p class="hero-sub" id="week-sub">Participating workshops, cultural exhibitions and general city gatherings over the next two weeks.</p>',
        f'<p class="hero-sub" id="week-sub">{meta["sub"]}</p>',
    )

    # Restore "All matching events" on non-community lane subpages (/theater/, /music/, /tours/).
    if 'id="selection"' not in html:
        html = html.replace(
            '<a href="#affordable">Paid &amp; check site</a>',
            '<a href="#selection">All matching events</a>\n      <a href="#affordable">Paid &amp; check site</a>',
            1,
        )
        html = html.replace(
            '  <section id="affordable"',
            LANE_SELECTION_SECTION + '\n\n  <section id="affordable"',
            1,
        )

    # Clear active state from Community and place it on this lane's nav link.
    html = html.replace('<a href="./" aria-current="page">Community</a>',
                        '<a href="../community/">Community</a>')
    html = html.replace('<a class="site-brand" href="./">',
                        '<a class="site-brand" href="../community/">')
    html = html.replace('<a href="./">Community</a>',
                        '<a href="../community/">Community</a>')
    html = html.replace(f'<a href="../{slug}/">',
                        f'<a href="../{slug}/" aria-current="page">', 1)

    if not nested:
        html = html.replace('href="assets/community.css"', 'href="../community/assets/community.css"')
        html = html.replace('src="assets/community.js"', 'src="../community/assets/community.js"')
        html = html.replace('href="archive/"', 'href="../community/archive/"')
        html = html.replace('href="latest.json"', 'href="../community/latest.json"')
    else:
        html = html.replace('data-scored-url="../events_scored.json"',
                            'data-scored-url="../../events_scored.json"')
        html = html.replace('href="assets/community.css"', 'href="../assets/community.css"')
        html = html.replace('src="assets/community.js"', 'src="../assets/community.js"')
        html = html.replace('href="../community/"', 'href="../"')
        for lane in LANE_PAGES:
            html = html.replace(f'href="../{lane}/"', f'href="../../{lane}/"')
        html = html.replace('href="../" class="nav-table"', 'href="../../" class="nav-table"')
        html = html.replace('href="../">See the full event table</a>',
                            'href="../../">See the full event table</a>')
        html = html.replace('href="../">Full Berlin event table</a>',
                            'href="../../">Full Berlin event table</a>')
        html = html.replace('href="../">Open the full event table</a>',
                            'href="../../">Open the full event table</a>')
        html = html.replace('href="archive/"', 'href="../archive/"')
        html = html.replace('href="latest.json"', 'href="../latest.json"')
    return html


def build_site(
    repo_root: Path,
    site_dir: Path,
    scored_json: Optional[Path] = None,
    web_index: Optional[Path] = None,
    community_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Assemble the artifact and return a report describing what it contains."""
    notes: List[str] = []
    repo_root = Path(repo_root)
    site_dir = Path(site_dir)
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.mkdir(parents=True, exist_ok=True)

    # --- the existing product, unchanged -----------------------------------
    copy_file(web_index or (repo_root / "web" / "index.html"), site_dir / "index.html")
    if scored_json is not None:
        copy_file(Path(scored_json), site_dir / "events_scored.json")
    # Without .nojekyll, Pages runs Jekyll and drops paths beginning with an
    # underscore or a hash, which is how a built artifact silently loses files.
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")

    # --- the community product & category subpages -------------------------
    community = Path(community_root or (repo_root / "community"))
    community_out = site_dir / "community"
    community_out.mkdir(parents=True, exist_ok=True)

    copy_file(community / "index.html", community_out / "index.html")
    copy_file(community / "README.md", community_out / "README.md", required=False, notes=notes)
    copy_tree(community / "assets", community_out / "assets", notes=notes)

    template = (community / "index.html").read_text(encoding="utf-8")
    for slug in LANE_PAGES:
        lane_root = site_dir / slug / "index.html"
        lane_root.parent.mkdir(parents=True, exist_ok=True)
        lane_root.write_text(render_lane_page(template, slug, nested=False), encoding="utf-8")

        lane_nested = community_out / slug / "index.html"
        lane_nested.parent.mkdir(parents=True, exist_ok=True)
        lane_nested.write_text(render_lane_page(template, slug, nested=True), encoding="utf-8")

    # latest.json is preserved for editorial issues and backwards compatibility.
    latest_source = community / "latest.json"
    if latest_source.is_file():
        copy_file(latest_source, community_out / "latest.json")
    else:
        (community_out / "latest.json").write_text(
            json.dumps(empty_latest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        notes.append("latest.json was absent; published an empty issue")

    archive_source = community / "archive" / "index.json"
    if archive_source.is_file():
        copy_file(archive_source, community_out / "archive" / "index.json")
    else:
        (community_out / "archive").mkdir(parents=True, exist_ok=True)
        (community_out / "archive" / "index.json").write_text(
            json.dumps({"schema_version": "1.0", "issues": [], "count": 0,
                        "updated_at": None}, indent=2) + "\n",
            encoding="utf-8",
        )

    # The archive page enumerates the published issues the index points at.
    copy_file(community / "archive" / "index.html",
              community_out / "archive" / "index.html", required=False, notes=notes)

    # Per-week published issues, so archive links resolve. Only the approved
    # directory is ever walked.
    approved_dir = community / "approved"
    approved_copied = 0
    if approved_dir.is_dir():
        for path in sorted(approved_dir.glob("*.json")):
            copy_file(path, community_out / "archive" / path.name, required=False, notes=notes)
            approved_copied += 1
    notes.append(f"approved issues published to archive/: {approved_copied}")

    # The schema is public documentation of the contract and safe to serve.
    schema_copied = copy_tree(community / "schema", community_out / "schema", notes=notes)
    if schema_copied:
        notes.append(f"schemas published: {schema_copied}")

    report = {
        "site_dir": str(site_dir),
        "root_index": (site_dir / "index.html").is_file(),
        "root_scored_json": (site_dir / "events_scored.json").is_file(),
        "community_index": (site_dir / "community" / "index.html").is_file(),
        "theater_index": (site_dir / "theater" / "index.html").is_file(),
        "music_index": (site_dir / "music" / "index.html").is_file(),
        "tours_index": (site_dir / "tours" / "index.html").is_file(),
        "community_latest": (site_dir / "community" / "latest.json").is_file(),
        "community_css": (site_dir / "community" / "assets" / "community.css").is_file(),
        "community_js": (site_dir / "community" / "assets" / "community.js").is_file(),
        "community_archive_index": (site_dir / "community" / "archive" / "index.json").is_file(),
        "community_archive_page": (site_dir / "community" / "archive" / "index.html").is_file(),
        "approved_issues": approved_copied,
        "notes": notes,
    }
    report["ok"] = all([
        report["root_index"],
        report["community_index"],
        report["theater_index"],
        report["music_index"],
        report["tours_index"],
        report["community_latest"],
        report["community_css"],
        report["community_js"],
        report["community_archive_index"],
        report["community_archive_page"],
    ])
    return report


# Files that must never appear in a published artifact. Checked as a report
# rather than assumed, because a new staging directory is exactly the kind of
# thing a future change adds without noticing this module.
FORBIDDEN_SUFFIXES = ("/candidates/", "/reviewed/")
FORBIDDEN_EXACT = ("community/latest.json.bak",)


def find_leaks(site_dir: Path) -> List[str]:
    """Paths inside the artifact that should never be public."""
    leaks: List[str] = []
    site_dir = Path(site_dir)
    if not site_dir.is_dir():
        return leaks
    for path in site_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(site_dir).as_posix()
        probe = "/" + relative
        if any(fragment in probe for fragment in FORBIDDEN_SUFFIXES):
            leaks.append(relative)
        elif relative in FORBIDDEN_EXACT:
            leaks.append(relative)
    return leaks


def main() -> int:
    parser = argparse.ArgumentParser(description="Assemble the GitHub Pages artifact")
    parser.add_argument("--site-dir", default="_site")
    parser.add_argument("--scored-json", default=None,
                        help="Scored events JSON to publish at the site root")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--community-root", default=None)
    parser.add_argument("--report", default=None, help="Write the report JSON here")
    parser.add_argument("--check-only", action="store_true",
                        help="Fail if a forbidden file would be published")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    report = build_site(
        repo_root,
        Path(args.site_dir),
        scored_json=Path(args.scored_json) if args.scored_json else None,
        community_root=Path(args.community_root) if args.community_root else None,
    )
    leaks = find_leaks(Path(args.site_dir))
    report["forbidden_paths"] = leaks
    report["ok"] = report["ok"] and not leaks

    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for note in report["notes"]:
        print(f"  {note}")
    print(
        "Artifact: root index.html={root_index}, events_scored.json={root_scored_json}, "
        "community/index.html={community_index}, latest.json={community_latest}".format(**report)
    )
    if leaks:
        print("::error::forbidden paths in artifact: " + ", ".join(leaks))
        return 1
    if not report["ok"]:
        print("::error::artifact is incomplete")
        return 1
    if args.check_only:
        print("Artifact is complete and contains no candidate or reviewed files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
