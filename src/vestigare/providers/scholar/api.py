import logging
import random
from typing import List
from vestigare.providers.browser import _new_context, browser_session
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get
from vestigare.providers.headers import get_default_headers
from vestigare.providers.base import BaseSource, DownloadResult

from vestigare.providers.scholar.models import _similarity, ScholarArticle
from vestigare.providers.scholar.contracts import SIMILARITY_THRESHOLD, MAX_CLUSTER_LINKS, SEARCH_RESULTS_PER_PAGE, DEFAULT_SEARCH_LIMIT

from vestigare.providers.scholar.parsing import ScholarParsing
from vestigare.providers.scholar.browser import ScholarBrowser
from vestigare.providers.scholar.landing import ScholarLanding

logger = logging.getLogger(__name__)

class GoogleScholarSource(ScholarParsing, ScholarBrowser, ScholarLanding, BaseSource):
    name = "google_scholar"
    priority = 3

    def __init__(self, proxy: str = None):
        self.proxy = proxy


    def search(self, query: str, limit: int = DEFAULT_SEARCH_LIMIT,
               year_from: int = None, year_to: int = None) -> List[ScholarArticle]:
        """Search Google Scholar like a search engine.

        Returns a ranked list of matching articles with rich metadata
        (title, authors, year, venue, snippet, citation count, cluster
        URL, direct PDF link when available). Does NOT download PDFs.
        """
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ImportError as exc:
            # A missing browser cannot mean "no matching papers"; fail visibly.
            raise RuntimeError(
                "Google Scholar search requires Playwright; install playwright "
                "and run playwright install chromium"
            ) from exc

        try:
            return self._run_search(query, limit, year_from, year_to)
        except Exception as exc:  # noqa: BLE001 - the optional browser driver raises its own error types; a blocked or broken search must not read as zero results
            logger.warning("Google Scholar search failed: %s: %s", type(exc).__name__, exc)
            raise RuntimeError(
                f"Google Scholar search failed: {type(exc).__name__}: {exc}"
            ) from exc


    def _run_search(self, query, limit,
                    year_from, year_to) -> List[ScholarArticle]:
        # Imported here so installing playwright is not required to import vestigare.
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        collected: List[ScholarArticle] = []
        seen_ids = set()
        start = 0
        abort_reason = None

        with browser_session(proxy=self.proxy) as browser:
            context = _new_context(browser)
            page = context.new_page()

            pages_needed = max(1, (limit + SEARCH_RESULTS_PER_PAGE - 1)
                               // SEARCH_RESULTS_PER_PAGE)
            for _ in range(pages_needed):
                if len(collected) >= limit:
                    break

                search_url = self._build_search_url(
                    query, start=start,
                    year_from=year_from, year_to=year_to,
                )
                page.wait_for_timeout(random.randint(1000, 3000))

                try:
                    page.goto(search_url, wait_until="domcontentloaded",
                              timeout=30000)
                except PlaywrightTimeoutError as e:
                    # A page that never loads cannot yield more results; the
                    # caller raises on an empty collection.
                    logger.warning(
                        "Google Scholar search navigation timed out at offset %d: %s",
                        start, e,
                    )
                    abort_reason = "navigation timed out"
                    break

                if not self._handle_captcha(page):
                    logger.warning("Search aborted due to CAPTCHA at start=%d", start)
                    abort_reason = "CAPTCHA challenge did not clear"
                    break

                try:
                    page.wait_for_load_state("networkidle", timeout=5000)
                except PlaywrightTimeoutError:
                    # Results are readable without the idle event; other failures surface.
                    pass

                self._human_scroll(page)
                page.wait_for_timeout(random.randint(500, 1500))

                page_results = self._parse_results(page)
                if not page_results:
                    break

                added_this_page = 0
                for art, _block in page_results:
                    if start == 0 and not collected and not art.url:
                        continue
                    key = art.scholar_id or art.url or art.title
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                    collected.append(art)
                    added_this_page += 1
                    if len(collected) >= limit:
                        break

                if added_this_page == 0:
                    break

                start += SEARCH_RESULTS_PER_PAGE

            if abort_reason and not collected:
                # A blocked or unreachable first page is not an empty result set.
                raise RuntimeError(f"Google Scholar search aborted: {abort_reason}")
            return collected


    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ImportError:
            return DownloadResult(
                success=False, source=self.name,
                error="Playwright not installed. Run: pip install playwright && playwright install chromium",
            )

        title = kwargs.get("title") or self._get_title(doi)

        try:
            return self._run_pipeline(doi, title)
        except Exception as e:  # noqa: BLE001 - the optional browser driver raises its own error types; the failure is recorded with its message
            logger.debug("Google Scholar pipeline error: %s: %s", type(e).__name__, e)
            return DownloadResult(
                success=False, source=self.name,
                error=f"Google Scholar failed: {type(e).__name__}: {e}",
            )


    def _run_pipeline(self, doi, title):
        with browser_session(proxy=self.proxy) as browser:
            context = _new_context(browser)
            page = context.new_page()

            result = self._search_and_extract(page, doi, title, browser)
            if result and result.success:
                return result

            return DownloadResult(
                success=False, source=self.name,
                error="Google Scholar: no valid PDF found",
            )


    def _search_and_extract(self, page, doi, title, browser):
        query = doi
        for attempt, query in enumerate([doi] + (
            [f'intitle:"{title}"'] if title else []
        )):
            if attempt > 0:
                logger.info("Google Scholar: falling back to title search")
            results = self._search_scholar(page, query)
            if not results:
                continue

            for result in results:
                cluster_url = self._find_all_versions_link(page, result)
                if not cluster_url:
                    direct_pdf = self._direct_pdf_from_result(result)
                    if direct_pdf:
                        dl = self._try_download_url(direct_pdf, browser)
                        if dl and dl.success:
                            return dl
                    continue

                pdf_links = self._scrape_cluster_page(page, cluster_url)
                for url in pdf_links[:MAX_CLUSTER_LINKS]:
                    resolved = self._resolve_landing_page(url)
                    if not resolved:
                        continue
                    dl = self._try_download_url(resolved, browser)
                    if dl and dl.success:
                        return dl

        return None


    def _search_scholar(self, page, query: str):
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        search_url = self._build_search_url(query)
        page.wait_for_timeout(random.randint(1000, 3000))

        # A navigation failure propagates to the pipeline handler, which records
        # it as a failed download rather than an empty result page.
        page.goto(search_url, wait_until="domcontentloaded", timeout=30000)

        if not self._handle_captcha(page):
            return []

        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PlaywrightTimeoutError:
            # A page that never goes idle still has parseable results; any other
            # browser failure surfaces to the caller's own handler.
            pass

        self._human_scroll(page)
        page.wait_for_timeout(random.randint(500, 1500))

        articles = self._parse_results(page)
        results = []
        for art, block in articles:
            results.append({
                "title": art.title,
                "href": art.url,
                "pdf_href": art.pdf_url,
                "snippet": art.snippet,
                "cluster_url": art.cluster_url,
                "element": block,
            })
        return results


    def _scrape_cluster_page(self, page, cluster_url: str):
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        page.wait_for_timeout(random.randint(1000, 2500))
        try:
            page.goto(cluster_url, wait_until="domcontentloaded", timeout=30000)
        except PlaywrightTimeoutError as e:
            # An unreachable cluster page contributes no links; its reason is logged.
            logger.debug("Google Scholar cluster navigation timed out: %s", e)
            return []

        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PlaywrightTimeoutError:
            # A page that never goes idle still has parseable results; any other
            # browser failure surfaces to the caller's own handler.
            pass

        self._human_scroll(page)

        links = set()

        for el in page.query_selector_all('a[href$=".pdf"]'):
            href = el.get_attribute("href") or ""
            if href:
                links.add(self._absolutize(href))

        for el in page.query_selector_all(".gs_ggsd a, .gs_ggs a"):
            href = el.get_attribute("href") or ""
            if href:
                links.add(self._absolutize(href))

        for el in page.query_selector_all(".gs_ri h3.gs_rt a"):
            href = el.get_attribute("href") or ""
            if href:
                links.add(self._absolutize(href))

        sorted_links = sorted(links, key=self._link_priority, reverse=True)
        return sorted_links


    def _get_title(self, doi: str) -> str:
        try:
            url = f"https://api.crossref.org/works/{doi}"
            r = http_get(url, headers={**get_default_headers(), "Accept": "application/json"},
                         timeout=15)
            if r.status_code != 200:
                return ""
            data = r.json().get("message", {})
            title_list = data.get("title", [])
            return "\n".join(title_list) if title_list else ""
        except PROVIDER_REQUEST_ERRORS as e:
            # The title only improves the Scholar query; searching the DOI still runs.
            logger.warning("Crossref title lookup failed for %s: %s: %s", doi, type(e).__name__, e)
            return ""


    def _verify_title(self, candidate: str, target: str) -> bool:
        if not target:
            return True
        sim = _similarity(candidate, target)
        return sim >= SIMILARITY_THRESHOLD
