import datetime as dt
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from helpers import load, ok

pub = load("cp_test_publisher_hosts", "publisher.py")


class SigV4(unittest.TestCase):
    def test_matches_aws_documented_presigned_url(self):
        # AWS "Authenticating Requests: Using Query Parameters" example (GET examplebucket/test.txt).
        url = pub.presign_s3("GET", "examplebucket.s3.amazonaws.com", "/test.txt",
                             access_key="AKIAIOSFODNN7EXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                             region="us-east-1", expires=86400, now=dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc))
        self.assertTrue(url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"), url)


class R2(unittest.TestCase):
    def test_uploads_then_deletes_and_hands_out_presigned_gets(self):
        reqs = []
        host = pub.R2Host("acct", "AK", "SK", "bucket", urlopen=lambda r: reqs.append(r) or _Closable(),
                          clock=lambda: dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc))
        f = Path(tempfile.mkdtemp()) / "slide.png"
        f.write_bytes(b"png")
        with host.stage([str(f), "https://already.public/x.jpg"]) as urls:
            self.assertEqual([r.get_method() for r in reqs], ["PUT"])
            self.assertTrue(urls[0].startswith("https://acct.r2.cloudflarestorage.com/bucket/cp/"))
            self.assertIn("X-Amz-Signature=", urls[0])
            self.assertEqual(urls[1], "https://already.public/x.jpg")
        self.assertEqual([r.get_method() for r in reqs], ["PUT", "DELETE"])

    def test_upload_sets_and_signs_content_type(self):
        reqs = []
        host = pub.R2Host("acct", "AK", "SK", "bucket", urlopen=lambda r: reqs.append(r) or _Closable())
        d = Path(tempfile.mkdtemp())
        for name in ("a.png", "b.JPG", "c.mp4", "d.mov"):
            (d / name).write_bytes(b"x")
        with host.stage([str(d / n) for n in ("a.png", "b.JPG", "c.mp4", "d.mov")]):
            pass
        puts = [r for r in reqs if r.get_method() == "PUT"]
        self.assertEqual([r.get_header("Content-type") for r in puts], ["image/png", "image/jpeg", "video/mp4", "video/quicktime"])
        for r in puts:
            self.assertIn("X-Amz-SignedHeaders=content-type%3Bhost", r.full_url)
        gets_and_deletes = [r for r in reqs if r.get_method() == "DELETE"]
        self.assertTrue(all("X-Amz-SignedHeaders=host&" in r.full_url for r in gets_and_deletes))

    def test_signed_content_type_changes_the_signature(self):
        now = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        kw = dict(access_key="AK", secret_key="SK", region="auto", expires=900, now=now)
        a = pub.presign_s3("PUT", "h", "/b/k", headers={"Content-Type": "image/png"}, **kw)
        b = pub.presign_s3("PUT", "h", "/b/k", headers={"Content-Type": "video/mp4"}, **kw)
        self.assertNotEqual(a.split("X-Amz-Signature=")[1], b.split("X-Amz-Signature=")[1])

    def test_r2_is_the_default(self):
        env = {"R2_ACCOUNT_ID": "a", "R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s", "R2_BUCKET": "b"}
        host = pub.media_host_from_env(env)
        self.assertIsInstance(host, pub.R2Host)
        self.assertIn("X-Amz-Expires=3600", host._url("GET", "k"))

    def test_missing_settings_block_local_files_only(self):
        host = pub.media_host_from_env({"R2_BUCKET": "b"})
        with self.assertRaises(pub.MediaHostUnavailable) as e:
            with host.stage(["/root/a.png"]):
                pass
        self.assertTrue(e.exception.blocked)
        self.assertIn("R2_ACCOUNT_ID", str(e.exception))
        with host.stage(["https://x/a.png"]) as urls:
            self.assertEqual(urls, ["https://x/a.png"])

    def test_objects_deleted_when_publishing_fails(self):
        reqs = []
        host = pub.R2Host("acct", "AK", "SK", "bucket", urlopen=lambda r: reqs.append(r) or _Closable())
        f = Path(tempfile.mkdtemp()) / "v.mp4"
        f.write_bytes(b"mp4")
        with self.assertRaises(RuntimeError):
            with host.stage([str(f)]):
                raise RuntimeError("container ERROR")
        self.assertEqual([r.get_method() for r in reqs], ["PUT", "DELETE"])


class _Closable:
    def close(self):
        pass


class Ephemeral(unittest.TestCase):
    def test_serves_only_staged_files_and_cleans_up(self):
        cmds = []
        d = Path(tempfile.mkdtemp())
        (d / "a.png").write_bytes(b"A")
        (d / "secret.txt").write_text("no")
        host = pub.EphemeralHttpHost("http://127.0.0.1:18765", 18765, run=cmds.append, bind="127.0.0.1")
        with host.stage([str(d / "a.png")]) as urls:
            self.assertEqual(cmds, [["ufw", "allow", "18765/tcp"]])
            self.assertRegex(urls[0], r"^http://127\.0\.0\.1:18765/[0-9a-f]{32}/00\.png$")
            self.assertEqual(urllib.request.urlopen(urls[0], timeout=5).read(), b"A")
            base = urls[0].rsplit("/", 1)[0]
            for bad in (base + "/", "http://127.0.0.1:18765/", base + "/../../etc/passwd"):
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(bad, timeout=5)
        self.assertEqual(cmds[-1], ["ufw", "delete", "allow", "18765/tcp"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(urls[0], timeout=2)

    def test_cleans_up_when_publishing_fails(self):
        cmds = []
        d = Path(tempfile.mkdtemp())
        (d / "a.png").write_bytes(b"A")
        host = pub.EphemeralHttpHost("http://127.0.0.1:18766", 18766, run=cmds.append, bind="127.0.0.1")
        with self.assertRaises(RuntimeError):
            with host.stage([str(d / "a.png")]):
                raise RuntimeError("boom")
        self.assertEqual(cmds[-1], ["ufw", "delete", "allow", "18766/tcp"])

    def test_public_urls_only_need_no_server(self):
        cmds = []
        host = pub.EphemeralHttpHost("http://127.0.0.1:18767", 18767, run=cmds.append)
        with host.stage(["https://x/a.png"]) as urls:
            self.assertEqual(urls, ["https://x/a.png"])
        self.assertEqual(cmds, [])


class ExecutorParsing(unittest.TestCase):
    def test_success_value(self):
        self.assertEqual(pub.parse_executor_result(ok({"id": "c1"})), {"id": "c1"})

    def test_code_is_json_escaped(self):
        seen = {}
        ex = pub.Executor(lambda t, a: seen.update(a) or ok({"id": "c"}))
        ex.call("tools.instagram.publishing.createContainer", "acc_x", {"caption": 'quote " and });\nnew line'})
        payload = json.loads(seen["code"][len("return await tools.instagram.publishing.createContainer("):-2])
        self.assertEqual(payload["input"]["caption"], 'quote " and });\nnew line')

    def test_bad_path_refused(self):
        with self.assertRaises(ValueError):
            pub.Executor(lambda t, a: None).call("tools.x); evil(", "a", {})

    def test_execution_error(self):
        with self.assertRaisesRegex(pub.ExecutorError, "rate limited"):
            pub.parse_executor_result(json.dumps({"result": json.dumps({"status": "completed", "execution": {
                "ok": False, "error": {"message": "rate limited"}}})}))


if __name__ == "__main__":
    unittest.main()
