import unittest

from helpers import load

sc = load("cp_test_scoring", "scoring.py")


class Scoring(unittest.TestCase):
    def test_clear_winner(self):
        r = sc.score_variants({"hookA": {"views": 1000, "avg_watch": 8000, "comments": 20},
                               "hookB": {"views": 500, "avg_watch": 4000, "comments": 10},
                               "hookC": {"views": 400, "avg_watch": 3000, "comments": 5}})
        self.assertEqual(r["winner"], "hookA")
        self.assertEqual(r["runner_up"], "hookB")
        self.assertEqual(r["scores"]["hookA"], 1.0)
        self.assertEqual(r["scores"]["hookB"], 0.5)
        self.assertAlmostEqual(r["lead"], 1.0)
        self.assertIn("hookA wins", r["verdict"])

    def test_lead_below_threshold_is_no_clear_winner(self):
        r = sc.score_variants({"hookA": {"views": 1000, "avg_watch": 5000, "comments": 10},
                               "hookB": {"views": 900, "avg_watch": 4500, "comments": 9}})
        self.assertIsNone(r["winner"])
        self.assertTrue(r["verdict"].startswith("no clear winner"))

    def test_exactly_thirty_percent_wins(self):
        r = sc.score_variants({"a": {"views": 130}, "b": {"views": 100}}, weights={"views": 1, "avg_watch": 0, "comments": 0})
        self.assertEqual(r["winner"], "a")

    def test_just_under_thirty_percent_does_not(self):
        r = sc.score_variants({"a": {"views": 129}, "b": {"views": 100}}, weights={"views": 1, "avg_watch": 0, "comments": 0})
        self.assertIsNone(r["winner"])

    def test_weights_change_the_winner(self):
        v = {"a": {"views": 1000, "avg_watch": 2000, "comments": 1}, "b": {"views": 400, "avg_watch": 9000, "comments": 1}}
        self.assertEqual(sc.score_variants(v, {"views": 3, "avg_watch": 1, "comments": 0})["ranking"][0], "a")
        self.assertEqual(sc.score_variants(v, {"views": 1, "avg_watch": 3, "comments": 0})["ranking"][0], "b")

    def test_lead_is_configurable(self):
        v = {"a": {"views": 110}, "b": {"views": 100}}
        w = {"views": 1, "avg_watch": 0, "comments": 0}
        self.assertIsNone(sc.score_variants(v, w)["winner"])
        self.assertEqual(sc.score_variants(v, w, lead=0.05)["winner"], "a")

    def test_missing_and_bad_values_count_as_zero(self):
        r = sc.score_variants({"a": {"views": 100, "avg_watch": None}, "b": {"views": float("nan"), "comments": -3}})
        self.assertEqual(r["scores"]["b"], 0.0)
        self.assertEqual(r["winner"], "a")

    def test_single_variant_and_no_data(self):
        self.assertEqual(sc.score_variants({"a": {"views": 5}})["verdict"], "not enough variants to compare")
        r = sc.score_variants({"a": {}, "b": {}})
        self.assertIsNone(r["winner"])
        self.assertEqual(r["verdict"], "no data yet")

    def test_tie_is_no_clear_winner_and_ranking_is_stable(self):
        r = sc.score_variants({"hookB": {"views": 10}, "hookA": {"views": 10}})
        self.assertIsNone(r["winner"])
        self.assertEqual(r["ranking"], ["hookA", "hookB"])

    def test_bad_weights(self):
        with self.assertRaises(ValueError):
            sc.score_variants({"a": {}}, {"views": 0, "avg_watch": 0, "comments": 0})
        with self.assertRaises(ValueError):
            sc.score_variants({"a": {}}, {"views": -1})
        with self.assertRaises(ValueError):
            sc.parse_weights("likes=2")
        self.assertEqual(sc.parse_weights("views=2, comments=0.5"), {"views": 2.0, "avg_watch": 1.0, "comments": 0.5})

    def test_inputs_from_snapshot(self):
        self.assertEqual(sc.inputs_from_snapshot({"views": 5, "ig_reels_avg_watch_time": 3000, "comments": 2, "reach": 9}),
                         {"views": 5, "avg_watch": 3000, "comments": 2})


if __name__ == "__main__":
    unittest.main()
