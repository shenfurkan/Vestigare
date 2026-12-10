import logging
import re
import urllib.parse
from typing import Optional

from vestigare.providers.scholar.models import _strip_title_prefix, ScholarArticle, _parse_authors_line
from vestigare.providers.scholar.contracts import SCHOLAR_BASE, SEARCH_RESULTS_PER_PAGE, _CITED_BY_RE, _VERSIONS_RE

logger = logging.getLogger(__name__)

class ScholarParsing:
    def _build_search_url(self, query: str, start: int = 0,
                         num: int = SEARCH_RESULTS_PER_PAGE,
                         year_from: int = None, year_to: int = None) -> str:
        params = [("q", query)]
        if start:
            params.append(("start", str(start)))
        if num and num != SEARCH_RESULTS_PER_PAGE:
            params.append(("num", str(num)))
        if year_from:
            params.append(("as_ylo", str(year_from)))
        if year_to:
            params.append(("as_yhi", str(year_to)))
        return SCHOLAR_BASE + "?" + urllib.parse.urlencode(params)


    def _parse_results(self, page) -> list:
        results = []
        failures = 0
        blocks = page.query_selector_all("#gs_res_ccl_mid .gs_ri")
        if not blocks:
            blocks = page.query_selector_all(".gs_ri")
        for block in blocks:
            try:
                art = self._parse_article_block(block, page)
                if art:
                    results.append((art, block))
            except Exception:  # noqa: BLE001 - a malformed result block must not drop the rest of the page; the skipped count is reported and the block's failure type is not enumerable
                failures += 1
                continue
        if failures:
            # A malformed block silently drops a candidate from this search.
            logger.warning(
                "Google Scholar: skipped %d of %d result blocks that failed to parse",
                failures,
                len(blocks),
            )
        if blocks and failures == len(blocks):
            # A page whose every result failed to parse is a provider/markup
            # failure, not a search with no matches.
            raise RuntimeError(
                f"Google Scholar: all {len(blocks)} result blocks failed to parse"
            )
        return results


    def _parse_article_block(self, block, page) -> Optional[ScholarArticle]:
        title_el = block.query_selector("h3.gs_rt a")
        if not title_el:
            title_el = block.query_selector("h3.gs_rt")
            if not title_el:
                return None
        result_title = _strip_title_prefix(title_el.inner_text().strip())
        # A closed page raises here; the block-level handler reports the skip.
        href = title_el.get_attribute("href") or ""

        authors_line = ""
        authors_el = block.query_selector(".gs_a")
        if authors_el:
            authors_line = authors_el.inner_text().strip()
        authors, year, venue = _parse_authors_line(authors_line)

        snippet = ""
        snippet_el = block.query_selector(".gs_rs")
        if snippet_el:
            snippet = snippet_el.inner_text().strip()

        pdf_href = ""
        ggs = block.query_selector(".gs_ggsd a, .gs_ggs a")
        if ggs:
            pdf_href = ggs.get_attribute("href") or ""

        cluster_url = ""
        related_url = ""
        cited_by = 0
        num_versions = 0
        scholar_id = ""

        fl_links = block.query_selector_all(".gs_fl a, .gs_a a")
        for link in fl_links:
            text = (link.inner_text() or "").strip()
            lhref = link.get_attribute("href") or ""
            low = text.lower()
            m = _CITED_BY_RE.search(text)
            if m:
                cited_by = int(m.group(1))
                continue
            mv = _VERSIONS_RE.search(text)
            if mv or "version" in low:
                num_versions = int(mv.group(1)) if mv else 0
                if "cluster=" in lhref:
                    cluster_url = self._absolutize(lhref)
                continue
            if "related" in low and lhref:
                related_url = self._absolutize(lhref)
                continue

        if not cluster_url:
            for link in page.query_selector_all('a[href*="cluster="]'):
                lhref = link.get_attribute("href") or ""
                if "cluster=" in lhref and title_el and result_title in (link.inner_text() or ""):
                    cluster_url = self._absolutize(lhref)
                    break

        if cluster_url and not scholar_id:
            m_sid = re.search(r'cluster=([^&]+)', cluster_url)
            if m_sid:
                scholar_id = m_sid.group(1)

        doi = ""
        if href:
            for cand in (href, snippet):
                decoded_cand = urllib.parse.unquote(cand)
                m_doi = re.search(r'\b(10\.\d{4,}(?:\.\d+)*/(?:(?!["&\'<>])\S)+)\b', decoded_cand)
                if m_doi:
                    doi = m_doi.group(1).rstrip(".,;)]?!")
                    break

        return ScholarArticle(
            title=result_title,
            authors=authors,
            year=year,
            venue=venue,
            snippet=snippet,
            url=href,
            pdf_url=pdf_href,
            cluster_url=cluster_url,
            cited_by=cited_by,
            num_versions=num_versions,
            related_url=related_url,
            scholar_id=scholar_id,
            doi=doi,
        )


    def _absolutize(self, href: str, base: str = SCHOLAR_BASE) -> str:
        if href.startswith(("http://", "https://")):
            return href
        if href.startswith("//"):
            return "https:" + href
        if href.startswith("/"):
            parsed = urllib.parse.urlparse(base)
            return f"{parsed.scheme}://{parsed.netloc}{href}"
        return href
