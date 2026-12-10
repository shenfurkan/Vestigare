import logging
import os
import random
import sqlite3
import time
from pathlib import Path

import requests

from vestigare.providers.http import http_get, http_head

from vestigare.providers.headers import get_default_headers

logger = logging.getLogger(__name__)

env_db_path = os.environ.get("SCIPY_DB_PATH")
if env_db_path:
    DEFAULT_DB_PATH = Path(env_db_path)
elif Path("/data/domains").is_dir():
    DEFAULT_DB_PATH = Path("/data/domains") / "scihub_domains.db"
else:
    DEFAULT_DB_PATH = Path.home() / ".scipy" / "scihub_domains.db"

DOMAIN_SOURCES = [
    "http://tool.yovisun.com/scihub",
    "https://sci-hub.41610.org/",
]

TLD_LIST = [
    "se", "st", "ru", "do", "ee", "tw", "ren", "shop",
    "wf", "yt", "pm", "gd", "vg", "li", "mn",
]


class DomainManager:
    def __init__(self, db_path: str = None):
        self.db_path = db_path or str(DEFAULT_DB_PATH)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_conn(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS scihub_domains (
                    url TEXT PRIMARY KEY,
                    success_times INTEGER DEFAULT 0,
                    failed_times INTEGER DEFAULT 0,
                    last_used REAL DEFAULT 0,
                    last_checked REAL DEFAULT 0,
                    priority REAL DEFAULT 0.5
                )
            """)
            conn.commit()

    def get_best_domain(self) -> str:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT url, priority FROM scihub_domains ORDER BY priority DESC, last_used ASC"
            ).fetchall()

            if not rows:
                self.update_all()
                rows = conn.execute(
                    "SELECT url, priority FROM scihub_domains ORDER BY priority DESC, last_used ASC"
                ).fetchall()

            if not rows:
                raise RuntimeError("No SciHub domains available. Run --update-domains first.")

            urls, weights = zip(*[
                (r[0], max(0.01, float(r[1]))) for r in rows
            ])

            total = sum(weights)
            probs = [w / total for w in weights]
            chosen = random.choices(urls, weights=probs, k=1)[0]

            conn.execute(
                "UPDATE scihub_domains SET last_used = ? WHERE url = ?",
                (time.time(), chosen)
            )
            conn.commit()
            return chosen

    def get_next_domain(self, exclude: set = None) -> str:
        exclude = exclude or set()
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT url, priority FROM scihub_domains "
                "ORDER BY priority DESC, last_used ASC"
            ).fetchall()

            for url, _ in rows:
                if url not in exclude:
                    conn.execute(
                        "UPDATE scihub_domains SET last_used = ? WHERE url = ?",
                        (time.time(), url)
                    )
                    conn.commit()
                    return url

        raise RuntimeError("All SciHub domains exhausted")

    def mark_success(self, url: str):
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE scihub_domains SET success_times = success_times + 1, "
                "failed_times = MAX(0, failed_times - 1) WHERE url = ?",
                (url,)
            )
            conn.execute(
                "UPDATE scihub_domains SET priority = CAST(success_times AS REAL) / "
                "(success_times + failed_times + 1) WHERE url = ?",
                (url,)
            )
            conn.commit()

    def mark_failed(self, url: str):
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE scihub_domains SET failed_times = failed_times + 1 WHERE url = ?",
                (url,)
            )
            conn.execute(
                "UPDATE scihub_domains SET priority = CAST(success_times AS REAL) / "
                "(success_times + failed_times + 1) WHERE url = ?",
                (url,)
            )
            conn.commit()

    def update_all(self):
        urls = set()
        urls.update(self._crawl_sources())
        urls.update(self._search_tlds())
        self._validate_and_save(urls)

    def _crawl_sources(self) -> set:
        urls = set()
        headers = get_default_headers()

        try:
            from bs4 import BeautifulSoup
        except ImportError:
            # BeautifulSoup is optional; the TLD probes below still find mirrors.
            logger.info("bs4 not installed; skipping the HTML mirror listings")
            return urls

        for source in DOMAIN_SOURCES:
            try:
                r = http_get(source, headers=headers, timeout=15)
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for a in soup.find_all("a", href=True):
                        href = a["href"]
                        if "sci-hub." in href:
                            cleaned = self._clean_url(href)
                            if cleaned:
                                urls.add(cleaned)
                logger.info("Crawled %s: found %d domains", source, len(urls))
            except (requests.RequestException, ValueError, TypeError) as e:
                # One listing page failing must not abort the other discovery
                # routes; the probe logs which source and why it was skipped.
                logger.debug("Failed to crawl %s: %s: %s", source, type(e).__name__, e)

        return urls

    def _search_tlds(self) -> set:
        urls = set()
        for tld in TLD_LIST:
            url = f"https://sci-hub.{tld}"
            try:
                r = http_head(url, timeout=5, allow_redirects=True)
                if r.status_code < 500:
                    urls.add(url)
                    logger.debug("Found domain: %s", url)
            except requests.RequestException as exc:
                # A dead TLD is expected during discovery; keep probing the rest.
                logger.debug("TLD probe failed for %s: %s", url, type(exc).__name__)

        logger.info("TLD search: found %d domains", len(urls))
        return urls

    def _validate_and_save(self, urls: set):
        headers = get_default_headers()
        valid = set()

        for url in urls:
            try:
                r = http_head(url, headers=headers, timeout=8, allow_redirects=True)
                if r.status_code < 500:
                    valid.add(url)
            except requests.RequestException as exc:
                # An unreachable candidate is not saved; the remaining ones are.
                logger.debug("Domain validation failed for %s: %s", url, type(exc).__name__)

        logger.info("Validated %d/%d domains", len(valid), len(urls))

        with self._get_conn() as conn:
            for url in valid:
                conn.execute(
                    "INSERT OR IGNORE INTO scihub_domains (url, last_checked) VALUES (?, ?)",
                    (url, time.time())
                )
            conn.commit()

        logger.info("Saved %d SciHub domains to database", len(valid))

    def list_domains(self) -> list:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT url, success_times, failed_times, priority, last_used "
                "FROM scihub_domains ORDER BY priority DESC"
            ).fetchall()
            return [
                {
                    "url": r[0],
                    "successes": r[1],
                    "failures": r[2],
                    "priority": round(float(r[3]), 3),
                    "last_used": r[4],
                }
                for r in rows
            ]

    def count(self) -> int:
        with self._get_conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM scihub_domains").fetchone()[0]

    def _clean_url(self, url: str) -> str:
        url = url.strip().rstrip("/")
        if not url.startswith("http"):
            url = "https://" + url.lstrip("/")
        parsed = url.split("//")
        if len(parsed) > 1:
            url = parsed[0] + "//" + parsed[1].split("/")[0]
        return url
