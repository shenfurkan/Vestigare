import io
import logging
import re

logger = logging.getLogger(__name__)
_DOI = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+")



def extract_pdf_metadata(content: bytes) -> dict:
    metadata = {
        'title': 'UNKNOWN_TITLE',
        'author': 'UNKNOWN_AUTHOR',
        'year': 'UNKNOWN_YEAR',
    }

    try:
        from pdfminer.pdfdocument import PDFDocument
        from pdfminer.pdfparser import PDFParser

        parser = PDFParser(io.BytesIO(content))
        doc = PDFDocument(parser)
        info = doc.info[0]

        author = _decode_metadata(info.get('Author', ''))
        if author:
            metadata['author'] = author

        title = _decode_metadata(info.get('Title', ''))
        if title:
            metadata['title'] = title

        # Publishers often stamp the article DOI into the Info dictionary; it is the
        # only bytes-side evidence of which article was actually fetched.
        for value in info.values():
            match = _DOI.search(_decode_metadata(value))
            if match:
                metadata['pdf_doi'] = match.group(0).rstrip('.,;)').lower()
                break

        moddate = _decode_metadata(info.get('ModDate', ''))
        if moddate.startswith('D:'):
            metadata['year'] = moddate[2:6]
        elif len(moddate) >= 4 and moddate[:4].isdigit():
            metadata['year'] = moddate[:4]

    except Exception as exc:  # noqa: BLE001 - the optional pdfminer parser raises its own non-shared exception types; metadata is optional and missing values stay explicit
        # Metadata is optional; missing values stay explicit. Log only the failure
        # kind, never parser output that could quote the document.
        logger.debug("PDF metadata unavailable: %s", type(exc).__name__)

    return metadata

def _decode_metadata(value) -> str:
    if value is None:
        return ''
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            # PDF metadata is commonly Latin-1 despite its advertised encoding.
            return value.decode('latin-1', errors='ignore')
    if isinstance(value, str):
        return value
    return str(value)
