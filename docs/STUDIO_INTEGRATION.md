# Studio integration (Stage 10)

The Daily Precinct Creative Studio is a separate private repo (`saadk208/daily-precinct-studio`) that draws and quality-checks
images, carousels and Reels. This bot still finds the story, writes the copy, saves the Sheet row and publishes. The studio
never publishes and never sees any Facebook / Instagram / Meta, Groq, Google or Unsplash secret.

## Switched OFF by default
Nothing changes for the existing workflows. The new code only runs from the new workflow **Make Post via Studio**
(manual: Actions -> Make Post via Studio -> Run workflow -> choose image / carousel / reel). It needs `STUDIO_RENDER_ENABLED=1`
(set inside that workflow only).

## How one post is made
1. Same story selection and same Groq copy as `make_image_post.py` / `make_carousel_post.py` / `make_reel_post.py`.
2. `src/studio/package.py` turns the story and copy into a Content Package (no photos are sent: the bot has no licence/credit data for them, and the studio refuses unlicensed photos, so the studio draws its typographic design).
3. `src/studio/client.py` starts the studio's render workflow with the token `STUDIO_DISPATCH_TOKEN`, waits (the run is found by its name `render <story_id> v<version>`), downloads the delivery artifact, and verifies it: no unsafe file names, only .jpg/.mp4/.srt/.json, size and SHA-256 must match the studio's `result.json`, and files must really be JPEG/MP4.
4. Only if the studio says `completed` and `publishable: true` the files are written to `output/images/<id>.jpg`, `output/carousels/<id>/slide-N.jpg` or `output/reels/<id>.mp4` (exactly where `publish_due.py` looks).
5. The Sheet row is saved as `Draft` with `Validation Result = studio: passed (...)`; the normal QC and publish workflows continue as before.
6. If the studio rejects the content (for example a banned phrase), nothing is written to `output/` and the row is saved as `Rejected` with the reasons. If the studio is unreachable, no row is written and the story stays available for the next try.

## Security
- One new secret only: `STUDIO_DISPATCH_TOKEN` (fine-grained GitHub token, studio repo only, Actions read/write). Expires: set a reminder to renew it.
- The studio repo address is a constant in `client.py`, not an environment variable, so the token cannot be pointed elsewhere.
- The new workflow gets only: GROQ_API_KEY, GOOGLE_SHEET_ID, GOOGLE_SERVICE_ACCOUNT_JSON, STUDIO_DISPATCH_TOKEN. No Meta tokens.
- Tests (`tests/test_studio.py`, no network): `PYTHONPATH=src python -m unittest discover -s tests -v`.

## Known limits
- Photos: none are sent yet. Add them later only with a licence/credit source (the studio rejects photos without them).
- The studio's banned-phrase list is separate from `config/qc_rules.yaml`; keep them in step.
- Studio files are kept 14 days on GitHub; the bot copies them at once.
- Reels take about 8 to 12 minutes (the real voice is installed in the studio run).
