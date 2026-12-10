from __future__ import annotations



def format_literature_result(result: dict) -> str:
    """Render a compact CLI projection; complete provider payloads stay on disk."""
    status = f"Status: {result['execution_status']} | Sort: {result.get('sort', 'relevance')} | Papers: {len(result['papers'])}"
    if result.get("profile", "general") != "general":
        status += f" | Profile: {result['profile']}"
    if result.get("kind") == "snowball":
        status += f" | Direction: {result['direction']} | Seed: {result['seed_bibcode']}"
    label = "Citation snowball" if result.get("kind") == "snowball" else "Literature search"
    lines = [f"{label}: {result['query']}", status]
    for name, outcome in result["providers"].items():
        error = outcome.get("error") or {}
        http_status = error.get("http_status")
        detail = outcome.get("reason") or (f"HTTP {http_status}" if http_status else error.get("code")) or ""
        cached = " (cached)" if outcome.get("cached") else ""
        lines.append(f"  {name}: {outcome['status']}{cached}" + (f" — {detail}" if detail else ""))
        if outcome.get("has_more"):
            lines.append("    More results exist beyond this request's limit.")
    if result.get("kind") != "snowball" and sum(
        outcome["status"] == "completed" for outcome in result["providers"].values()
    ) >= 2:
        leads = {}
        for number, paper in enumerate(result["papers"], 1):
            if len(paper["sources"]) != 1:
                continue
            source = paper["sources"][0]
            rank = min(record["provider_rank"] for record in paper["records"])
            if source not in leads or rank < leads[source][0]:
                leads[source] = (rank, number, paper["title"])
        if leads:
            lines.append("\nTop leads found by only one source in this window:")
            for source, (_, number, title) in leads.items():
                lines.append(f"   {source}: #{number} {title or '[title unavailable]'}")
    for number, paper in enumerate(result["papers"], 1):
        lines.append(f"\n{number}. {paper['title'] or '[title unavailable]'}")
        details = []
        if paper.get("year"):
            details.append(str(paper["year"]))
        venue = next((record["venue"] for record in paper["records"] if record.get("venue")), None)
        if venue:
            details.append(venue)
        if paper.get("citation_count") is not None:
            details.append(f"{paper['citation_count']} citations")
        if paper.get("is_refereed") is True:
            details.append("refereed")
        if paper.get("role_hint") and paper["role_hint"] != "unknown":
            details.append(f"{paper['role_hint']} (heuristic)")
        if paper.get("linked_by") == "arxiv_id":
            details.append("preprint/published linked by exact arXiv id")
        if details:
            lines.append("   " + " | ".join(details))
        lines.append(f"   DOI: {paper['doi'] or '[unavailable]'} | Sources: {', '.join(paper['sources'])}")
        abstract = next((record["abstract"] for record in paper["records"] if record.get("abstract")), None)
        if abstract:
            summary = " ".join(abstract.split())
            lines.append("   " + summary[:280] + ("…" if len(summary) > 280 else ""))
        for record in paper["records"]:
            if record.get("url"):
                lines.append(f"   {record['url']}")
            if record.get("is_retracted"):
                lines.append("   WARNING: provider marks this paper as retracted.")
    if result["answers"]:
        lines.append("\nProvider-generated answers and citations are retained in results.json; they are not verified primary evidence.")
    lines.extend((f"\nRecorded at: {result['created_at']}", f"Results: {result['run_directory']}/results.json", f"Resume: vestigare paper resume {result['run_directory']}", result["coverage"]))
    return "\n".join(lines)
