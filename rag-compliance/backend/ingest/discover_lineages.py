"""
ingest/discover_lineages.py — Crawl RBI & SEBI Master Circular / Master Direction index pages
to discover real multi-year circular URLs for 12+ regulatory lineages, update manifests,
and download unique PDFs cleanly via fetch_docs.py.

Usage:
    python -m ingest.discover_lineages --download
    python -m ingest.discover_lineages --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from ingest.fetch_docs import HEADERS, fetch_from_manifest, print_manual_download_guide

_PKG_ROOT = Path(__file__).resolve().parent.parent
_DATA_RAW = (
    _PKG_ROOT / "data" / "raw"
    if (_PKG_ROOT / "data" / "raw").exists()
    else _PKG_ROOT.parent / "data" / "raw"
)

_SEBI_MASTER_INDEX_URLS = [
    f"https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=1&ssid=6&smid=0&page={p}"
    for p in range(1, 13)
]

_RBI_MASTER_INDEX_URLS = [
    "https://www.rbi.org.in/Scripts/BS_ViewMasterCirculars.aspx",
    "https://www.rbi.org.in/Scripts/BS_ViewMasDirections.aspx",
]

# Lineage keyword rules used to automatically group discovered circulars by topic
LINEAGE_RULES: list[tuple[str, str, list[str]]] = [
    ("RBI", "RBI-KYC", ["know your customer", "kyc"]),
    ("RBI", "RBI-PSL", ["priority sector lending"]),
    ("RBI", "RBI-IRAC", ["income recognition, asset classification", "asset classification, provisioning"]),
    ("RBI", "RBI-BASEL", ["basel iii capital", "minimum capital requirements"]),
    ("RBI", "RBI-WILFUL", ["wilful defaulters"]),
    ("RBI", "RBI-NBFC", ["scale based regulation", "non-banking financial compan"]),
    ("RBI", "RBI-GOLD", ["gold", "gold jewellery", "gold and silver collateral"]),
    ("RBI", "RBI-LEF", ["large exposures framework"]),
    ("SEBI", "SEBI-MF", ["master circular for mutual funds"]),
    ("SEBI", "SEBI-LODR", ["listing obligations and disclosure requirements"]),
    ("SEBI", "SEBI-IA", ["master circular for investment advisers"]),
    ("SEBI", "SEBI-AIF", ["master circular for alternative investment funds"]),
    ("SEBI", "SEBI-RA", ["master circular for research analysts"]),
    ("SEBI", "SEBI-PMS", ["master circular for portfolio managers"]),
    ("SEBI", "SEBI-ICDR", ["issue of capital and disclosure requirements"]),
    ("SEBI", "SEBI-DT", ["master circular for debenture trustees"]),
    ("SEBI", "SEBI-SB", ["master circular for stock brokers"]),
    ("SEBI", "SEBI-CRA", ["master circular for credit rating agencies"]),
]


def match_lineage(regulator: str, title: str) -> str | None:
    t = title.lower()
    for reg, lid, keywords in LINEAGE_RULES:
        if reg == regulator and any(kw in t for kw in keywords):
            return lid
    return None


def _is_generic_url(url: str | None) -> bool:
    if not url:
        return True
    return (
        "doListing=yes" in url
        or url.rstrip("/").endswith("BS_ViewMasDirections.aspx")
        or url.rstrip("/").endswith("BS_ViewMasterCirculars.aspx")
        or url.rstrip("/").endswith("BS_ViewMasCirculardetails.aspx")
        or url.rstrip("/").endswith("NotificationUser.aspx")
    )


def _extract_year_from_hit(title: str, href: str) -> str:
    # SEBI URLs have /jun-2024/ or /mar-2026/
    m_url = re.search(r"/(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)-(20\d{2})/", href, re.I)
    if m_url:
        return m_url.group(1)
    m_title = re.search(r"(201\d|202\d)", title)
    if m_title:
        return m_title.group(1)
    return "unknown"


def _scrape_index_links(
    client: httpx.Client,
    index_url: str,
    base_url: str,
    regulator: str,
) -> list[dict]:
    found = []
    try:
        r = client.get(index_url, timeout=30)
        r.raise_for_status()
    except Exception as exc:
        logger.warning(f"Failed fetching index {index_url}: {exc}")
        return found

    soup = BeautifulSoup(r.text, "lxml")
    for a in soup.find_all("a", href=True):
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        href = a["href"]
        if len(title) < 15:
            continue

        if regulator == "SEBI":
            if "/legal/master-circulars/" not in href:
                continue
            full_url = href if href.startswith("http") else urljoin(base_url, href)
        else:
            # Must be a specific RBI item page with id= or Id=
            if not re.search(r"ViewMas(?:Directions|Circulars|Circulardetails)\.aspx\?id=\d+", href, re.I):
                continue
            clean_href = href.lstrip("/")
            if not clean_href.lower().startswith("scripts/") and not clean_href.lower().startswith("http"):
                full_url = urljoin("https://www.rbi.org.in/Scripts/", clean_href)
            else:
                full_url = href if href.startswith("http") else urljoin("https://www.rbi.org.in/", clean_href)

        lid = match_lineage(regulator, title)
        if not lid:
            continue

        yr = _extract_year_from_hit(title, full_url)
        found.append(
            {
                "lineage_id": lid,
                "regulator": regulator,
                "title": title[:200],
                "url_page": full_url,
                "year": yr,
            }
        )
    return found


def enrich_manifests_from_portals(dry_run: bool = False) -> None:
    """
    Query RBI and SEBI Master Circular/Direction index pages and fill/update
    specific url_page links in rbi_manifest.json and sebi_manifest.json.
    """
    rbi_manifest_path = _DATA_RAW / "rbi_manifest.json"
    sebi_manifest_path = _DATA_RAW / "sebi_manifest.json"

    with httpx.Client(headers=HEADERS, follow_redirects=True, verify=False) as client:
        sebi_hits = []
        for u in _SEBI_MASTER_INDEX_URLS:
            sebi_hits.extend(_scrape_index_links(client, u, "https://www.sebi.gov.in", "SEBI"))

        rbi_hits = []
        for u in _RBI_MASTER_INDEX_URLS:
            rbi_hits.extend(_scrape_index_links(client, u, "https://www.rbi.org.in", "RBI"))

    logger.info(f"Discovered specific portal links: RBI={len(rbi_hits)}, SEBI={len(sebi_hits)}")

    for manifest_path, hits in ((rbi_manifest_path, rbi_hits), (sebi_manifest_path, sebi_hits)):
        if not manifest_path.exists():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        updated = 0
        used_urls = {e.get("url_page") for e in manifest if not _is_generic_url(e.get("url_page"))}

        for entry in manifest:
            lid = entry.get("lineage_id")
            issue_year = (entry.get("issue_date") or "")[:4]
            if not lid:
                continue

            # Only replace generic index URLs or empty ones
            if not _is_generic_url(entry.get("url_page")):
                continue

            # Clear generic placeholder so fetch_docs won't scrape an index page
            entry["url_page"] = ""

            # Find exact year match first, then any unused match for this lineage
            match = next(
                (h for h in hits if h["lineage_id"] == lid and h["year"] == issue_year and h["url_page"] not in used_urls),
                None,
            )
            if not match:
                match = next(
                    (h for h in hits if h["lineage_id"] == lid and h["url_page"] not in used_urls),
                    None,
                )
            if match:
                entry["url_page"] = match["url_page"]
                used_urls.add(match["url_page"])
                updated += 1

        if not dry_run:
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            logger.success(f"Updated {updated} specific portal links in {manifest_path.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Discover & fetch 12+ RBI/SEBI supersession lineages")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--download", action="store_true", help="Also download missing PDFs via fetch_docs")
    args = parser.parse_args()

    enrich_manifests_from_portals(dry_run=args.dry_run)

    if args.download and not args.dry_run:
        for reg, fname in (("RBI", "rbi_manifest.json"), ("SEBI", "sebi_manifest.json")):
            mpath = _DATA_RAW / fname
            out_dir = _DATA_RAW / reg.lower()
            fetch_from_manifest(mpath, out_dir, reg)
            print_manual_download_guide(mpath, out_dir)


if __name__ == "__main__":
    main()
