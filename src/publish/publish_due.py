from __future__ import annotations
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import gspread

from publish import facebook, instagram

MAX_PER_RUN = 5
MAX_PUBLISH_ATTEMPTS = 3
CONTENT_HEADERS = [
    "Content ID", "Content Type", "Topic", "Source", "Source URL", 
    "Source Publication Date", "Research Date", "Creation Date", "Status", 
    "Scheduled Time", "Published Time", "Facebook Post ID", "Instagram Media ID", 
    "Caption", "Alt Text", "Creative Format", "Competitor Inspiration Category", 
    "Validation Result", "Error Message", "Publish Attempts"
]

def connect():
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    gc = gspread.service_account_from_dict(info)
    return gc.open_by_key(os.environ["GOOGLE_SHEET_ID"])

def get_content_ws(sh):
    try:
        ws = sh.worksheet("Content")
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title="Content", rows=1000, cols=len(CONTENT_HEADERS))
    if not ws.row_values(1):
        ws.append_row(CONTENT_HEADERS)
    return ws

def _get(value, default=""):
    if value is None: return default
    return str(value).strip()

def _parse_time(raw: str):
    raw = raw.strip()
    if not raw: return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt

def _media_paths(content_id: str, content_type: str):
    root = Path(__file__).resolve().parents[2]
    if content_type == "image":
        p = root / "output/images" / f"{content_id}.jpg"
        return [p] if p.is_file() else []
    if content_type == "carousel":
        folder = root / "output/carousels" / content_id
        if not folder.is_dir(): return []
        return sorted([p for p in folder.glob("slide-*.jpg")], key=lambda p: int(p.stem.split("-")[1]))
    if content_type == "reel":
        p = root / "output/reels" / f"{content_id}.mp4"
        return [p] if p.is_file() else []
    return []

def _relative(path: Path) -> str:
    root = Path(__file__).resolve().parents[2]
    return str(path.relative_to(root)).replace("\\", "/")

def _set_cell(ws, col, sheet_row, name, value):
    if name in col:
        ws.update_cell(sheet_row, col[name], value)

def main():
    sh = connect()
    content_ws = get_content_ws(sh)
    headers = content_ws.row_values(1)
    
    # Add Publish Attempts column if missing
    if "Publish Attempts" not in headers:
        headers.append("Publish Attempts")
        content_ws.update_cell(1, len(headers), "Publish Attempts")
        
    col = {h: i + 1 for i, h in enumerate(headers)}
    rows = content_ws.get_all_records()

    now = datetime.now(timezone.utc)
    due = []
    for idx, row in enumerate(rows, start=2):
        if _get(row.get("Status")) != "Scheduled":
            continue
        when = _parse_time(_get(row.get("Scheduled Time")))
        if when is None or when > now:
            continue
        fb_id = _get(row.get("Facebook Post ID"))
        ig_id = _get(row.get("Instagram Media ID"))
        if fb_id and ig_id:
            _set_cell(content_ws, col, idx, "Status", "Published")
            continue
            
        attempts = int(row.get("Publish Attempts") or 0)
        if attempts >= MAX_PUBLISH_ATTEMPTS:
            _set_cell(content_ws, col, idx, "Status", "Needs Fix")
            _set_cell(content_ws, col, idx, "Error Message", f"Failed after {MAX_PUBLISH_ATTEMPTS} publish attempts.")
            continue
            
        due.append((idx, row, fb_id, ig_id, attempts))

    if not due:
        print("No due content to publish.")
        return

    print(f"Found {len(due)} due item(s).")
    published = 0
    
    for sheet_row, row, existing_fb, existing_ig, attempts in due[:MAX_PER_RUN]:
        cid = _get(row.get("Content ID"))
        ctype = _get(row.get("Content Type"))
        caption = _get(row.get("Caption"))
        
        try:
            paths = _media_paths(cid, ctype)
            if not paths:
                print(f"SKIP: media missing for {cid}")
                _set_cell(content_ws, col, sheet_row, "Status", "Needs Fix")
                _set_cell(content_ws, col, sheet_row, "Error Message", "Media missing at publish time.")
                continue

            fb_result = existing_fb
            ig_result = existing_ig
            error_log = []

            if not existing_fb:
                try:
                    if ctype == "image": fb_result = facebook.publish_image(paths[0], caption)
                    elif ctype == "carousel": fb_result = facebook.publish_carousel(paths, caption)
                    elif ctype == "reel": fb_result = facebook.publish_reel(paths[0], caption)
                    print(f"Facebook OK: {fb_result}")
                except Exception as e:
                    print(f"Facebook FAILED: {e}")
                    error_log.append(f"FB Error: {str(e)[:150]}")

            if not existing_ig:
                try:
                    urls = [instagram.media_url(_relative(p)) for p in paths]
                    if ctype == "image": ig_result = instagram.publish_image(urls[0], caption)
                    elif ctype == "carousel": ig_result = instagram.publish_carousel(urls, caption)
                    elif ctype == "reel": ig_result = instagram.publish_reel(urls[0], caption)
                    print(f"Instagram OK: {ig_result}")
                except Exception as e:
                    print(f"Instagram FAILED: {e}")
                    error_log.append(f"IG Error: {str(e)[:150]}")

            # Update Attempts
            _set_cell(content_ws, col, sheet_row, "Publish Attempts", attempts + 1)

            if fb_result and ig_result:
                _set_cell(content_ws, col, sheet_row, "Status", "Published")
                _set_cell(content_ws, col, sheet_row, "Published Time", now.isoformat(timespec="seconds"))
                _set_cell(content_ws, col, sheet_row, "Error Message", "")
                published += 1
                print(f"PUBLISHED: {cid}")
            else:
                print(f"PARTIAL: {cid}")
                # Write the exact error to the sheet
                _set_cell(content_ws, col, sheet_row, "Error Message", " | ".join(error_log))
                
        except Exception as e:
            print(f"CRITICAL ERROR processing {cid}: {e}")

    print(f"\nDONE. Fully published: {published}")

if __name__ == "__main__":
    main()
