"""Per-page head and lead text of the web interface (docs/API.md, "Веб-интерфейс Sol Index").

The texts come from the build's ``seo.json``. ``resolve_head`` is pure and mirrors
``frontend/src/seo``: both sides are checked against the same example cases.
"""

import html
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, unquote

from app.services.v2 import ROVER_SLUGS

logger = logging.getLogger(__name__)

SEO_NAME = "seo.json"
SEO_MAX_BYTES = 256 * 1024
_MAX_PAGES = 256
_MAX_ITEMS = 64
_MAX_TEXT = 2000

SITE_NAME = "Sol Index"
NOT_FOUND_TITLE = "Page not found — Sol Index"
NOT_FOUND_H1 = "Page not found"
NOINDEX = "noindex, follow"
IMAGE_PATH = "/og.jpg"
IMAGE_ALT = (
    "Curiosity on Mars, self-portrait at Mont Mercou. "
    "Curiosity self-portrait, sol 3070. NASA/JPL-Caltech/MSSS"
)

HEAD_START = "<!--seo:head-->"
HEAD_END = "<!--/seo:head-->"
BODY_MARK = "<!--seo:body-->"

PLACEHOLDERS = frozenset(
    {
        "rover",
        "rover_name",
        "photos",
        "photos_total",
        "max_sol",
        "landing_date",
        "sol",
        "earth_date",
        "photo_id",
        "photo_title",
        "camera_name",
        "credit",
    }
)
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# The route parameters, as in the interface's route table (routes.json).
_PARAMS = {
    "sol": re.compile(r"0|[1-9][0-9]{0,9}"),
    "photo_id": re.compile(r"[1-9][0-9]{0,9}"),
    "data_set": re.compile(r"samples|radiation|weather"),
}
_DIGITS = re.compile(r"[0-9]+")
_ROVER_PAGE = "/rovers/{rover}"
_SOL_VARIANT = "?sol"
_CONDITIONS_PAGE = "/rovers/{rover}/sols/{sol}/conditions"
_MAX_SOL = 2**31 - 1


@dataclass(frozen=True)
class PageHead:
    title: str | None
    description: str | None = None
    canonical: str | None = None
    robots: str | None = None
    h1: str | None = None
    lead: list[str] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)


NOT_FOUND_HEAD = PageHead(title=NOT_FOUND_TITLE, robots=NOINDEX, h1=NOT_FOUND_H1)


# --- loading -----------------------------------------------------------------------------


def _check_text(value: object) -> None:
    if not isinstance(value, str) or len(value) > _MAX_TEXT:
        raise ValueError("text must be a short string")
    unknown = set(_PLACEHOLDER.findall(value)) - PLACEHOLDERS
    if unknown:
        raise ValueError(f"unknown placeholder {sorted(unknown)[0]}")


def _check_list(value: object) -> list[object]:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS:
        raise ValueError("a short list is expected")
    return value


def _check_link(link: object) -> None:
    if not isinstance(link, dict):
        raise ValueError("a link must be an object")
    href, text = link.get("href"), link.get("text")
    _check_text(href)
    _check_text(text)
    if not isinstance(href, str) or not href.startswith("/") or href[1:2] in ("/", "\\"):
        raise ValueError("a link must be a path of the site")


def _check_page(page: object) -> None:
    if not isinstance(page, dict):
        raise ValueError("a page must be an object")
    if page.get("lang", "en") not in ("en", "ru"):
        raise ValueError("unknown lang")
    if not isinstance(page.get("index", True), bool):
        raise ValueError("index must be a boolean")
    sitemap = page.get("sitemap", False)
    if not isinstance(sitemap, bool) and any(r not in ROVER_SLUGS for r in _check_list(sitemap)):
        raise ValueError("sitemap must be a boolean or a list of rovers")
    if "rovers" in page and any(r not in ROVER_SLUGS for r in _check_list(page["rovers"])):
        raise ValueError("rovers must be a list of rovers")
    if not all(isinstance(name, str) for name in _check_list(page.get("filters", []))):
        raise ValueError("filters must be strings")
    for name in ("title", "description", "h1"):
        if name in page:
            _check_text(page[name])
    for sentence in _check_list(page.get("lead", [])):
        _check_text(sentence)
    for link in _check_list(page.get("links", [])):
        _check_link(link)


def _check_seo(data: object) -> dict[str, object]:
    version = data.get("version") if isinstance(data, dict) else None
    if not isinstance(data, dict) or type(version) is not int or version != 1:
        raise ValueError("unsupported seo.json version")
    pages = data.get("pages")
    if not isinstance(pages, dict) or not 0 < len(pages) <= _MAX_PAGES:
        raise ValueError("pages must be a non-empty object")
    for key, page in pages.items():
        base = key.removesuffix(_SOL_VARIANT)
        if not base.startswith("/") or "?" in base or (base != key and base not in pages):
            raise ValueError("bad page key")
        _check_page(page)
    return data


def load_seo(dist_dir: Path) -> tuple[dict[str, object] | None, bool, Exception | None]:
    """Blocking: ``dist_dir/seo.json``, whether the result may be cached and the error.

    A missing or broken file gives None; a read error other than "missing" is not cacheable.
    """
    cacheable = True
    try:
        with open(dist_dir / SEO_NAME, "rb") as handle:
            raw = handle.read(SEO_MAX_BYTES + 1)
        if len(raw) > SEO_MAX_BYTES:
            raise ValueError(f"seo.json is larger than {SEO_MAX_BYTES} bytes")
        return _check_seo(json.loads(raw.decode("utf-8"))), True, None
    except FileNotFoundError as exc:
        error: Exception = exc
    except OSError as exc:
        error, cacheable = exc, False
    except (ValueError, RecursionError) as exc:
        error = exc
    return None, cacheable, error


# --- matching ----------------------------------------------------------------------------


def path_parts(path: str) -> list[str]:
    return [unquote(part) for part in path.split("/") if part]


def _accepts(name: str, value: str) -> bool:
    if name == "rover":
        return value.lower() in ROVER_SLUGS
    pattern = _PARAMS.get(name)
    if pattern is None or pattern.fullmatch(value) is None:
        return False
    return name != "sol" or int(value) <= _MAX_SOL


def _match(template: str, parts: list[str]) -> dict[str, str] | None:
    expected = [part for part in template.split("/") if part]
    if len(expected) != len(parts):
        return None
    params: dict[str, str] = {}
    for wanted, actual in zip(expected, parts, strict=True):
        if wanted.startswith("{") and wanted.endswith("}"):
            name = wanted[1:-1]
            if not _accepts(name, actual):
                return None
            params[name] = actual.lower() if name == "rover" else actual
        elif wanted != actual:
            return None
    return params


def match_page(seo: Mapping[str, object], path: str) -> tuple[str, dict[str, str]] | None:
    """The ``seo.json`` key of a path and its parameters; literal keys beat templates."""
    pages = seo.get("pages")
    if not isinstance(pages, dict):
        return None
    parts = path_parts(path)
    for key in sorted((k for k in pages if "?" not in k), key=lambda k: k.count("{")):
        params = _match(key, parts)
        if params is not None:
            return key, params
    return None


def parse_sol(value: str) -> int | None:
    if _DIGITS.fullmatch(value) is None:
        return None
    digits = value.lstrip("0") or "0"
    # Length first: int() of a huge string is slow or refused.
    if len(digits) > len(str(_MAX_SOL)) or int(digits) > _MAX_SOL:
        return None
    return int(digits)


def query_sol(query: str) -> str | None:
    """The first ``sol`` of the query string, as written (may be empty)."""
    for name, value in parse_qsl(query, keep_blank_values=True):
        if name == "sol":
            return value
    return None


def _page_placeholders(page: Mapping[str, object]) -> set[str]:
    texts: list[object] = [page.get(name) for name in ("title", "description", "h1")]
    lead, links = page.get("lead"), page.get("links")
    texts.extend(lead if isinstance(lead, list) else [])
    for link in links if isinstance(links, list) else []:
        texts.extend((link.get("href"), link.get("text")))
    return {name for text in texts if isinstance(text, str) for name in _PLACEHOLDER.findall(text)}


def needs_facts(seo: Mapping[str, object], path: str) -> bool:
    """Whether the head of ``path`` depends on the database.

    It does not for a page whose texts use nothing but the address and which either has no
    parameters (no existence rule, no rover name for the breadcrumbs) or is never indexed.
    """
    matched = match_page(seo, path)
    if matched is None:
        return False
    key, params = matched
    page: Mapping[str, object] = seo["pages"][key]  # type: ignore[index]
    if _page_placeholders(page) - {"rover"}:
        return True
    return bool(params) and page.get("index", True) is not False


# --- resolving ---------------------------------------------------------------------------


def _format(name: str, value: object) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value.isoformat()[:10]
    if isinstance(value, int) and name == "photos":
        return f"{value:,}"
    if isinstance(value, int) and name == "photos_total":
        # Millions rounded down to 0.1; below that there is no number worth saying.
        return f"{value // 100_000 / 10:.1f}" if value >= 100_000 else None
    if name in ("earth_date", "landing_date"):
        return str(value)[:10]
    return str(value)


def _substitute(template: object, values: Mapping[str, str]) -> str | None:
    """One pass over the template; None if a placeholder has no value."""
    if not isinstance(template, str) or not template:
        return None
    if any(name not in values for name in _PLACEHOLDER.findall(template)):
        return None
    return _PLACEHOLDER.sub(lambda found: values[found.group(1)], template)


def _sentences(template: object, values: Mapping[str, str]) -> str | None:
    """The text without the sentences whose placeholders have no value."""
    if not isinstance(template, str):
        return None
    kept = (_substitute(part, values) for part in _SENTENCE_END.split(template.strip()))
    return " ".join(part for part in kept if part) or None


def _values(params: dict[str, str], sol: int | None, facts: Mapping[str, object]) -> dict[str, str]:
    # The address wins over the facts.
    raw: dict[str, object] = {**facts, **params}
    if sol is not None:
        raw["sol"] = sol
    if not raw.get("photo_title") and raw.get("camera_name") and raw.get("sol") is not None:
        raw["photo_title"] = f"{raw['camera_name']}, sol {raw['sol']}"
    formatted = {name: _format(name, value) for name, value in raw.items()}
    return {name: value for name, value in formatted.items() if value is not None}


def _links(page: Mapping[str, object], values: Mapping[str, str]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    links = page.get("links")
    for link in links if isinstance(links, list) else []:
        href, text = _substitute(link.get("href"), values), _substitute(link.get("text"), values)
        if href and text:
            found.append({"href": href, "text": text})
    return found


def _canonical_path(key: str, params: dict[str, str], sol: int | None) -> str:
    parts = [part for part in key.removesuffix(_SOL_VARIANT).split("/") if part]
    filled = [params[p[1:-1]] if p.startswith("{") else p for p in parts]
    return "/" + "/".join(filled) + (f"?sol={sol}" if sol is not None else "")


def resolve_head(
    seo: dict[str, object],
    path: str,
    query: str,
    facts: Mapping[str, object],
    base: str | None,
) -> PageHead:
    """The head of the page at ``path?query`` given what is known about it (``facts``)."""
    matched = match_page(seo, path)
    if matched is None:
        return NOT_FOUND_HEAD
    key, params = matched
    pages: dict[str, dict[str, object]] = seo["pages"]  # type: ignore[assignment]
    page = pages[key]
    # Only the rover's own page has a sol in its address.
    raw_sol = query_sol(query) if key == _ROVER_PAGE else None
    sol = parse_sol(raw_sol) if raw_sol is not None else None
    if sol is not None:
        page = {**page, **pages.get(key + _SOL_VARIANT, {})}
    values = _values(params, sol, facts)
    filters = page.get("filters")
    names = {name for name, _ in parse_qsl(query, keep_blank_values=True)}
    rovers = page.get("rovers")
    # The page has no content for this rover.
    empty = "rover" in params and isinstance(rovers, list) and params["rover"] not in rovers
    hidden = (
        empty
        or page.get("index", True) is False
        or bool(names.intersection(filters if isinstance(filters, list) else []))
        or (raw_sol is not None and (sol is None or not facts.get("photos")))
        or ("photo_id" in params and "sol" not in values)
        or (key == _CONDITIONS_PAGE and not facts.get("photos"))
    )
    canonical = None
    if base is not None and not hidden:
        canonical = base + _canonical_path(key, params, sol)
    lead = None if empty else page.get("lead")
    sentences = (_sentences(item, values) for item in (lead if isinstance(lead, list) else []))
    return PageHead(
        title=_substitute(page.get("title"), values),
        description=_sentences(page.get("description"), values),
        canonical=canonical,
        robots=NOINDEX if hidden else None,
        h1=_substitute(page.get("h1"), values),
        lead=[sentence for sentence in sentences if sentence],
        links=_links(page, values),
    )


# --- rendering ---------------------------------------------------------------------------

_TITLE_TAG = re.compile(r"<title>.*?</title>", re.DOTALL)
_DESCRIPTION_TAG = re.compile(r'<meta\s+name="description"[^>]*>', re.DOTALL)


def _escape(value: str) -> str:
    return html.escape(value, quote=True)


def _meta(attribute: str, name: str, content: str) -> str:
    return f'<meta {attribute}="{name}" content="{_escape(content)}">'


def _json_ld(data: Mapping[str, object]) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        text = text.replace(char, escaped)
    return f'<script type="application/ld+json">{text}</script>'


def _structured_data(head: PageHead, base: str, rover: tuple[str, str] | None) -> str:
    """``WebSite`` on the home page, ``BreadcrumbList`` inside; ``rover`` is (slug, name)."""
    home = base + "/"
    if head.canonical == home:
        site = {"@type": "WebSite", "name": SITE_NAME, "url": home}
        return _json_ld({"@context": "https://schema.org", **site})
    crumbs = [(SITE_NAME, home)]
    if rover is not None and head.canonical != f"{base}/rovers/{rover[0]}":
        crumbs.append((rover[1], f"{base}/rovers/{rover[0]}"))
    crumbs.append((head.h1 or head.title or SITE_NAME, head.canonical or home))
    items = [
        {"@type": "ListItem", "position": position, "name": name, "item": url}
        for position, (name, url) in enumerate(crumbs, start=1)
    ]
    return _json_ld(
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}
    )


def _head_block(
    original: str, head: PageHead, base: str | None, rover: tuple[str, str] | None
) -> str:
    """The tags between the head markers; the build's own title and description stay when
    the page has none."""
    tags: list[str] = []
    fallback_title = _TITLE_TAG.search(original)
    if head.title is not None:
        tags.append(f"<title>{_escape(head.title)}</title>")
    elif fallback_title is not None:
        tags.append(fallback_title.group(0))
    fallback_description = _DESCRIPTION_TAG.search(original)
    if head.description is not None:
        tags.append(_meta("name", "description", head.description))
    elif head.title != NOT_FOUND_TITLE and fallback_description is not None:
        tags.append(fallback_description.group(0))
    if head.robots is not None:
        tags.append(_meta("name", "robots", head.robots))
    if head.canonical is not None:
        tags.append(f'<link rel="canonical" href="{_escape(head.canonical)}">')
    if base is not None:
        tags.append(_meta("name", "site-base", base))
    tags.extend(_social_tags(head, base))
    if base is not None and head.canonical is not None:
        tags.append(_structured_data(head, base, rover))
    return "\n".join(tags)


def _social_tags(head: PageHead, base: str | None) -> list[str]:
    if head.title is None or head.title == NOT_FOUND_TITLE:
        return []
    tags = [
        _meta("property", "og:type", "website"),
        _meta("property", "og:site_name", SITE_NAME),
        _meta("property", "og:title", head.title),
    ]
    if head.description is not None:
        tags.append(_meta("property", "og:description", head.description))
    if head.canonical is not None:
        tags.append(_meta("property", "og:url", head.canonical))
    if base is not None:
        tags.append(_meta("property", "og:image", base + IMAGE_PATH))
        tags.append(_meta("property", "og:image:alt", IMAGE_ALT))
    tags.append(_meta("name", "twitter:card", "summary_large_image"))
    return tags


def _body_block(head: PageHead) -> str:
    if head.h1 is None:
        return ""
    blocks = [f"<h1>{_escape(head.h1)}</h1>"]
    blocks.extend(f"<p>{_escape(sentence)}</p>" for sentence in head.lead)
    if head.links:
        items = "".join(
            f'<li><a href="{_escape(link["href"])}">{_escape(link["text"])}</a></li>'
            for link in head.links
        )
        blocks.append(f"<ul>{items}</ul>")
    return f'<div class="page-lead">{"".join(blocks)}</div>'


def warn_no_seo(dist: str, reason: object) -> None:
    logger.warning("No usable %s in %s (%s): pages are served as they are", SEO_NAME, dist, reason)


def warn_no_markers() -> None:
    logger.warning("index.html has no seo markers: pages are served as they are")


def render_page(
    template: bytes,
    head: PageHead,
    base: str | None,
    rover: tuple[str, str] | None = None,
) -> bytes | None:
    """``index.html`` with the page's head and body; None if the build has no markers."""
    try:
        text = template.decode("utf-8")
    except UnicodeDecodeError:
        return None
    start = text.find(HEAD_START)
    end = text.find(HEAD_END, start + len(HEAD_START))
    body = text.find(BODY_MARK, end + len(HEAD_END))
    if start < 0 or end < 0 or body < 0:
        return None
    original = text[start + len(HEAD_START) : end]
    # Spliced by position in one go: inserted values are never scanned again.
    page = "".join(
        (
            text[:start],
            _head_block(original, head, base, rover),
            text[end + len(HEAD_END) : body],
            _body_block(head),
            text[body + len(BODY_MARK) :],
        )
    )
    return page.encode("utf-8", errors="replace")
