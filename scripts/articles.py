#!/usr/bin/env python3
"""Keep data/articles.yml up to date without typing entries out by hand.

  python3 scripts/articles.py add <url> [<url> ...]   add specific pieces
  python3 scripts/articles.py discover [--dry-run] [--summary FILE]
                                                     find new pieces on the
                                                     Observer author page
  python3 scripts/articles.py apply-choices EVENT_JSON
                                                     (used by GitHub) apply the
                                                     ticks in the review PR

Pieces found by `discover` start as `hidden: true`. In the weekly pull
request you tick the ones to show (and any to feature); a GitHub job then
runs `apply-choices` to update data/articles.yml to match.

Each new entry's title and date come from the article's own page (its
og:title / published-date tags). New entries go at the top of the file.
Edit them afterwards if needed: set `favourite: true` to feature a piece,
or `hidden: true` to keep it off the site (the checker won't re-suggest it).

Uses only the Python standard library.
"""
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "articles.yml"
AUTHOR_PAGE = "https://observer.co.uk/contributor/ben-zaranko"
UA = "Mozilla/5.0 (compatible; personal-site-article-checker)"
ARTICLE_RE = re.compile(r"/article/[a-z0-9-]+/?$")


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")


def canonical(url: str) -> str:
    u = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit((u.scheme or "https", u.netloc, u.path.rstrip("/"), "", ""))


def known_urls() -> set:
    text = DATA.read_text(encoding="utf-8")
    return {canonical(m) for m in re.findall(r"^\s+path:\s*(\S+)", text, re.M)}


def meta(page: str, *names: str):
    for n in names:
        m = re.search(
            r'<meta[^>]+(?:property|name|itemprop)=["\']%s["\'][^>]*content=["\']([^"\']*)' % re.escape(n), page, re.I
        ) or re.search(
            r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name|itemprop)=["\']%s["\']' % re.escape(n), page, re.I
        )
        if m and m.group(1).strip():
            return html.unescape(m.group(1).strip())
    return None


def jsonld_date(page: str):
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', block)
        if m:
            return m.group(1)
    return None


def outlet_for(url: str) -> str:
    host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
    return {
        "observer.co.uk": "The Observer",
        "thetimes.com": "The Times",
        "thetimes.co.uk": "The Times",
        "prospectmagazine.co.uk": "Prospect Magazine",
        "theconversation.com": "The Conversation",
        "ft.com": "Financial Times",
    }.get(host, host)


def describe(url: str) -> dict:
    page = fetch(url)
    title = meta(page, "og:title", "twitter:title")
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
        title = html.unescape(m.group(1)).strip() if m else url
    title = re.sub(r"\s*[|\-–—]\s*(The Observer|Observer)\s*$", "", title)
    date = meta(page, "article:published_time", "datePublished", "pubdate", "date") or jsonld_date(page)
    date = date[:10] if date and re.match(r"\d{4}-\d{2}-\d{2}", date) else None
    return {"title": title, "path": canonical(url), "date": date, "outlet": outlet_for(url),
            "byline": has_byline(page)}


AUTHOR_NAME = "Zaranko"


def has_byline(page: str) -> bool:
    """True if the page names Ben as an author.

    Looks at the author meta tags and the structured data first; if the page
    has neither, falls back to whether the name appears on the page at all.
    Site-wide pages linked from the author page (editorial guidelines, etc.)
    fail this check.
    """
    authors = [meta(page, "author", "article:author", "sailthru.author", "parsely-author") or ""]
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        m = re.search(r'"author"\s*:\s*(\{.*?\}|\[.*?\])', block, re.S)
        if m:
            authors.append(m.group(1))
    if any(a.strip() for a in authors):
        return any(AUTHOR_NAME.lower() in a.lower() for a in authors)
    return AUTHOR_NAME.lower() in page.lower()


def to_yaml(a: dict) -> str:
    lines = [
        f"- title: {json.dumps(a['title'], ensure_ascii=False)}",
        f"  path: {a['path']}",
        f"  date: {a['date'] or __import__('datetime').date.today().isoformat() + '  # date not found on the page: please check'}",
        f"  outlet: {json.dumps(a['outlet'], ensure_ascii=False)}",
        "  favourite: false",
    ]
    if a.get("hidden"):
        lines.append("  hidden: true")
    return "\n".join(lines)


def insert(entries: list) -> None:
    text = DATA.read_text(encoding="utf-8")
    i = text.find("\n- title:")
    head, body = (text[: i + 1], text[i + 1 :]) if i >= 0 else (text, "")
    new = "\n\n".join(to_yaml(e) for e in sorted(entries, key=lambda e: e["date"] or "", reverse=True))
    DATA.write_text(head + new + "\n\n" + body, encoding="utf-8")


KEEP_MARK = "<!-- section:show -->"
FAV_MARK = "<!-- section:favourite -->"


def pretty_date(d) -> str:
    try:
        y, m, day = (int(x) for x in str(d).split("-"))
        return f"{day} {['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][m-1]} {y}"
    except Exception:
        return "date unknown"


def checklist(entries: list) -> str:
    """Pull request description: one tick box per new piece, twice over."""
    def item(e):
        title = e["title"].replace("[", "(").replace("]", ")")
        return f"- [ ] {title} ({pretty_date(e['date'])}, [read]({e['path']})) <!-- id:{e['path']} -->"
    lines = [
        f"The weekly check found {len(entries)} new piece(s) on the Observer author page.",
        "",
        "**Tick the pieces to show on the site.** Anything left unticked stays hidden "
        "(and won't be suggested again).",
        "",
        KEEP_MARK,
        *[item(e) for e in entries],
        "",
        "**Also feature as a favourite?** (optional)",
        "",
        FAV_MARK,
        *[item(e) for e in entries],
        "",
        "---",
        "After ticking, wait for the **\u201cChoices saved\u201d** comment (about 30 seconds), "
        "then merge. Merging publishes the site.",
        "",
        "If this isn't merged before next Monday, it will be rebuilt and your ticks reset.",
    ]
    return "\n".join(lines) + "\n"


def parse_choices(body: str):
    """Return {url: (show, favourite)} from a ticked checklist."""
    section, show, fav = None, {}, {}
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        if KEEP_MARK in line:
            section = show
        elif FAV_MARK in line:
            section = fav
        m = re.match(r"\s*[-*]\s+\[([ xX])\].*<!--\s*id:(\S+?)\s*-->", line)
        if m and section is not None:
            section[canonical(m.group(2))] = m.group(1).lower() == "x"
    urls = set(show) | set(fav)
    return {u: (show.get(u, False) or fav.get(u, False), fav.get(u, False)) for u in urls}


def apply_choices(choices: dict) -> list:
    """Set hidden/favourite on the listed entries. Returns a summary per entry."""
    text = DATA.read_text(encoding="utf-8")
    i = text.find("\n- title:")
    head, body = text[: i + 1], text[i + 1 :]
    blocks = body.split("\n\n")
    done = []
    for n, b in enumerate(blocks):
        m = re.search(r"^\s+path:\s*(\S+)", b, re.M)
        if not m or canonical(m.group(1)) not in choices:
            continue
        show, fav = choices[canonical(m.group(1))]
        lines = [l for l in b.rstrip("\n").split("\n") if not re.match(r"\s+(hidden|favourite):", l)]
        lines.append(f"  favourite: {'true' if fav else 'false'}")
        if not show:
            lines.append("  hidden: true")
        blocks[n] = "\n".join(lines) + ("\n" if b.endswith("\n") else "")
        t = re.search(r'^- title:\s*"?(.*?)"?\s*$', b, re.M)
        done.append((t.group(1) if t else m.group(1), show, fav))
    DATA.write_text(head + "\n\n".join(blocks), encoding="utf-8")
    return done


def discover_links() -> list:
    page = fetch(AUTHOR_PAGE)
    links = []
    for href in re.findall(r'href=["\']([^"\'#?]+)', page):
        url = canonical(urllib.parse.urljoin(AUTHOR_PAGE, href))
        if "observer.co.uk" in url and ARTICLE_RE.search(url) and url not in links:
            links.append(url)
    return links


def main(argv: list) -> int:
    if len(argv) < 2 or argv[1] not in {"add", "discover", "apply-choices"}:
        print(__doc__)
        return 2
    if argv[1] == "apply-choices":
        event = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        choices = parse_choices((event.get("pull_request") or {}).get("body") or "")
        if not choices:
            print("No tick boxes found in the pull request description.")
            return 0
        for title, show, fav in apply_choices(choices):
            print(f"  {'SHOW' if show else 'hide'}{' + favourite' if fav else ''}: {title}")
        return 0
    summary = argv[argv.index("--summary") + 1] if "--summary" in argv else None
    have = known_urls()
    if argv[1] == "add":
        urls = [canonical(u) for u in argv[2:]]
        if not urls:
            print("Give at least one URL.")
            return 2
        dry = False
    else:
        dry = "--dry-run" in argv
        urls = discover_links()
        print(f"Found {len(urls)} article links on {AUTHOR_PAGE}")
        if not urls:
            print("No article links found: the page layout may have changed, or it loads articles with JavaScript.")
            return 1
    todo = [u for u in urls if u not in have]
    for u in urls:
        if u in have:
            print(f"  already listed: {u}")
    entries = []
    for u in todo:
        try:
            e = describe(u)
        except Exception as exc:  # keep going if one page fails
            print(f"  could not read {u}: {exc}")
            continue
        if argv[1] == "discover" and not e["byline"]:
            print(f"  skipped (not by Ben): {e['title']}")
            continue
        print(f"  NEW {e['date'] or '????-??-??'}  {e['title']}")
        e["hidden"] = argv[1] == "discover"  # discovered pieces wait for a tick
        entries.append(e)
    if entries and not dry:
        insert(entries)
        print(f"Added {len(entries)} piece(s) to {DATA.relative_to(ROOT)}")
    elif not entries:
        print("Nothing new.")
    if summary:
        Path(summary).write_text(checklist(entries) if entries else "Nothing new.\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
