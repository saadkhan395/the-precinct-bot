import unittest

from studio import photo

INFO = {
    "mime": "image/jpeg", "width": 3000, "height": 2000,
    "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Example.jpg",
    "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Example.jpg/1600px-Example.jpg",
    "extmetadata": {
        "LicenseShortName": {"value": "CC BY-SA 4.0"},
        "Artist": {"value": '<a href="//commons.wikimedia.org/wiki/User:Jane">Jane Doe</a>'},
        "Credit": {"value": "Own work"},
    },
}


def info(**over):
    i = {**INFO, "extmetadata": {**INFO["extmetadata"]}}
    for k, v in over.items():
        if k in ("LicenseShortName", "Artist", "Credit", "NonFree", "Restrictions"):
            i["extmetadata"][k] = {"value": v}
        else:
            i[k] = v
    return i


class Licence(unittest.TestCase):
    def test_allowed(self):
        for n in ("Public domain", "CC0", "CC BY 4.0", "CC BY-SA 3.0", "CC BY-SA 2.0", "PD-USGov", "Public domain (US government)"):
            self.assertTrue(photo.licence_ok(n), n)

    def test_refused(self):
        for n in ("", None, "Fair use", "CC BY-NC 4.0", "CC BY-ND 2.0", "CC BY-NC-SA 3.0", "All rights reserved", "Non-free media", "unknown", "GFDL", "Copyrighted free use"):
            self.assertIsNone(photo.licence_ok(n), n)


class AssetFromInfo(unittest.TestCase):
    def test_good_photo(self):
        a = photo.asset_from_info("Rishi Sunak", INFO)
        self.assertEqual(a["kind"], "photo")
        self.assertEqual(a["credit"], "Jane Doe / Wikimedia Commons")
        self.assertEqual(a["license"], "CC BY-SA 4.0")
        self.assertTrue(a["url"].startswith("https://upload.wikimedia.org/"))
        self.assertFalse(a["is_illustration"])

    def test_refusals(self):
        bad = [
            info(LicenseShortName="Fair use"), info(NonFree="True"), info(Restrictions="personality"),
            info(mime="image/svg+xml"), info(width=400), info(height=300),
            info(thumburl="https://evil.example.com/x.jpg", url="https://evil.example.com/x.jpg"),
            info(LicenseShortName="CC BY-NC 4.0"),
        ]
        for i in bad:
            self.assertIsNone(photo.asset_from_info("Rishi Sunak", i))
        self.assertIsNone(photo.asset_from_info("X", None))

    def test_missing_artist_still_credited(self):
        a = photo.asset_from_info("Iran", info(Artist="", Credit=""))
        self.assertEqual(a["credit"], "Wikimedia Commons contributor / Wikimedia Commons")


class FakeSession:
    def __init__(self, title, filename, file_info, boom=False):
        self.title, self.filename, self.file_info, self.boom, self.calls = title, filename, file_info, boom, []

    def get(self, url, params=None, headers=None, timeout=None):
        if self.boom:
            raise RuntimeError("network down")
        self.calls.append(params)
        assert "User-Agent" in headers and timeout
        outer = self

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                if params.get("generator") == "search":
                    return {"query": {"pages": [{"title": outer.title, "pageimage": outer.filename}]}}
                return {"query": {"pages": [{"imageinfo": [outer.file_info]}]}}
        return R()


class Find(unittest.TestCase):
    def test_entities(self):
        self.assertEqual(photo.entities("Rishi Sunak visits Iran after Senate vote")[0], "Rishi Sunak")

    def test_found(self):
        s = FakeSession("Rishi Sunak", "Rishi_Sunak.jpg", INFO)
        a = photo.find_photo("Rishi Sunak visits the new hospital", s)
        self.assertEqual(a["subject"], "Rishi Sunak")

    def test_unrelated_page_is_refused(self):
        s = FakeSession("Sunak (disambiguation)", "Other.jpg", INFO)
        self.assertIsNone(photo.find_photo("Rishi Sunak visits the new hospital", s))

    def test_network_error_gives_none(self):
        self.assertIsNone(photo.find_photo("Rishi Sunak visits the hospital", FakeSession("", "", {}, boom=True)))

    def test_unlicensed_gives_none(self):
        s = FakeSession("Rishi Sunak", "x.jpg", info(LicenseShortName="Fair use"))
        self.assertIsNone(photo.find_photo("Rishi Sunak visits the hospital", s))


class Caption(unittest.TestCase):
    def test_credit_goes_above_hashtags(self):
        asset = photo.asset_from_info("Rishi Sunak", INFO)
        out = photo.caption_with_credit("BODY line\n\nSources: AP\n\n#a #b", asset)
        self.assertTrue(out.endswith("\n\n#a #b"))
        self.assertIn("Photo: Jane Doe / Wikimedia Commons (CC BY-SA 4.0)", out)
        self.assertEqual(photo.caption_with_credit("x\n\n#a", None), "x\n\n#a")


if __name__ == "__main__":
    unittest.main()
