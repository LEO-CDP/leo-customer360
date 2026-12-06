"""Page cards: one short doc per admin-app page, pinned ahead of the retrieved chunks.

A card is a markdown file under ``CORPUS_DIR/pages/`` whose frontmatter names the route it
describes (``page: "/profiles/:id"``). When a caller says which page the user is on, the card
goes first in the prompt, so "what is this page?" can be answered even though no search query
would find it. Cards are parsed once and cached; a reindex clears the cache (``_cards.cache_clear()``), so a
restart is not needed after editing one.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import frontmatter

from .config import CORPUS_DIR

_log = logging.getLogger(__name__)

CARD_MAX_CHARS = 4000  # a card must stay short; anything longer is cut, not trusted to fit


@lru_cache(maxsize=4)
def _cards(root: Path) -> tuple:
    """Every readable card under ``root`` as (path, frontmatter post), sorted by file name."""
    out = []
    for path in sorted(root.glob("*.md")):
        try:
            out.append((path, frontmatter.loads(path.read_text(encoding="utf-8"))))
        except Exception as exc:  # noqa: BLE001 - one broken card must not fail every answer
            _log.warning("Skipping unreadable page card %s (%s)", path.name, exc)
    return tuple(out)


def _find_card(page: str | None, lang: str | None, root: Path | None):
    """(path, frontmatter post) of the card for this route, or None. English cards name the route as
    ``page:``, Vietnamese twins as ``route:`` + ``lang: vi``; the twin matching ``lang`` wins, else the other."""
    wanted = (page or "").strip()
    cards = (root or CORPUS_DIR / "pages")
    if not wanted or not cards.is_dir():
        return None
    found = None
    for path, post in _cards(cards):
        if str(post.get("page") or post.get("route") or "").strip() != wanted:
            continue
        if (post.get("lang") == "vi") == (lang == "vi"):
            return path, post
        found = found or (path, post)
    return found


def page_card_path(page: str | None, lang: str | None = None) -> str | None:
    """Corpus-relative path (``pages/x.md``) of the card for this route, or None."""
    found = _find_card(page, lang, None)
    return f"pages/{found[0].name}" if found else None


def page_card(page: str | None, root: Path | None = None, lang: str | None = None) -> tuple[str, str] | None:
    """(title, text) of the card for this route pattern, or None when there is none."""
    found = _find_card(page, lang, root)
    if not found:
        return None
    path, post = found
    body = post.content.strip()
    if len(body) > CARD_MAX_CHARS:
        _log.warning("Page card %s is %d chars; truncating to %d", path.name, len(body), CARD_MAX_CHARS)
    return str(post.get("title") or path.stem), body[:CARD_MAX_CHARS]
