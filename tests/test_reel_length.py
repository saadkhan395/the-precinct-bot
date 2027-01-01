import unittest

from studio import package


class ReelLength(unittest.TestCase):
    def test_reads_real_length(self):
        msg = ["REEL-x: With voice-over the reel is 72s but 60s was requested (tolerance 15%). Adjust the script or target_duration_s."]
        self.assertEqual(package.reel_seconds_from_rejection(msg), 72)
        self.assertEqual(package.reel_seconds_from_rejection(["With voice-over the reel is 71.6s but 60s was requested"]), 72)

    def test_other_reasons_are_not_retried(self):
        self.assertIsNone(package.reel_seconds_from_rejection(["blank_area: A blank area covers 59%"]))
        self.assertIsNone(package.reel_seconds_from_rejection([]))
        self.assertIsNone(package.reel_seconds_from_rejection(None))

    def test_too_long_is_not_retried(self):
        self.assertIsNone(package.reel_seconds_from_rejection(["With voice-over the reel is 95s but 60s was requested"]))


if __name__ == "__main__":
    unittest.main()
