"""Recover source context when Sciverse's paged renderer changes coordinates."""

import hashlib
import json
from pathlib import Path

from vestigare.requests.storage import write_json
from vestigare.providers.sciverse import call_with_retry


# Recovery may fetch a full article, not an unbounded book/response into memory.
_FULL_RESPONSE_MAX_BYTES = 8 * 1024 * 1024


async def recover_source_context(client, doc_id, passage, limit, directory, cache, timeout):
    """Locate an unambiguous passage in retained, complete provider-rendered text.

    Provider search offsets are not reused as offsets into the rendered text.
    Only a unique exact passage prefix locates the reading; repeated/missing
    anchors remain unresolved. Every recovered quote indexes the retained file.
    """
    if doc_id not in cache:
        async def fetch():
            # SDK 0.14.3 always sends offset=0; reuse its authenticated transport
            # to exercise the documented full-text mode (offset omitted).
            async with client._client.stream("GET", "/content", params={"doc_id": doc_id}) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _FULL_RESPONSE_MAX_BYTES:
                        raise ValueError("Full-source recovery response exceeds the bounded reading size")
                    body.extend(chunk)
            return json.loads(body)

        full = await call_with_retry(fetch, timeout=timeout)
        text = full.get("text") if isinstance(full, dict) else None
        if not isinstance(text, str) or not text.strip() or full.get("more") is not False:
            raise ValueError("Full-source recovery did not return a complete document")
        count = full.get("bytes_returned")
        expected = len(text.encode("utf-8"))
        if count is None:
            count, expected = full.get("chars_returned"), len(text)
        if type(count) is not int or count != expected:
            raise ValueError("Full-source recovery returned an inconsistent text count")
        if type(full.get("next_offset")) is not int or full["next_offset"] != len(text):
            raise ValueError("Full-source recovery returned an inconsistent final cursor")
        if "text_length" in full and (type(full["text_length"]) is not int or full["text_length"] != len(text)):
            raise ValueError("Full-source recovery returned an inconsistent document length")
        relative = Path("sources") / (hashlib.sha256(doc_id.encode("utf-8")).hexdigest() + ".json")
        write_json(Path(directory) / relative, {"doc_id": doc_id, "response": full})
        (Path(directory) / relative.with_suffix(".txt")).write_bytes(text.encode("utf-8"))
        cache[doc_id] = (text, relative.as_posix())

    text, path = cache[doc_id]
    anchor = passage
    start = text.find(anchor)
    if start < 0:
        # Paged rendering may rewrite a trailing/cut image link; retain an
        # exact text prefix as the locator, not a fuzzy/nearest-offset match.
        anchor = passage[:min(256, len(passage))]
        start = text.find(anchor)
    # A missing/repeated prefix does not locate the hit; never guess by distance
    # from the incompatible provider offset.
    if not anchor.strip() or start < 0 or text.find(anchor, start + 1) >= 0:
        raise ValueError("Cannot locate one unambiguous source passage in the complete text")
    quote = text[start:start + limit]
    end = start + len(quote)
    return {
        "context": quote,
        "source_document": {
            "path": path, "text_path": str(Path(path).with_suffix(".txt")),
            "coordinate_system": "retained-full-text-unicode-codepoints",
            "offset": start, "next_offset": end, "more": end < len(text),
        },
    }
