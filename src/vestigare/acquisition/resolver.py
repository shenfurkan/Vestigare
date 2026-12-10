import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed

from vestigare.providers.base import DownloadResult
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS
from vestigare.providers.arxiv import ArxivSource
from vestigare.providers.biorxiv import BiorxivSource
from vestigare.providers.openaire import OpenAIRESource
from vestigare.providers.unpaywall import UnpaywallSource
from vestigare.providers.pmc import PmcS3Source
from vestigare.providers.ads_source import AdsSource
from vestigare.providers.openalex import OpenAlexSource
from vestigare.providers.oamg import OAMgSource
from vestigare.providers.semantic_scholar import SemanticScholarSource
from vestigare.providers.fatcat import FatcatSource
from vestigare.providers.europe_pmc import EuropePMCSource
from vestigare.providers.doaj import DOAJSource
from vestigare.providers.hal import HalSource
from vestigare.providers.zenodo import ZenodoSource
from vestigare.providers.core import CoreSource
from vestigare.providers.crossref import CrossrefSource
from vestigare.providers.wayback import WaybackMachineSource
from vestigare.providers.common_crawl import CommonCrawlSource
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.providers.publisher import PublisherScraperSource
from vestigare.providers.scihub import SciHubSource
from vestigare.providers.annas_archive import AnnasArchiveSource
from vestigare.providers.scholar.api import GoogleScholarSource
from vestigare.documents.metadata import extract_pdf_metadata
from vestigare.providers.crossref_metadata import get_crossref_metadata
from vestigare.acquisition.metadata import bind_doi, merge_metadata, save_metadata_json
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.documents.paths import sanitize_filename, ensure_unique, ensure_dir
import vestigare.providers.ads as ads

logger = logging.getLogger(__name__)


class PaperNotFoundError(Exception):
    pass


class PaperResolver:
    def __init__(self, config: dict = None):
        self.config = config or {}
        self.shadow_only = self.config.get("shadow_only", False)
        # Open-access sources are the default; a non-open source runs only when
        # the caller asks for it (``oa_only=False`` or ``shadow_only=True``).
        self.oa_only = self.config.get("oa_only", not self.shadow_only)
        self.email = self.config.get("email")
        self.use_doi_as_filename = self.config.get("use_doi_as_filename", False)
        self.no_metadata = self.config.get("no_metadata", False)

        self._sources = None

    def _init_sources(self, current_config: dict):
        sources = []

        if not current_config.get("shadow_only", False):
            sources.extend([
                ArxivSource(),
                BiorxivSource(),
                OpenAIRESource(proxy=current_config.get("proxy")),
                UnpaywallSource(email=current_config.get("email")),
                PmcS3Source(proxy=current_config.get("proxy")),
                AdsSource(
                    api_key=current_config.get("ads_key"),
                    prefer_refereed_pdf=current_config.get("prefer_refereed_pdf", False),
                ),
                OpenAlexSource(),
                OAMgSource(proxy=current_config.get("proxy")),
                SemanticScholarSource(
                    api_key=(
                        current_config.get("semantic_scholar_api_key")
                        or current_config.get("s2_api_key")
                    )
                ),
                FatcatSource(proxy=current_config.get("proxy")),
                EuropePMCSource(),
                DOAJSource(),
                HalSource(proxy=current_config.get("proxy")),
                ZenodoSource(proxy=current_config.get("proxy")),
                PublisherScraperSource(),
                CoreSource(proxy=current_config.get("proxy")),
                CrossrefSource(email=current_config.get("email")),
                WaybackMachineSource(),
                CommonCrawlSource(),
            ])

        if not current_config.get("oa_only", not current_config.get("shadow_only", False)):
            sources.append(GoogleScholarSource(
                proxy=current_config.get("proxy"),
            ))
            sources.append(SciHubSource(
                scihub_url=current_config.get("scihub_url"),
                proxy=current_config.get("proxy"),
                scihub_urls=current_config.get("scihub_urls", []),
                domain_db=current_config.get("domain_db"),
                timeout=current_config.get("timeout"),
            ))
            sources.append(AnnasArchiveSource(
                annas_url=current_config.get("annas_url"),
                annas_key=current_config.get("annas_key"),
                proxy=current_config.get("proxy"),
            ))

        ordered = sorted(sources, key=lambda s: s.priority)
        if current_config.get("prefer_refereed_pdf"):
            ads_source = next(
                (source for source in ordered if source.name == "nasa_ads"), None
            )
            if ads_source is not None:
                ordered.remove(ads_source)
                ordered.insert(0, ads_source)
        return ordered

    @property
    def _config(self):
        return {
            "oa_only": self.oa_only,
            "shadow_only": self.shadow_only,
            "email": self.email,
            "use_doi_as_filename": self.use_doi_as_filename,
            "no_metadata": self.no_metadata,
            **self.config
        }

    def resolve(self, doi: str, on_progress=None, **override_config) -> DownloadResult:
        doi = normalize_doi(doi)
        config = {**self._config, **override_config}
        if config.get("prefer_refereed_pdf") and not (
            DOI_PATTERN.fullmatch(doi)
            or ads.classify_ads_identifier(doi)
            or extract_arxiv_id(doi)
        ):
            raise ValueError(
                "Refereed-PDF preference requires an exact DOI, arXiv identifier, or NASA ADS bibcode"
            )
        parallel = config.get("parallel", False)

        from vestigare.providers.http import run_with_proxy, set_proxy
        set_proxy(config.get("proxy"))

        sources = self._init_sources(config)
        kwargs = {}
        ads_metadata = {}
        if config.get("email"):
            kwargs["email"] = config["email"]

        # Crossref accepts DOIs, not ADS bibcodes or arXiv URLs.
        if DOI_PATTERN.fullmatch(doi):
            try:
                prefetch_meta = get_crossref_metadata(doi, config.get("email"))
                if prefetch_meta.get("title"):
                    kwargs["title"] = prefetch_meta["title"]
            except PROVIDER_REQUEST_ERRORS:
                # The title only improves provider matching; the download chain
                # still runs and each source reports its own outcome.
                logger.warning("Crossref title prefetch failed for %s", doi)

        if config.get("prefer_refereed_pdf"):
            ads_source = next(
                (source for source in sources if source.name == "nasa_ads"), None
            )
            if ads_source is None:
                raise ValueError(
                    "--prefer-refereed-pdf cannot be combined with --shadow-only"
                )
            try:
                ads_result = ads_source.try_download(doi, **kwargs)
            except PROVIDER_REQUEST_ERRORS as exc:
                # The ADS preference cannot proceed without its lookup; keep the
                # failure on the result so the refusal below names the reason.
                ads_result = DownloadResult(
                    success=False,
                    source="nasa_ads",
                    error=f"{type(exc).__name__}: {exc}",
                )
            ads_metadata = ads_result.metadata or {}
            if "ads_record_found" not in ads_metadata:
                raise RuntimeError(
                    "NASA ADS lookup failed while --prefer-refereed-pdf was requested: "
                    f"{ads_result.error or 'no ADS metadata returned'}"
                )
            for key in ("doi", "arxiv_id", "bibcode"):
                if ads_metadata.get(key):
                    kwargs[f"ads_{key}"] = ads_metadata[key]
            if ads_result.success:
                return ads_result
            sources.remove(ads_source)

        def preserve_ads_metadata(result):
            if ads_metadata:
                result.metadata = {**ads_metadata, **(result.metadata or {})}
            return result

        failures = []

        if parallel:
            oa_sources = [s for s in sources if s.priority < 100]
            shadow_sources = [s for s in sources if s.priority >= 100]

            if oa_sources:
                # Not a ``with`` block: its exit would wait for every slower sibling
                # after the first success. Unstarted ones are cancelled instead.
                executor = ThreadPoolExecutor(max_workers=min(6, len(oa_sources)))
                try:
                    futures = {
                        executor.submit(run_with_proxy, config.get("proxy"), s.try_download, doi, **kwargs): s
                        for s in oa_sources
                    }
                    for future in as_completed(futures):
                        source = futures[future]
                        try:
                            result = future.result()
                            if result.success:
                                logger.info("Downloaded via %s", result.source)
                                return preserve_ads_metadata(result)
                            failures.append(f"{source.name}: {result.error}")
                        except PROVIDER_REQUEST_ERRORS as e:
                            # One source failing must not cancel its siblings;
                            # keep its reason for the exhausted result below.
                            failures.append(f"{source.name}: {type(e).__name__}: {e}")
                            logger.debug("OA source error: %s", e)
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)

            for source in shadow_sources:
                try:
                    result = source.try_download(doi, **kwargs)
                    if result.success:
                        logger.info("Downloaded via %s", result.source)
                        return preserve_ads_metadata(result)
                    failures.append(f"{source.name}: {result.error}")
                except PROVIDER_REQUEST_ERRORS as e:
                    failures.append(f"{source.name}: {type(e).__name__}: {e}")
                    logger.debug("Shadow source error: %s", e)

        else:
            # Sequential mode (default): try every method one by one in explicit priority order
            for i, source in enumerate(sources, 1):
                if on_progress:
                    on_progress(source.name, i, len(sources), "TRYING", "")

                try:
                    result = source.try_download(doi, **kwargs)
                    if result.success:
                        logger.info("Downloaded via %s", result.source)
                        if on_progress:
                            on_progress(source.name, i, len(sources), "SUCCESS", result.url or "")
                        return preserve_ads_metadata(result)
                    else:
                        if source.name == "nasa_ads":
                            ads_metadata = result.metadata or {}
                        if source.name == "nasa_ads":
                            ads_doi = result.metadata.get("doi")
                            if ads_doi:
                                kwargs["ads_doi"] = ads_doi
                            ads_arxiv_id = result.metadata.get("arxiv_id")
                            if ads_arxiv_id:
                                kwargs["ads_arxiv_id"] = ads_arxiv_id
                                # ADS resolved the DOI to an exact arXiv id after
                                # the arXiv source had already seen only the DOI.
                                arxiv_source = next(
                                    (item for item in sources if item.name == "arxiv"), None
                                )
                                if arxiv_source is not None:
                                    try:
                                        retry = arxiv_source.try_download(ads_arxiv_id)
                                    except PROVIDER_REQUEST_ERRORS as exc:
                                        failures.append(
                                            f"arxiv retry: {type(exc).__name__}: {exc}"
                                        )
                                        logger.debug("arXiv retry failed: %s", exc)
                                    else:
                                        if retry.success:
                                            logger.info("Downloaded via %s", retry.source)
                                            return preserve_ads_metadata(retry)
                            ads_bibcode = result.metadata.get("bibcode")
                            if ads_bibcode:
                                kwargs["ads_bibcode"] = ads_bibcode
                        failures.append(f"{source.name}: {result.error}")
                        logger.debug("Source %s failed for %s: %s", source.name, doi, result.error)
                        if on_progress:
                            on_progress(source.name, i, len(sources), "FAILED", result.error or "Failed")
                except PROVIDER_REQUEST_ERRORS as e:
                    # A source that raises instead of returning a result is still
                    # one failed attempt; the chain continues and the reason stays.
                    failures.append(f"{source.name}: {type(e).__name__}: {e}")
                    logger.debug("Source %s exception: %s", source.name, e)
                    if on_progress:
                        on_progress(source.name, i, len(sources), "ERROR", str(e))

        # The caller needs the attempt reasons, not only the exhausted verdict;
        # keep the first five bounded so the record stays readable.
        detail = "; ".join(reason[:160] for reason in failures[:5])
        if len(failures) > 5:
            detail += f"; (+{len(failures) - 5} more)"
        error = f"All sources exhausted: {detail}" if detail else "All sources exhausted"
        return DownloadResult(success=False, source="none", error=error)

    def resolve_and_save(self, doi: str, output_dir: str = ".", on_progress=None, **override_config) -> str:
        output_dir = ensure_dir(output_dir)

        logger.info("Resolving DOI: %s", doi)
        result = self.resolve(doi, on_progress=on_progress, **override_config)

        if not result.success:
            raise PaperNotFoundError(
                f"Could not download DOI {doi}: {result.error}"
            )

        return self.save_result(result, doi, output_dir)

    def save_result(self, result: DownloadResult, doi: str, output_dir: str = ".") -> str:
        """Persist a successful resolver result as PDF plus provenance sidecar."""
        output_dir = ensure_dir(output_dir)
        if not result.success:
            raise PaperNotFoundError(f"Could not download DOI {doi}: {result.error}")

        result_doi = result.metadata.get("doi") or doi
        crossref_meta = (
            get_crossref_metadata(result_doi, self.email)
            if isinstance(result_doi, str) and DOI_PATTERN.fullmatch(result_doi)
            else {}
        )
        pdf_meta = extract_pdf_metadata(result.content)

        metadata = merge_metadata(
            result.metadata or {},
            pdf_meta,
            crossref_meta
        )
        for key, value in (result.metadata or {}).items():
            if key not in metadata and value is not None:
                metadata[key] = value
        bind_doi(metadata, pdf_meta, doi)
        metadata["source"] = result.source
        metadata["download_url"] = result.url

        if self.use_doi_as_filename:
            filename = doi.replace("/", "_") + ".pdf"
        else:
            title = metadata.get("title", "unknown_paper")
            filename = sanitize_filename(title, doi) + ".pdf"

        output_dir = os.path.abspath(output_dir)
        os.makedirs(output_dir, exist_ok=True)
        filepath = ensure_unique(os.path.join(output_dir, filename))

        with open(filepath, "wb") as f:
            f.write(result.content)

        if not self.no_metadata:
            save_metadata_json(filepath, metadata)

        logger.info("Saved: %s", filepath)
        return filepath
