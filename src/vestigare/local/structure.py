"""Exact Unicode source coordinates and paragraph/equation-aware reading units."""

import re

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_TEX_HEADING = re.compile(r"^\\(chapter|section|subsection|subsubsection)\*?\{([^}]+)\}")
_CAPTION = re.compile(r"^(?:Fig(?:ure)?\.?|Table)\s+\d", re.IGNORECASE)


def structure(text):
    """Return section and atomic-block maps without rewriting retained text."""
    sections, blocks = [], []
    offset = 0
    start = 0
    fence = None
    equation = False
    figure = False
    block_line = 1
    # File line locators count LF, not Unicode separators retained inside a paragraph.
    for line_number, match in enumerate(re.finditer(r"[^\n]*(?:\n|$)", text), 1):
        line = match[0]
        if not line:
            break
        clean = line.strip()
        heading = _HEADING.match(line) if not fence and not equation and not figure else None
        tex_heading = _TEX_HEADING.match(line) if not fence and not equation and not figure else None
        if heading or tex_heading:
            if offset > start:
                blocks.append({"offset": start, "end": offset, "line": block_line})
            start, block_line = offset, line_number
            level = len(heading[1]) if heading else ("chapter", "section", "subsection", "subsubsection").index(tex_heading[1]) + 1
            title = heading[2] if heading else tex_heading[2]
            sections.append({"section": len(sections), "title": title, "level": level,
                             "offset": offset, "line": line_number})
        if clean.startswith(("```", "~~~")) and not equation:
            marker = clean[:3]
            if fence is None:
                fence = marker
            elif clean.startswith(fence):
                fence = None
        tex_fence = re.match(r"\\begin\{(verbatim|Verbatim|Shaded|Highlighting|lstlisting)\}", clean)
        if tex_fence and not fence:
            fence = r"\end{" + tex_fence[1] + "}"
        elif fence and fence.startswith(r"\end{") and clean.startswith(fence):
            fence = None
        if clean.startswith((r"\begin{figure}", r"\begin{figure*}")) and not fence:
            figure = True
        elif clean.startswith((r"\end{figure}", r"\end{figure*}")):
            figure = False
        if not fence:
            if clean == "$$":
                equation = not equation
            elif clean.startswith((r"\[", r"\begin{equation", r"\begin{align")):
                equation = True
            if clean.endswith((r"\]", r"\end{equation}", r"\end{equation*}", r"\end{align}", r"\end{align*}")):
                equation = False
        offset += len(line)
        if not clean and not fence and not equation and not figure:
            blocks.append({"offset": start, "end": offset, "line": block_line})
            start, block_line = offset, line_number + 1
    if offset > start:
        blocks.append({"offset": start, "end": offset, "line": block_line})
    # Keep a displayed formula with its immediately following definitions.
    grouped = []
    index = 0
    while index < len(blocks):
        block = dict(blocks[index])
        fragment = text[block["offset"]:block["end"]]
        if "![" in fragment and index + 1 < len(blocks):
            following = blocks[index + 1]
            if _CAPTION.match(text[following["offset"]:following["end"]]):
                block["end"] = following["end"]
                index += 1
        if any(marker in fragment for marker in ("$$", r"\[", r"\begin{equation", r"\begin{align")) and index + 1 < len(blocks):
            following = blocks[index + 1]
            first_line = text[following["offset"]:following["end"]].splitlines()[0]
            if not (_HEADING.match(first_line) or _TEX_HEADING.match(first_line)):
                block["end"] = following["end"]
                index += 1
        grouped.append(block)
        index += 1
    for index, section in enumerate(sections):
        section["end"] = next((s["offset"] for s in sections[index + 1:] if s["level"] <= section["level"]), len(text))
    return sections, grouped
