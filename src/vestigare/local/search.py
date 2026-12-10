"""Deterministic lexical search with explicit title/heading/text contributions."""

import unicodedata


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def search_catalog(catalog, query, *, limit=10):
    """Rank exact normalized terms, not scientific confidence or semantic answers."""
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise ValueError("Search query must contain 1–4096 characters")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Search limit must be 1–100 hits")
    catalog.assert_current()
    terms = list(dict.fromkeys(_normalized(query).split()))
    hits = []
    for document in catalog.documents:
        title = document["identity"].get("title") or document["observed_heading"] or ""
        title_text = _normalized(title)
        text = catalog.texts[document["document_id"]]
        sections = iter(document["sections"])
        upcoming = next(sections, None)
        section, heading = None, ""
        for block in document["blocks"]:
            fragment = text[block["offset"]:block["end"]]
            body = _normalized(fragment)
            # Source structure emits ordered offsets: visit and normalize each heading once.
            while upcoming is not None and upcoming["offset"] <= block["offset"]:
                section = upcoming
                heading = _normalized(section["title"])
                upcoming = next(sections, None)
            if not all(term in title_text or term in heading or term in body for term in terms):
                continue
            contribution = {"title": 5 * sum(term in title_text for term in terms),
                            "heading": 3 * sum(term in heading for term in terms),
                            "text": sum(term in body for term in terms)}
            hits.append({"document_id": document["document_id"], "title": title,
                         "section": section["section"] if section else None,
                         "heading": section["title"] if section else None,
                         "offset": block["offset"], "line": block["line"],
                         "rank_contributions": contribution, "rank_score": sum(contribution.values())})
    hits.sort(key=lambda hit: (-hit["rank_score"], hit["document_id"], hit["offset"]))
    catalog.assert_current()
    return {"query": query, "hits": hits[:limit], "total_hits": len(hits), "more": len(hits) > limit,
            "normalization": "NFKC + casefold for matching only; retained quotations unchanged",
            "ranking": "5 per title term + 3 per heading term + 1 per text term; not confidence"}
