import logging
from urllib.parse import urljoin

logger = logging.getLogger(__name__)


def _abs(href: str, base: str = None) -> str:
    if not href:
        return ""
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("//"):
        return "https:" + href
    if base:
        return urljoin(base, href)
    return href


def find_pdf_meta_url(soup, base_url: str = None) -> str:
    """Find PDF URL from HTML <meta name='citation_pdf_url'> or similar meta tags."""
    if not soup:
        return ""
    meta_names = [
        "citation_pdf_url",
        "eprints.document_url",
        "bepress_citation_pdf_url",
        "wkhealth_pdf_url",
    ]
    for meta_name in meta_names:
        tag = soup.find("meta", attrs={"name": meta_name})
        if tag and tag.get("content"):
            return _abs(tag["content"], base_url)
    return ""


def find_pdf_anchor(soup, base_url: str = None) -> str:
    """Find first PDF download anchor tag."""
    if not soup:
        return ""
    a = soup.select_one('a[href$=".pdf"]')
    if a and a.get("href"):
        return _abs(a["href"], base_url)

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        if "/pdf/" in href.lower() or "download=true" in href.lower():
            return _abs(href, base_url)
    return ""


def find_any_pdf_url(html: str, base_url: str = None) -> str:
    """Parse HTML and extract candidate PDF URL via meta tags or anchor elements."""
    if not html:
        return ""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return ""

    soup = BeautifulSoup(html, "html.parser")
    return find_pdf_meta_url(soup, base_url) or find_pdf_anchor(soup, base_url)
