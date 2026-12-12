"""Retry rejected or 'Needs Fix' drafts by regenerating copy with QC feedback."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
import gspread

from generate.carousel_copy import write_carousel
from generate.make_image_post import connect, get_content_ws
from generate.story_text import get_story_text
from generate.groq_client import write_copy
from research.fetch_news import load_yaml

MAX_ATTEMPTS = 3
MAX_PER_RUN = 8  # Process 8 items at a time
RETRY_HEADERS = ["Retry Attempts", "Retry Last Attempt", "Retry Notes"]

def ensure_columns(ws):
    headers = ws.row_values(1)
    for name in RETRY_HEADERS:
        if name not in headers:
            headers.append(name)
            ws.update_cell(1, len(headers), name)
    return {name: headers.index(name) + 1 for name in headers}

def main():
    settings = load_yaml("config/settings.yaml") or {}
    feeds = (load_yaml("config/sources.yaml") or {}).get("feeds", [])
    
    sh = connect()
    ws = get_content_ws(sh)
    col = ensure_columns(ws)
    rows = ws.get_all_records()
    
    try:
        research = sh.worksheet("Research").get_all_records()
    except gspread.WorksheetNotFound:
        raise RuntimeError("Research worksheet is missing.")

    research_by_id = {str(r.get("Cluster ID", "")).strip(): r for r in research}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    processed = 0

    for sheet_row, row in enumerate(rows, start=2):
        status = str(row.get("Status", "")).strip()
        
        # TARGET BOTH 'Needs Fix' AND 'Rejected'
        if status not in ["Needs Fix", "Rejected"]:
            continue
            
        if processed >= MAX_PER_RUN:
            break

        try:
            attempts = int(row.get("Retry Attempts") or 0)
        except (TypeError, ValueError):
            attempts = 0
            
        if attempts >= MAX_ATTEMPTS:
            ws.update_cell(sheet_row, col["Retry Notes"], "Max retries reached. Manual review required.")
            continue

        cid = str(row.get("Content ID", "")).strip()
        cluster_id = cid.split("-", 1)[1] if "-" in cid else ""
        story = research_by_id.get(cluster_id)
        
        if not story or str(story.get("Status", "")).strip() != "Verified":
            ws.update_cell(sheet_row, col["Retry Notes"], "No matching Verified Research row.")
            continue

        # Get the exact error message from QC
        error_msg = str(row.get("Error Message", "")).strip()
        if not error_msg:
            error_msg = "Failed QC check. Improve factual accuracy and readability."

        source_text = get_story_text(str(row.get("Source URL", "")), feeds)
        if len(source_text.strip()) < 80:
            ws.update_cell(sheet_row, col["Retry Notes"], "Insufficient source text.")
            continue

        # Pass the QC Error directly to the AI
        feedback = f"Your previous draft failed QC. Fix this: {error_msg}. Use ONLY facts from the source text."
        kind = str(row.get("Content Type", "")).strip().lower()
        outlets = str(row.get("Source", "") or story.get("Outlets", ""))
        headline = str(row.get("Topic", "") or story.get("Headline", ""))

        print(f"Retrying {cid} (Attempt {attempts + 1}/{MAX_ATTEMPTS})...")

        try:
            if kind == "image":
                copy = write_copy(headline + "\nQC feedback: " + feedback, outlets)
                caption = f"📌 {copy['category'].upper()}\n\n{copy['caption']}\n\n💡 Why it matters:\n{copy['why_it_matters']}\n\n{copy['cta']}\n\nSources: {outlets}\n\n" + " ".join(copy["hashtags"])
                alt = f"{copy['category']} graphic from The Daily Precinct. Headline: {copy['headline']}. Why it matters: {copy['why_it_matters']}. Reported by {outlets}."
            elif kind in ["carousel", "reel"]:
                copy = write_carousel(headline + "\nQC feedback: " + feedback, outlets, source_text)
                caption = f"📌 {copy['category'].upper()}\n\n{copy['caption']}\n\n💡 Why it matters:\n{copy['why_it_matters']}\n\n{copy['cta']}\n\nSources: {outlets}\n\n" + " ".join(copy["hashtags"])
                if kind == "carousel":
                    alt_parts = [f"Slide 1: {copy['cover_headline']}"]
                    for i, slide in enumerate(copy["slides"], start=2):
                        alt_parts.append(f"Slide {i}: {slide['title']}. " + " ".join(slide["points"]))
                    alt = " | ".join(alt_parts)
                else:
                    alt = f"Vertical video. {copy['cover_headline']}."
            else:
                continue

            # Update the sheet with the fixed copy and reset to Draft
            headers = ws.row_values(1)
            if "Caption" in headers: ws.update_cell(sheet_row, headers.index("Caption") + 1, caption)
            if "Alt Text" in headers: ws.update_cell(sheet_row, headers.index("Alt Text") + 1, alt)
            if "Status" in headers: ws.update_cell(sheet_row, headers.index("Status") + 1, "Draft")
            if "Validation Result" in headers: ws.update_cell(sheet_row, headers.index("Validation Result") + 1, "Retry pending QC")
            
            ws.update_cell(sheet_row, col["Retry Attempts"], attempts + 1)
            ws.update_cell(sheet_row, col["Retry Last Attempt"], now)
            ws.update_cell(sheet_row, col["Retry Notes"], "Regenerated copy based on QC feedback. Queued for QC.")
            processed += 1
            
        except Exception as e:
            print(f"Failed to regenerate {cid}: {e}")
            ws.update_cell(sheet_row, col["Retry Notes"], f"AI Error: {str(e)[:100]}")

    print(f"Automatic retry finished. Regenerated {processed} item(s).")

if __name__ == "__main__":
    main()
