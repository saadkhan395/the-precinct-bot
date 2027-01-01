"""Builds a Content Package v1 for The Daily Precinct Creative Studio from the bot's own data.

Rules (same as the studio's): text comes ONLY from the bot's verified story + its generated copy;
nothing is invented here. No photos are sent unless their licence and credit are known (the studio
rejects photos without them), so by default the studio draws a clean typographic design.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

SCHEMA_VERSION = "1.0"
BRAND_PROFILE = "daily-precinct-v1"

CATEGORY_MAP = {
    "conflict": "international_conflict",
    "controversy": "political_controversy",
    "tragedy": "tragedy",
    "positive": "positive_development",
    "economy": "economy",
    "elections": "elections",
    "science": "science",
    "breaking": "breaking_news",
    # categories the image/carousel copy writer uses
    "breaking news": "breaking_news",
    "policy explainer": "political_controversy",
    "political timeline": "political_controversy",
    "fact check": "political_controversy",
    "historical context": "political_controversy",
    "analysis": "political_controversy",
}


class PackageError(ValueError):
    pass


def story_id_from_cluster(cluster_id) -> str:
    sid = re.sub(r"[^A-Za-z0-9]", "", str(cluster_id))
    if not 4 <= len(sid) <= 64:
        raise PackageError(f"Cluster ID {cluster_id!r} cannot be used as a story id")
    return sid


def map_category(raw: str) -> str:
    key = " ".join((raw or "").lower().split())
    return CATEGORY_MAP.get(key, "breaking_news")  # unknown wording -> the neutral default look


def utc_iso(raw) -> str:
    """Any ISO-ish timestamp -> 2026-01-02T03:04:05Z (naive times are treated as UTC)."""
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise PackageError(f"Bad publication time {raw!r}") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_outlets(cell) -> list:
    out = [o.strip() for o in re.split(r"[,\n]", str(cell)) if o.strip()]
    if not out:
        raise PackageError("Story has no outlets")
    return [o[:100] for o in out[:20]]


def parse_source_urls(cell) -> list:
    urls = []
    for u in re.findall(r"https://[^\s,]+", str(cell)):
        u = u.rstrip(".);")
        if u not in urls and len(u) <= 2048:
            urls.append(u)
    if not urls:
        raise PackageError("Story has no https source URL (the studio rejects packages without sources)")
    return urls[:20]


def hashtags(tags) -> list:
    out = []
    for t in tags or []:
        t = str(t).strip()
        if not t.startswith("#"):
            t = "#" + t
        if re.fullmatch(r"#[A-Za-z0-9_]{1,60}", t) and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:30]


def _clip(text, n):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _base(kind, story, *, headline, summary, category, caption, alt_text, why, cta, tags, version):
    sid = story_id_from_cluster(story["Cluster ID"])
    pkg = {
        "schema_version": SCHEMA_VERSION,
        "story_id": sid,
        "version": int(version),
        "formats": [kind],
        "publication_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "story": {
            "headline": _clip(headline, 200) if len(str(headline)) >= 10 else _clip(story["Headline"], 200),
            "summary": _clip(summary, 2000),
            "category": map_category(category),
            "outlets": parse_outlets(story["Outlets"]),
            "source_urls": parse_source_urls(story["Source URLs"]),
            "source_published_utc": utc_iso(story["Earliest Published (UTC)"]),
        },
        "copy": {
            "caption": _clip(caption, 2200),
            "alt_text": _clip(alt_text, 1000),
            "hashtags": hashtags(tags),
        },
        "brand_profile": BRAND_PROFILE,
        "options": {"aspect_ratios": ["4:5"]},
    }
    if why:
        pkg["copy"]["why_it_matters"] = _clip(why, 1000)
    if cta:
        pkg["copy"]["cta"] = _clip(cta, 150)
    return pkg


def image_package(story, copy, caption, alt_text, version=1):
    """`copy` = result of generate.groq_client.write_copy; caption/alt_text = exactly what the bot stores in the Sheet."""
    return _base(
        "image", story,
        headline=copy["headline"], summary=copy["caption"], category=copy["category"],
        caption=caption, alt_text=alt_text, why=copy.get("why_it_matters"), cta=copy.get("cta"),
        tags=copy.get("hashtags"), version=version,
    )


def carousel_package(story, copy, caption, alt_text, version=1):
    """`copy` = result of generate.carousel_copy.write_carousel (hook, cover_headline, slides[{title, points}], ...)."""
    roles = ["main", "details", "impact"]
    scenes = [{"id": "s1", "role": "hook", "text": _clip(copy["hook"], 600)}]
    for i, s in enumerate(copy["slides"][:3]):
        scenes.append({"id": f"s{i + 2}", "role": roles[i], "text": _clip(" ".join(s["points"]), 600)})
    scenes.append({"id": f"s{len(scenes) + 1}", "role": "cta", "text": _clip(copy["cta"], 600)})
    pkg = _base(
        "carousel", story,
        headline=copy["cover_headline"], summary=copy["caption"], category=copy["category"],
        caption=caption, alt_text=alt_text, why=copy.get("why_it_matters"), cta=copy.get("cta"),
        tags=copy.get("hashtags"), version=version,
    )
    pkg["copy"]["headline_short"] = _clip(copy["cover_headline"], 80)
    pkg["script"] = {"scenes": scenes}
    return pkg


def reel_package(story, script, caption, alt_text, version=1):
    """`script` = result of generate.reel_copy.write_reel_script (scene_1_hook ... scene_7_cta)."""
    keys = [
        ("scene_1_hook", "hook"), ("scene_2_context", "context"), ("scene_3_main", "main"),
        ("scene_4_details", "details"), ("scene_5_impact", "impact"), ("scene_6_next", "next"),
        ("scene_7_cta", "cta"),
    ]
    scenes = [{"id": f"s{i + 1}", "role": role, "text": _clip(script[k], 600)} for i, (k, role) in enumerate(keys)]
    pkg = _base(
        "reel", story,
        headline=story["Headline"], summary=script["caption"], category=script["category"],
        caption=caption, alt_text=alt_text, why=script.get("why_it_matters"), cta=None,
        tags=script.get("hashtags"), version=version,
    )
    pkg["script"] = {"scenes": scenes, "voiceover_text": _clip(script.get("voiceover_script", " ".join(s["text"] for s in scenes)), 3000)}
    pkg["options"] = {"aspect_ratios": ["9:16"], "target_duration_s": 60}
    return pkg


MAX_REEL_S = 85  # Instagram Reels may run to 90 s; keep a little room under the studio limit.


def reel_seconds_from_rejection(reasons):
    """If the studio refused a Reel only because the voice-over ran longer or shorter than the requested
    length, return the real length in whole seconds (when it is a sensible Reel length), else None."""
    m = re.search(r"reel is (\d+(?:\.\d+)?)s but \d+s was requested", " ".join(str(r) for r in reasons or []))
    if not m:
        return None
    secs = round(float(m.group(1)))
    return secs if 15 <= secs <= MAX_REEL_S else None
