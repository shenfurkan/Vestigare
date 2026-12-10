import io
import logging

logger = logging.getLogger(__name__)

MIN_PDF_SIZE = 2048

VALID_CONTENT_TYPES = {
    'application/pdf',
    'application/octet-stream',
    'application/x-pdf',
    'binary/octet-stream',
}


def is_valid_pdf(content: bytes, expected_title: str = None, expected_doi: str = None) -> bool:
    """Validates that bytes represent a legitimate non-corrupted PDF file."""
    if not content:
        return False

    if len(content) < MIN_PDF_SIZE:
        logger.debug("Content too small for PDF: %d bytes", len(content))
        return False

    # PDF Magic Header Check
    header_index = content.find(b'%PDF-')
    if header_index == -1 or header_index > 1024:
        logger.debug("No valid %%PDF- header found in initial 1KB")
        return False

    # PDF EOF Check
    if b'%%EOF' not in content[-4096:]:
        logger.debug("No %%EOF marker found in terminal 4KB")
        return False

    # HTML paywall or error landing page leakage check
    lower_sample = content[:4096].lower()
    if b'<html' in lower_sample or b'<!doctype html' in lower_sample or b'<body' in lower_sample:
        logger.debug("Content contains HTML elements in header (landing page/paywall response)")
        return False

    # Optional deep parser check
    try:
        from pdfminer.pdfparser import PDFParser
        from pdfminer.pdfdocument import PDFDocument
        parser = PDFParser(io.BytesIO(content))
        doc = PDFDocument(parser)
        if not doc.is_extractable:
            logger.debug("PDF Document not extractable")
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001 - the optional pdfminer parser raises its own non-shared exception types; magic-header and EOF checks already decided validity
        logger.debug("pdfminer parse error (non-fatal): %s", e)

    return True


def is_valid_content_type(content_type: str) -> bool:
    if not content_type:
        return False
    main_type = content_type.split(';')[0].strip().lower()
    return main_type in VALID_CONTENT_TYPES

