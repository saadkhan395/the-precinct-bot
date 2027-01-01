"""Find a REAL photo for a story that we are allowed to use, and describe it for the studio.

Source: Wikipedia / Wikimedia Commons only. The studio refuses a photo without a credit and a licence, and
news-site pictures (the article's og:image) belong to the publisher, so they are never sent.

A photo is accepted only when Commons itself says it is public domain, CC0, CC BY or CC BY-SA, and the image
carries no usage restriction. Anything else (fair use, non-commercial, no-derivatives, unknown) is skipped and the
studio draws the clean text design instead. Every failure returns None: a missing photo never stops a post.

The studio shows the credit on the image, and the bot also adds a "Photo:" line to the caption.
"""
import html
import re

import requests

API = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "TheDailyPrecinctBot/1.0 (https://github.com/Saadkhan395/the-precinct-bot)"
TIMEOUT = 15
MIN_WIDTH, MIN_HEIGHT = 800, 500
OK_MIME = ("image/jpeg", "image/png", "image/webp")
THUMB_WIDTH = 1600

_TAGS = re.compile(r"<[^>]+>")


def _clean(text, n=200):
    text = html.unescape(_TAGS.sub(" ", str(text or "")))
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def licence_ok(short_name):
    """True only for public domain, CC0, CC BY and CC BY-SA. Returns the name to show, or None."""
    name = " ".join(str(short_name or "").split())
    low = name.lower()
    if not low:
        return None
    if any(w in low for w in ("fair use", "non-free", "nonfree", "unknown", "no known", "all rights")):
        return None
    if re.search(r"\b(nc|nd)\b", low.replace("-", " ")):
        return None
    if low.startswith("public domain") or low == "pd" or low.startswith("pd-") or low.startswith("pd "):
        return name
    if low.startswith("cc0") or low.startswith("cc-zero"):
        return name
    if re.match(r"^cc[ -]by(?:[ -]sa)?(?:[ -]\d)", low) or low in ("cc by", "cc by-sa"):
        return name
    return None


def entities(headline):
    """Capitalised names in the headline, longest first (the same idea the bot always used)."""
    text = re.sub(r"'s\b", "", headline or "")
    found = re.findall(r"\b[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*\b", text)
    seen, out = set(), []
    for w in sorted(found, key=len, reverse=True):
        if w.lower() not in seen and len(w) >= 4:
            seen.add(w.lower())
            out.append(w)
    return out[:3]


def _get(params, session):
    r = session.get(API, params={**params, "format": "json", "formatversion": 2}, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _top_page(entity, session):
    data = _get(
        {"action": "query", "generator": "search", "gsrsearch": entity, "gsrnamespace": 0, "gsrlimit": 1,
         "prop": "pageimages", "piprop": "name"},
        session,
    )
    pages = data.get("query", {}).get("pages", [])
    if pages and pages[0].get("pageimage"):
        return pages[0]["title"], pages[0]["pageimage"]
    return None, None


def _file_info(filename, session):
    data = _get(
        {"action": "query", "titles": "File:" + filename, "prop": "imageinfo",
         "iiprop": "url|size|mime|extmetadata", "iiurlwidth": THUMB_WIDTH,
         "iiextmetadatafilter": "LicenseShortName|Artist|Credit|Copyrighted|NonFree|Restrictions"},
        session,
    )
    pages = data.get("query", {}).get("pages", [])
    infos = pages[0].get("imageinfo") if pages else None
    return infos[0] if infos else None


def _meta(info, key):
    return str((info.get("extmetadata", {}).get(key) or {}).get("value", "")).strip()


def asset_from_info(title, info):
    """Turn Commons file info into a studio asset, or None if we may not use it. Pure function (easy to test)."""
    if not info or info.get("mime") not in OK_MIME:
        return None
    if int(info.get("width", 0)) < MIN_WIDTH or int(info.get("height", 0)) < MIN_HEIGHT:
        return None
    if _meta(info, "NonFree").lower() in ("true", "1", "yes"):
        return None
    if _meta(info, "Restrictions"):
        return None
    lic = licence_ok(_meta(info, "LicenseShortName"))
    if not lic:
        return None
    url = info.get("thumburl") or info.get("url") or ""
    if not url.startswith("https://upload.wikimedia.org/"):
        return None
    author = _clean(_meta(info, "Artist"), 120) or _clean(_meta(info, "Credit"), 120) or "Wikimedia Commons contributor"
    return {
        "asset_id": "p1",
        "url": url,
        "kind": "photo",
        "subject": _clean(title, 290),
        "credit": _clean(f"{author} / Wikimedia Commons", 200),
        "license": _clean(lic, 200),
        "is_illustration": False,
    }


def find_photo(headline, session=None):
    """A studio asset dict for a free photo of the main subject in the headline, or None."""
    session = session or requests
    head_low = (headline or "").lower()
    for entity in entities(headline):
        try:
            title, filename = _top_page(entity, session)
            if not title:
                continue
            t_low = title.lower()
            # The article must really be about the name in the headline (not a loosely related search hit).
            if not (entity.lower() in t_low or t_low in head_low):
                continue
            asset = asset_from_info(title, _file_info(filename, session))
            if asset:
                return asset
        except Exception:
            continue
    return None


def caption_line(asset):
    """The credit line the bot adds to the post text."""
    return f"Photo: {asset['credit']} ({asset['license']})"


def caption_with_credit(caption, asset):
    """Put the credit line just above the hashtags (the last paragraph). No photo: caption unchanged."""
    if not asset:
        return caption
    head, _, tags = caption.rpartition("\n\n")
    return f"{head}\n\n{caption_line(asset)}\n\n{tags}" if head else caption
