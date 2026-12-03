import json
import unittest

from helpers import FakeExecutor, fresh_store, load
from test_publish import CAP, PAST, approved, pub

REEL = ["https://x/reel.mp4"]


def wire(s, ex, **kw):
    s.PUBLISHERS["instagram"] = pub.InstagramPublisher(pub.Executor(ex.dispatch), sleep=lambda _: None,
                                                       allow_trial=True, **kw)


def creates(ex):
    return [p["input"] for path, p in ex.calls if path.endswith("createContainer")]


class TrialReels(unittest.TestCase):
    def test_forwarded_and_rejected_at_creation_then_published_as_trial(self):
        s = fresh_store()
        ex = FakeExecutor(trial_mode="reject_create")
        wire(s, ex)
        p = approved(s, media=REEL, trial="manual", options={"share_to_feed": True})
        [r] = s.publish_due(now=PAST)
        self.assertEqual(r["result"], "published", r)
        real = creates(ex)[-1]
        self.assertEqual(real["trial_params"], {"graduation_strategy": "MANUAL"})
        self.assertEqual(real["mediaType"], "REELS")
        self.assertNotIn("shareToFeed", real)  # trial reels don't take share_to_feed
        self.assertEqual(ex.paths().count("publishing.publish"), 1)
        self.assertTrue(any("reached Instagram" in e["detail"] for e in s.get_post(p["id"])["events"]))

    def test_auto_graduate_uses_ss_performance(self):
        s = fresh_store()
        ex = FakeExecutor()
        wire(s, ex)
        approved(s, media=REEL, trial="auto")
        s.publish_due(now=PAST)
        self.assertEqual(creates(ex)[-1]["trial_params"], {"graduation_strategy": "SS_PERFORMANCE"})

    def test_forwarded_and_rejected_while_processing(self):
        s = fresh_store()
        ex = FakeExecutor(trial_mode="reject_status")
        wire(s, ex)
        approved(s, media=REEL, trial="manual")
        [r] = s.publish_due(now=PAST)
        self.assertEqual(r["result"], "published", r)
        self.assertIn("trial_params", creates(ex)[-1])

    def test_camelcase_spelling_found_when_snake_case_is_dropped(self):
        s = fresh_store()
        ex = FakeExecutor(trial_key="trialParams")
        wire(s, ex)
        approved(s, media=REEL, trial="manual")
        [r] = s.publish_due(now=PAST)
        self.assertEqual(r["result"], "published", r)
        self.assertEqual(creates(ex)[-1]["trialParams"], {"graduationStrategy": "MANUAL"})

    def test_dropped_setting_blocks_and_never_publishes(self):
        s = fresh_store()
        ex = FakeExecutor(trial_mode="drop")
        wire(s, ex)
        p = approved(s, media=REEL, trial="manual")
        [r] = s.publish_due(now=PAST)
        self.assertEqual(r["result"], "blocked")
        self.assertIn("would reach followers", r["reason"])
        self.assertNotIn("publishing.publish", ex.paths())
        self.assertFalse(any("graduation_strategy" in json.dumps(c) and "MANUAL" in json.dumps(c) for c in creates(ex)))
        self.assertEqual(s.get_post(p["id"])["status"], "approved")

    def test_unrelated_error_is_inconclusive_and_blocks(self):
        s = fresh_store()
        ex = FakeExecutor(trial_mode="unrelated")
        wire(s, ex)
        approved(s, media=REEL, trial="manual")
        [r] = s.publish_due(now=PAST)
        self.assertEqual(r["result"], "blocked")
        self.assertNotIn("publishing.publish", ex.paths())

    def test_trial_check_builds_container_and_never_publishes(self):
        ex = FakeExecutor()
        p = pub.InstagramPublisher(pub.Executor(ex.dispatch), sleep=lambda _: None)  # works with the env gate OFF
        out = p.trial_check("personal", "https://x/test.mp4", "auto")
        self.assertEqual(out["forwarded_as"], "trial_params")
        self.assertFalse(out["published"])
        self.assertEqual(creates(ex)[-1]["trial_params"], {"graduation_strategy": "SS_PERFORMANCE"})
        self.assertNotIn("publishing.publish", ex.paths())

    def test_trial_check_reports_dropped(self):
        ex = FakeExecutor(trial_mode="drop")
        p = pub.InstagramPublisher(pub.Executor(ex.dispatch), sleep=lambda _: None)
        with self.assertRaises(pub.TrialUnconfirmed):
            p.trial_check("personal", "https://x/test.mp4")
        self.assertNotIn("publishing.publish", ex.paths())

    def test_trial_rules_in_the_store(self):
        s = fresh_store()
        p = s.create_post("instagram", CAP, ["https://x/a.png", "https://x/b.png"], PAST, account="business", trial="manual")
        with self.assertRaisesRegex(s.PipelineError, "one video"):
            s.submit(p["id"])
        with self.assertRaises(s.PipelineError):
            s.create_post("instagram", CAP, REEL, PAST, account="business", trial="yes")
        with self.assertRaises(s.PipelineError):
            s.create_post("linkedin", CAP, [], PAST, trial="manual")

    def test_changing_trial_resets_approval_but_variant_does_not(self):
        s = fresh_store()
        p = approved(s, media=REEL, trial="manual", variant="hookA", reel_id="r1")
        q = s.update_post(p["id"], variant="hookB", reel_id="r2")
        self.assertEqual(q["status"], "approved")
        self.assertTrue(q["approval_valid"])
        q = s.update_post(p["id"], trial="auto")
        self.assertEqual(q["status"], "draft")

    def test_variant_and_reel_id_editable_after_publishing(self):
        s = fresh_store()
        ex = FakeExecutor()
        wire(s, ex)
        p = approved(s, media=REEL)
        s.publish_due(now=PAST)
        q = s.update_post(p["id"], variant="hookC", reel_id="r9")
        self.assertEqual((q["status"], q["variant"], q["reel_id"]), ("published", "hookC", "r9"))
        with self.assertRaises(s.PipelineError):
            s.update_post(p["id"], caption="changed after publishing")


REEL_INSIGHTS = {"views": 1200, "reach": 900, "likes": 80, "comments": 12, "shares": 5, "saved": 7,
                 "total_interactions": 104, "ig_reels_avg_watch_time": 6400, "ig_reels_video_view_total_time": 7680000,
                 "reels_skip_rate": 41.5}


class Insights(unittest.TestCase):
    def published(self, s, ex, **kw):
        wire(s, ex)
        p = approved(s, **kw)
        s.publish_due(now=PAST)
        return s.get_post(p["id"])

    def test_reel_snapshot_stored_with_media_id(self):
        s = fresh_store()
        ex = FakeExecutor(insights=REEL_INSIGHTS)
        p = self.published(s, ex, media=REEL)
        self.assertEqual(p["external_id"], "m1")
        [r] = s.refresh_insights(s.PUBLISHERS["instagram"].insights, post_id=p["id"], now="2026-12-06T00:00:00+00:00")
        self.assertEqual(r["result"], "saved")
        self.assertEqual(r["metrics"], REEL_INSIGHTS)
        self.assertEqual(r["errors"], {})
        call = [c for path, c in ex.calls if path.endswith("media.insights")][0]
        self.assertEqual(call["input"]["mediaId"], "m1")
        self.assertIn("ig_reels_avg_watch_time", call["input"]["metric"])

    def test_feed_posts_ask_only_feed_metrics(self):
        s = fresh_store()
        ex = FakeExecutor(insights=REEL_INSIGHTS)
        p = self.published(s, ex)
        s.refresh_insights(s.PUBLISHERS["instagram"].insights, post_id=p["id"])
        call = [c for path, c in ex.calls if path.endswith("media.insights")][0]
        self.assertNotIn("ig_reels", call["input"]["metric"])

    def test_one_unsupported_metric_falls_back_per_metric(self):
        s = fresh_store()
        ex = FakeExecutor(insights=REEL_INSIGHTS, bad_metrics={"reels_skip_rate"})
        p = self.published(s, ex, media=REEL)
        [r] = s.refresh_insights(s.PUBLISHERS["instagram"].insights, post_id=p["id"])
        self.assertEqual(r["metrics"]["views"], 1200)
        self.assertNotIn("reels_skip_rate", r["metrics"])
        self.assertIn("reels_skip_rate", r["errors"])

    def test_refresh_job_snapshots_over_time_and_respects_min_age(self):
        s = fresh_store()
        ex = FakeExecutor(insights=REEL_INSIGHTS)
        p = self.published(s, ex, media=REEL)
        fetch = s.PUBLISHERS["instagram"].insights
        s.refresh_insights(fetch, days=30, min_age_hours=6, now="2026-12-05T01:00:00+00:00")
        [r] = s.refresh_insights(fetch, days=30, min_age_hours=6, now="2026-12-05T03:00:00+00:00")
        self.assertEqual(r["result"], "fresh")
        ex.insights = {**REEL_INSIGHTS, "views": 3000}
        s.refresh_insights(fetch, days=30, min_age_hours=6, now="2026-12-05T08:00:00+00:00")
        hist = s.insight_history(p["id"])
        self.assertEqual([h["metrics"]["views"] for h in hist], [1200, 3000])
        self.assertEqual(s.refresh_insights(fetch, days=1, now="2026-12-20T00:00:00+00:00"), [])

    def test_post_published_elsewhere_resolved_by_permalink(self):
        s = fresh_store()
        ex = FakeExecutor(insights=REEL_INSIGHTS, recent=[{"id": "m77", "caption": "x", "permalink": "https://www.instagram.com/p/OLD/"}])
        wire(s, ex)
        p = approved(s, media=REEL)
        s.mark_published(p["id"], "https://www.instagram.com/p/OLD/")
        [r] = s.refresh_insights(s.PUBLISHERS["instagram"].insights, post_id=p["id"])
        self.assertEqual(r["media_id"], "m77")
        self.assertEqual(s.get_post(p["id"])["external_id"], "m77")

    def test_unpublished_post_refused(self):
        s = fresh_store()
        p = approved(s)
        with self.assertRaises(s.PipelineError):
            s.refresh_insights(lambda p: {}, post_id=p["id"])

    def test_parse_total_value_shape(self):
        self.assertEqual(pub.parse_insights({"data": [{"name": "views", "total_value": {"value": 5}}]}), {"views": 5})


class ReelReport(unittest.TestCase):
    def test_hooks_side_by_side_with_winner(self):
        s = fresh_store()
        ex = FakeExecutor()
        wire(s, ex)
        ids = {}
        for v in ("hookA", "hookB", "hookC", "winner-feed"):
            p = approved(s, media=[f"https://x/{v}.mp4"], caption=f"{CAP} {v}", variant=v, reel_id="r1")
            ids[v] = p["id"]
        s.publish_due(now=PAST)
        data = {"hookA": (5000, 9000, 40), "hookB": (1000, 4000, 5), "hookC": (1200, 4200, 6), "winner-feed": (99999, 1, 1)}
        for v, (views, watch, comments) in data.items():
            s.save_insights(ids[v], None, {"views": views, "ig_reels_avg_watch_time": watch, "comments": comments})
        [rep] = s.reel_report("r1")
        self.assertEqual(rep["score"]["winner"], "hookA")
        self.assertNotIn("winner-feed", rep["score"]["scores"])  # only hooks compete
        self.assertEqual(len(rep["variants"]), 4)
        self.assertEqual(rep["variants"][0]["history"][0]["views"], 5000)


if __name__ == "__main__":
    unittest.main()
