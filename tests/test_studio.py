"""Tests for the studio integration (no network, no secrets). Run:  PYTHONPATH=src python -m unittest discover -s tests -v"""
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from studio import client, package

STORY = {
    "Cluster ID": "a1b2c3d4e5f6", "Headline": "Senate panel advances infrastructure bill",
    "Outlets": "Reuters, AP", "Source URLs": "Reuters: https://example.com/a\nAP: https://example.com/b",
    "Earliest Published (UTC)": "2026-12-30T08:00:00", "Research Timestamp (UTC)": "2026-12-30T09:00:00",
}
IMG_COPY = {
    "headline": "Senate panel advances infrastructure bill", "category": "Policy Explainer", "hook": "Big vote",
    "caption": "A Senate committee advanced a funding bill by a 14-9 vote.", "why_it_matters": "It could fund repairs nationwide.",
    "cta": "Follow for verified updates.", "hashtags": ["#USPolitics", "DailyPrecinct", "bad tag"],
}


class PackageTests(unittest.TestCase):
    def test_image_package_shape(self):
        p = package.image_package(STORY, IMG_COPY, "cap " * 10, "Alt text long enough for the studio", 1)
        self.assertEqual(p["story_id"], "a1b2c3d4e5f6")
        self.assertEqual(p["formats"], ["image"])
        self.assertEqual(p["story"]["outlets"], ["Reuters", "AP"])
        self.assertEqual(p["story"]["source_urls"], ["https://example.com/a", "https://example.com/b"])
        self.assertEqual(p["story"]["source_published_utc"], "2026-12-30T08:00:00Z")
        self.assertEqual(p["copy"]["hashtags"], ["#USPolitics", "#DailyPrecinct"])  # malformed tag dropped
        self.assertNotIn("assets", p)  # no photos without licence data
        self.assertNotIn("Meta", json.dumps(p))

    def test_category_mapping(self):
        self.assertEqual(package.map_category("Conflict"), "international_conflict")
        self.assertEqual(package.map_category("Policy Explainer"), "political_controversy")
        self.assertEqual(package.map_category("Breaking News"), "breaking_news")
        self.assertEqual(package.map_category("Something New"), "breaking_news")  # unknown wording -> safe default
        self.assertEqual(package.map_category("Economy"), "economy")
        self.assertEqual(package.map_category(""), "breaking_news")

    def test_no_sources_is_refused(self):
        bad = dict(STORY, **{"Source URLs": "Reuters: http://insecure.example/a"})
        with self.assertRaises(package.PackageError):
            package.image_package(bad, IMG_COPY, "c" * 30, "a" * 30)

    def test_carousel_and_reel_scenes(self):
        car = {"hook": "A big vote happened.", "cover_headline": "Senate panel advances bill", "category": "Controversy",
               "caption": "Caption text here.", "why_it_matters": "Because.", "cta": "Follow us.", "hashtags": ["#a1"],
               "slides": [{"title": "T", "points": ["One.", "Two."]}, {"title": "U", "points": ["Three."]}, {"title": "V", "points": ["Four."]}]}
        p = package.carousel_package(STORY, car, "c" * 30, "a" * 30)
        self.assertEqual([s["role"] for s in p["script"]["scenes"]], ["hook", "main", "details", "impact", "cta"])
        self.assertEqual(p["script"]["scenes"][1]["text"], "One. Two.")
        reel = {k: f"text {i}" for i, k in enumerate(["scene_1_hook", "scene_2_context", "scene_3_main", "scene_4_details", "scene_5_impact", "scene_6_next", "scene_7_cta"])}
        reel.update(category="Economy", caption="Two short sentences here.", why_it_matters="Why.", hashtags=["#x1"])
        r = package.reel_package(STORY, reel, "c" * 30, "a" * 30)
        self.assertEqual([s["role"] for s in r["script"]["scenes"]], ["hook", "context", "main", "details", "impact", "next", "cta"])
        self.assertEqual(r["story"]["category"], "economy")


def make_zip(story_id="a1b2c3d4e5f6", version=1, state="completed", publishable=True, tamper=False, extra=None):
    jpg = b"\xff\xd8\xff" + b"x" * 100
    key = f"{story_id}/v{version}/IMG-{story_id}/IMG-{story_id}-4x5.jpg"
    result = {
        "story_id": story_id, "version": version, "state": state, "publishable": publishable, "publish_blockers": [] if publishable else ["robotic test voice"],
        "reasons": ["IMG: content_banned_phrases: banned phrase(s) found: x"] if state == "rejected" else [],
        "assets": [] if state != "completed" else [{"type": "image", "content_id": f"IMG-{story_id}", "key": key, "bytes": len(jpg), "sha256": hashlib.sha256(jpg).hexdigest(), "ratio": "4:5"}],
        "qc": [{"content_id": f"IMG-{story_id} 4:5", "errors": 0, "warnings": 1, "retries": 0}],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"delivery/{story_id}/v{version}/result.json", json.dumps(result))
        if state == "completed":
            z.writestr("delivery/" + key, jpg + (b"!" if tamper else b""))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


class DeliveryTests(unittest.TestCase):
    def verify(self, blob, sid="a1b2c3d4e5f6"):
        return client.verify_delivery(client.unpack(blob), sid, 1)

    def test_good_delivery_is_installed_where_publish_due_looks(self):
        res = self.verify(make_zip())
        with tempfile.TemporaryDirectory() as d:
            paths = client.install(res, "image", "IMG-a1b2c3d4e5f6", Path(d))
            self.assertEqual(paths[0], Path(d) / "output/images/IMG-a1b2c3d4e5f6.jpg")
            self.assertTrue(paths[0].read_bytes().startswith(b"\xff\xd8\xff"))
        self.assertIn("passed", client.qc_summary(res, "IMG-a1b2c3d4e5f6"))

    def test_rejected_result_raises_with_reasons_and_installs_nothing(self):
        with self.assertRaises(client.StudioRejected) as cm:
            self.verify(make_zip(state="rejected"))
        self.assertIn("banned phrase", str(cm.exception))

    def test_not_publishable_is_refused(self):
        with self.assertRaises(client.StudioNotPublishable):
            self.verify(make_zip(publishable=False))

    def test_tampered_file_is_refused(self):
        with self.assertRaisesRegex(client.StudioError, "checksum"):
            self.verify(make_zip(tamper=True))

    def test_wrong_story_is_refused(self):
        with self.assertRaises(client.StudioError):
            client.verify_delivery(client.unpack(make_zip()), "zzzzzzzzzzzz", 1)

    def test_zip_slip_and_odd_files_are_refused(self):
        for name in ("../evil.json", "/abs.json", "a/../../b.json", "x\\y.json", "run.sh", "evil.py", "a.JPG.exe"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr(name, b"x")
            with self.assertRaises(client.StudioError, msg=name):
                client.unpack(buf.getvalue())

    def test_fake_jpeg_is_refused(self):
        # right checksum, wrong content: a file that is not really a JPEG
        data = b"<html>not an image</html>"
        key = "a1b2c3d4e5f6/v1/IMG-a1b2c3d4e5f6/IMG-a1b2c3d4e5f6-4x5.jpg"
        result = {"story_id": "a1b2c3d4e5f6", "version": 1, "state": "completed", "publishable": True,
                  "assets": [{"type": "image", "content_id": "IMG-a1b2c3d4e5f6", "key": key, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("delivery/a1b2c3d4e5f6/v1/result.json", json.dumps(result))
            z.writestr("delivery/" + key, data)
        with self.assertRaisesRegex(client.StudioError, "does not look like"):
            self.verify(buf.getvalue())

    def test_carousel_needs_complete_slides(self):
        res = {"_files": {f"k{i}": ({"content_id": "CAR-x", "type": "carousel_slide", "index": i}, b"d") for i in (1, 2, 4)}}
        with tempfile.TemporaryDirectory() as d, self.assertRaises(client.StudioError):
            client.install(res, "carousel", "CAR-x", Path(d))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"STUDIO_DISPATCH_TOKEN": "ghp_SECRETVALUE"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_token_is_required_and_never_in_errors(self):
        with mock.patch.dict(os.environ, {"STUDIO_DISPATCH_TOKEN": ""}), self.assertRaisesRegex(client.StudioError, "not set"):
            client.dispatch({"story_id": "abcd", "version": 1})
        r = mock.Mock(status_code=403, text="forbidden")
        with mock.patch("studio.client.requests.post", return_value=r), self.assertRaises(client.StudioError) as cm:
            client.dispatch({"story_id": "abcd", "version": 1})
        self.assertNotIn("SECRETVALUE", str(cm.exception))

    def test_dispatch_goes_only_to_the_studio_repo_on_github(self):
        r = mock.Mock(status_code=204)
        with mock.patch("studio.client.requests.post", return_value=r) as post:
            client.dispatch({"story_id": "abcd1234", "version": 2})
        url = post.call_args.args[0]
        self.assertTrue(url.startswith("https://api.github.com/repos/saadk208/daily-precinct-studio/actions/workflows/render.yml/"))
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["inputs"]["story_id"], "abcd1234")
        self.assertEqual(body["inputs"]["version"], "2")

    def test_studio_repo_cannot_be_redirected_by_environment(self):
        with mock.patch.dict(os.environ, {"STUDIO_REPO": "evil/repo", "GITHUB_REPOSITORY": "evil/repo"}):
            self.assertEqual(client.STUDIO_REPO, "saadk208/daily-precinct-studio")

    def test_oversize_package_is_refused_before_sending(self):
        with mock.patch("studio.client.requests.post") as post, self.assertRaisesRegex(client.StudioError, "limit"):
            client.dispatch({"story_id": "abcd1234", "version": 1, "x": "y" * 70000})
        post.assert_not_called()

    def test_find_run_matches_name_and_time(self):
        now = datetime.now(timezone.utc)
        runs = {"workflow_runs": [
            {"id": 1, "display_title": "render abcd1234 v1", "created_at": (now.replace(year=now.year - 1)).isoformat().replace("+00:00", "Z")},
            {"id": 2, "display_title": "render other v1", "created_at": now.isoformat().replace("+00:00", "Z")},
            {"id": 3, "display_title": "render abcd1234 v1", "created_at": now.isoformat().replace("+00:00", "Z")},
        ]}
        r = mock.Mock(ok=True)
        r.json.return_value = runs
        with mock.patch("studio.client.requests.get", return_value=r):
            self.assertEqual(client.find_run("abcd1234", 1, now.replace(microsecond=0), sleep=lambda s: None), 3)

    def test_find_run_gives_up(self):
        r = mock.Mock(ok=True)
        r.json.return_value = {"workflow_runs": []}
        with mock.patch("studio.client.requests.get", return_value=r), self.assertRaisesRegex(client.StudioError, "did not appear"):
            client.find_run("abcd1234", 1, datetime.now(timezone.utc), wait_s=0, sleep=lambda s: None)

    def test_wait_times_out(self):
        r = mock.Mock(ok=True)
        r.json.return_value = {"status": "in_progress"}
        with mock.patch("studio.client.requests.get", return_value=r), self.assertRaisesRegex(client.StudioError, "did not finish"):
            client.wait_for_completion(5, 0, sleep=lambda s: None)


class RenderFlowTests(unittest.TestCase):
    def test_full_round_trip_with_mocked_github(self):
        sid = "a1b2c3d4e5f6"
        blob = make_zip(sid)
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict(os.environ, {"STUDIO_DISPATCH_TOKEN": "t"}), \
             mock.patch("studio.client.dispatch", return_value=datetime.now(timezone.utc)), \
             mock.patch("studio.client.find_run", return_value=99), \
             mock.patch("studio.client.wait_for_completion", return_value="success"), \
             mock.patch("studio.client.download_artifact", return_value=blob):
            result = client.render({"story_id": sid, "version": 1}, "image", f"IMG-{sid}", Path(d))
            self.assertTrue((Path(d) / f"output/images/IMG-{sid}.jpg").is_file())
            self.assertEqual(result["state"], "completed")

    def test_missing_artifact_is_an_error_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch("studio.client.dispatch", return_value=datetime.now(timezone.utc)), \
             mock.patch("studio.client.find_run", return_value=99), \
             mock.patch("studio.client.wait_for_completion", return_value="failure"), \
             mock.patch("studio.client.download_artifact", return_value=b""):
            with self.assertRaisesRegex(client.StudioError, "without delivering files"):
                client.render({"story_id": "abcd1234", "version": 1}, "image", "IMG-abcd1234", Path(d))
            self.assertEqual(list(Path(d).rglob("*.jpg")), [])


if __name__ == "__main__":
    unittest.main()
