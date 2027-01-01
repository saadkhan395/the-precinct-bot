"""Make ONE post through The Daily Precinct Creative Studio instead of the built-in renderers.

    python src/generate/make_studio_post.py image|carousel|reel

Same story selection, same Groq copy and same Google Sheet row as make_image_post.py / make_carousel_post.py /
make_reel_post.py; only the picture/video is produced by the studio (QC-checked there).
Switched off unless STUDIO_RENDER_ENABLED=1. If the studio rejects the content, nothing is written to output/
and the Sheet row is saved as "Rejected" with the reasons, so a bad post can never be published.
"""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from generate.carousel_copy import write_carousel
from generate.groq_client import write_copy
from generate.make_carousel_post import candidates
from generate.make_image_post import connect, get_content_ws, pick_story
from generate.reel_copy import write_reel_script
from generate.story_text import get_story_text
from research.fetch_news import load_yaml
from studio import client, package, photo

ROOT = Path(__file__).resolve().parents[2]


def _row(headers, values):
    return [values.get(h, "") for h in headers]


def _save(content_ws, headers, cid, ctype, story, caption, alt, status, creative, validation, error=""):
    values = {
        "Content ID": cid, "Content Type": ctype, "Topic": story["Headline"], "Source": story["Outlets"],
        "Source URL": story["Source URLs"], "Source Publication Date": story["Earliest Published (UTC)"],
        "Research Date": story["Research Timestamp (UTC)"],
        "Creation Date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "Status": status, "Caption": caption, "Alt Text": alt, "Creative Format": creative,
        "Validation Result": validation, "Error Message": error,
    }
    content_ws.append_row(_row(headers, values), value_input_option="RAW")


def _find_photo(story):
    """A free, credited Wikimedia photo of the story's main subject, or None (the studio then draws the text design)."""
    if os.environ.get("STUDIO_PHOTOS", "1") == "0":
        return None
    asset = photo.find_photo(story["Headline"])
    print(f"Photo: {asset['subject']} | {asset['license']} | {asset['credit']}" if asset else "Photo: none found under a free licence - text design.")
    return asset


def _with_credit(caption, asset):
    return photo.caption_with_credit(caption, asset)


def main(kind):
    if os.environ.get("STUDIO_RENDER_ENABLED") != "1":
        print("STUDIO_RENDER_ENABLED is not 1: studio rendering is switched off. Nothing done.")
        return
    settings = load_yaml("config/settings.yaml") or {}
    max_age = settings.get("verification", {}).get("max_source_age_hours", 48)
    version = int(os.environ.get("STUDIO_PACKAGE_VERSION", "1"))
    sh = connect()
    content_ws = get_content_ws(sh)
    headers = content_ws.row_values(1)
    used_ids = set(content_ws.col_values(headers.index("Content ID") + 1))
    research_ws = sh.worksheet("Research")

    if kind == "image":
        story, cid = pick_story(research_ws, used_ids, max_age)
        if not story:
            print("No new fresh verified story.")
            return
        copy = write_copy(story["Headline"], story["Outlets"])
        asset = _find_photo(story)
        caption = (
            f"📌 {copy['category'].upper()}\n\n{copy['caption']}\n\n💡 Why it matters:\n{copy['why_it_matters']}\n\n"
            f"{copy['cta']}\n\nSources: {story['Outlets']}\n\n" + " ".join(copy["hashtags"])
        )
        caption = _with_credit(caption, asset)
        alt = f"{copy['category']} graphic from The Daily Precinct. Headline: {copy['headline']}. Why it matters: {copy['why_it_matters']}. Reported by {story['Outlets']}."
        pkg = package.image_package(story, copy, caption, alt, version)
        if asset:
            pkg["assets"] = [asset]
    else:
        feeds = load_yaml("config/sources.yaml")["feeds"]
        story = text = None
        for r in candidates(research_ws, used_ids, max_age)[:5]:
            t = get_story_text(r["Source URLs"], feeds)
            if len(t) >= 80:
                story, text = r, t
                break
        if not story:
            print("No suitable story found.")
            return
        cid = ("CAR-" if kind == "carousel" else "REEL-") + str(story["Cluster ID"])
        if kind == "carousel":
            copy = write_carousel(story["Headline"], story["Outlets"], text)
            asset = _find_photo(story)
            caption = (
                f"📌 {copy['category'].upper()}\n\n{copy['caption']}\n\n💡 Why it matters:\n{copy['why_it_matters']}\n\n"
                f"{copy['cta']}\n\nSources: {story['Outlets']}\n\n" + " ".join(copy["hashtags"])
            )
            caption = _with_credit(caption, asset)
            alt = f"Carousel. {copy['cover_headline']}. {copy['caption']}"
            pkg = package.carousel_package(story, copy, caption, alt, version)
            if asset:
                pkg["assets"] = [asset]
        else:
            script = write_reel_script(story["Headline"], story["Outlets"], text)
            asset = _find_photo(story)
            caption = (
                f"📌 {script['category'].upper()}\n\n{script['caption']}\n\n💡 Why it matters:\n{script['why_it_matters']}\n\n"
                f"Sources: {story['Outlets']}\n\n" + " ".join(script["hashtags"])
            )
            caption = _with_credit(caption, asset)
            alt = f"Vertical video. {script['caption']}"
            pkg = package.reel_package(story, script, caption, alt, version)
            if asset:
                pkg["assets"] = [asset]

    print(f"Sending {cid} to the studio...")
    try:
        try:
            result = client.render(pkg, kind, cid, ROOT, timeout_s=3000 if kind == "reel" else 1200)
        except client.StudioRejected as e:
            # A voice-over that simply runs longer than 60 s is a fine Reel (up to 85 s): ask for its real length, once.
            secs = package.reel_seconds_from_rejection(e.reasons) if kind == "reel" else None
            if not secs:
                raise
            print(f"Voice-over runs {secs}s, not the 60s requested. Asking the studio for a {secs}s Reel.")
            pkg["options"]["target_duration_s"] = secs
            pkg["version"] = int(pkg["version"]) + 1
            result = client.render(pkg, kind, cid, ROOT, timeout_s=3000)
    except (client.StudioRejected, client.StudioNotPublishable) as e:
        print(f"STUDIO REFUSED: {e}")
        _save(content_ws, headers, cid, kind, story, caption, alt, "Rejected", "studio", "studio: rejected", str(e)[:300])
        raise SystemExit(1)
    except client.StudioError as e:
        print(f"STUDIO ERROR: {e}")
        raise SystemExit(1)  # no Sheet row: the story stays available for the next attempt

    _save(content_ws, headers, cid, kind, story, caption, alt, "Draft", f"studio-v1; {kind}", client.qc_summary(result, cid))
    print(f"{kind.upper()} OK via studio: {cid}")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("image", "carousel", "reel"):
        raise SystemExit("Usage: python src/generate/make_studio_post.py image|carousel|reel")
    main(sys.argv[1])
