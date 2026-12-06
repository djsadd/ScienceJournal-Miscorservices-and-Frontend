"""Check the references of a manuscript before the model reviews it.

DOIs are looked up in Crossref (falling back to doi.org for DataCite and other
agencies), so the model can compare each cited work with its real metadata.
URLs are probed for reachability. The URLs come from an untrusted manuscript,
so only public hosts are contacted and redirects are never followed.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import asdict, dataclass
from urllib.parse import quote, urlparse

import httpx

from app import config

USER_AGENT = "ScienceJournal-ReviewAssistant/1.0 (reference check)"


@dataclass
class LinkResult:
    kind: str  # doi | url
    target: str
    status: str  # ok | redirect | not_found | broken | unreachable | blocked | skipped
    http_status: int | None = None
    title: str | None = None
    year: int | None = None
    container: str | None = None

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


async def is_public_host(host: str) -> bool:
    if not host:
        return False
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        return literal.is_global
    except ValueError:
        pass
    if host.lower() in {"localhost"} or "." not in host:
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return False
    addresses = {info[4][0] for info in infos}
    return bool(addresses) and all(ipaddress.ip_address(addr.split("%")[0]).is_global for addr in addresses)


async def check_doi(client: httpx.AsyncClient, doi: str) -> LinkResult:
    try:
        response = await client.get(f"https://api.crossref.org/works/{quote(doi, safe='/')}")
        if response.status_code == 200:
            message = response.json().get("message", {})
            year_parts = (message.get("issued") or {}).get("date-parts") or [[None]]
            return LinkResult(
                kind="doi", target=doi, status="ok", http_status=200,
                title=" ".join(message.get("title") or [])[:300] or None,
                year=year_parts[0][0] if year_parts and year_parts[0] else None,
                container=" ".join(message.get("container-title") or [])[:200] or None,
            )
        # Not in Crossref: the DOI may belong to DataCite, mEDRA, etc.
        resolver = await client.head(f"https://doi.org/{quote(doi, safe='/')}", follow_redirects=False)
        if resolver.status_code in (301, 302, 303, 307, 308):
            return LinkResult(kind="doi", target=doi, status="ok", http_status=resolver.status_code)
        return LinkResult(kind="doi", target=doi, status="not_found", http_status=resolver.status_code)
    except (httpx.HTTPError, ValueError):
        return LinkResult(kind="doi", target=doi, status="unreachable")


async def check_url(client: httpx.AsyncClient, url: str) -> LinkResult:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not await is_public_host(parsed.hostname or ""):
        return LinkResult(kind="url", target=url, status="blocked")
    try:
        response = await client.head(url, follow_redirects=False)
        if response.status_code in (403, 405, 501):
            async with client.stream("GET", url, follow_redirects=False) as streamed:
                response = streamed
        code = response.status_code
        status = "ok" if code < 300 else "redirect" if code < 400 else "not_found" if code in (404, 410) else "broken"
        # Many publishers answer 403 to bots although the page exists for people.
        if code in (401, 403, 429):
            status = "restricted"
        return LinkResult(kind="url", target=url, status=status, http_status=code)
    except httpx.HTTPError:
        return LinkResult(kind="url", target=url, status="unreachable")


async def check_links(dois: list[str], urls: list[str]) -> list[LinkResult]:
    doi_targets = dois[: config.AI_MAX_DOIS_TO_CHECK]
    # A doi.org URL is already covered by its DOI.
    url_targets = [u for u in urls if "doi.org/" not in u.lower()][: config.AI_MAX_URLS_TO_CHECK]
    skipped = [LinkResult(kind="doi", target=d, status="skipped") for d in dois[len(doi_targets):]]
    if not doi_targets and not url_targets:
        return skipped
    semaphore = asyncio.Semaphore(8)
    timeout = httpx.Timeout(config.AI_LINK_CHECK_TIMEOUT)

    async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": USER_AGENT}) as client:
        async def guarded(coro_factory, target):
            async with semaphore:
                return await coro_factory(client, target)

        tasks = [asyncio.create_task(guarded(check_doi, d)) for d in doi_targets]
        tasks += [asyncio.create_task(guarded(check_url, u)) for u in url_targets]
        done, pending = await asyncio.wait(tasks, timeout=config.AI_LINK_CHECK_BUDGET_SECONDS)
        for task in pending:
            task.cancel()
    results: list[LinkResult] = []
    for task, target in zip(tasks, doi_targets + url_targets):
        if task in done and not task.cancelled() and task.exception() is None:
            results.append(task.result())
        else:
            kind = "doi" if target in doi_targets else "url"
            results.append(LinkResult(kind=kind, target=target, status="unreachable"))
    return results + skipped


def summarize(results: list[LinkResult]) -> dict:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    problems = [r.as_dict() for r in results if r.status in {"not_found", "broken", "unreachable"}]
    return {"checked": sum(1 for r in results if r.status != "skipped"), "counts": counts, "problems": problems[:40]}


def to_prompt(results: list[LinkResult]) -> str:
    if not results:
        return "Ссылки и DOI в рукописи не найдены или не проверялись."
    labels = {
        "ok": "найден", "redirect": "перенаправление", "not_found": "НЕ НАЙДЕН", "broken": "ОШИБКА",
        "unreachable": "не удалось проверить", "blocked": "не проверялся (внутренний адрес)",
        "restricted": "доступ ограничен сайтом", "skipped": "не проверялся (лимит)",
    }
    lines = []
    for r in results:
        line = f"- {r.kind.upper()} {r.target}: {labels.get(r.status, r.status)}"
        if r.http_status:
            line += f" (HTTP {r.http_status})"
        meta = "; ".join(x for x in (r.title and f"название в Crossref: «{r.title}»", r.container, r.year and str(r.year)) if x)
        if meta:
            line += f" — {meta}"
        lines.append(line)
    return "\n".join(lines)
