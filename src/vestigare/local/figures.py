"""Source-local Markdown/TeX image links and captions, never image loading."""

from pathlib import Path
import re
from urllib.parse import unquote

from vestigare.local.assets import reference_asset

_IMAGE = re.compile(r"!\[([^\]]*)\]\((<[^>]+>|[^\s)]+)(?:\s+[^)]*)?\)")
_TEX_IMAGE = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}")


def _tex_caption(text):
    match = re.search(r"\\caption(?:\[[^\]]*\])?\{", text)
    if match is None:
        return ""
    depth = 1
    for index in range(match.end(), len(text)):
        if index and text[index - 1] == "\\":
            continue
        depth += (text[index] == "{") - (text[index] == "}")
        if not depth:
            return text[match.end():index]
    return ""


def figure_references(quote, start, source, roots):
    figures = []
    matches = [(match, "markdown") for match in _IMAGE.finditer(quote)]
    matches.extend((match, "tex") for match in _TEX_IMAGE.finditer(quote))
    for image, kind in sorted(matches, key=lambda item: item[0].start()):
        target = image[2].strip("<>") if kind == "markdown" else image[1]
        asset = {"path": target, "status": "external_not_loaded"} if ":" in target else reference_asset(
            roots, unquote(target), directory=Path(source).parent)
        following = quote[image.end():].lstrip("\r\n")
        if kind == "tex":
            caption = _tex_caption(following.split(r"\end{figure}", 1)[0])
            printed_caption = following.lstrip("}\\ \r\n")
            if not caption and re.match(r"(?:Fig(?:ure)?\.?|Table)\s+\d", printed_caption, re.IGNORECASE):
                caption = printed_caption.split("\n\n", 1)[0]
        else:
            caption = following.split("\n\n", 1)[0] if re.match(r"(?:Fig(?:ure)?\.?|Table)\s+\d", following, re.IGNORECASE) else image[1]
        figures.append({**asset, "caption": caption, "offset": start + image.start()})
    return figures
