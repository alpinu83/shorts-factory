"""ShowIt 댓글 조회(list) · 답글 게시(reply) 및 안전장치 단위 테스트 (오프라인)."""
from datetime import datetime, timedelta, timezone
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import youtube_comments  # noqa: E402
import youtube_upload  # noqa: E402

SHOWIT_ID = youtube_comments.SHOWIT_CHANNEL_ID
SECRET_TOKEN = "ya29.SUPER_SECRET_ACCESS_TOKEN_DO_NOT_LOG"


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_thread(
    comment_id,
    video_id,
    text="Great video!",
    author="Viewer1",
    author_channel_id="UC_VIEWER_1",
    published_at=None,
    channel_id=SHOWIT_ID,
    replies=None,
    total_reply_count=None,
):
    published_at = published_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    replies_list = replies or []
    if total_reply_count is None:
        total_reply_count = len(replies_list)
    obj = {
        "id": comment_id,
        "snippet": {
            "channelId": channel_id,
            "videoId": video_id,
            "totalReplyCount": total_reply_count,
            "topLevelComment": {
                "id": comment_id,
                "snippet": {
                    "videoId": video_id,
                    "authorDisplayName": author,
                    "authorChannelId": {"value": author_channel_id},
                    "textOriginal": text,
                    "textDisplay": text,
                    "publishedAt": published_at,
                },
            },
        },
    }
    if replies_list:
        obj["replies"] = {"comments": replies_list}
    return obj


def _make_reply(reply_id, author_channel_id, text="Thanks!"):
    return {
        "id": reply_id,
        "snippet": {
            "authorChannelId": {"value": author_channel_id},
            "textOriginal": text,
        },
    }


class ScopeCheckTest(unittest.TestCase):
    def test_scope_present_prints_scopes_without_leaking_token(self):
        scope_str = (
            "https://www.googleapis.com/auth/youtube.upload "
            "https://www.googleapis.com/auth/youtube.force-ssl"
        )

        def fake_urlopen(req, timeout=0):
            self.assertIn("oauth2.googleapis.com/tokeninfo", req.full_url)
            self.assertIn("access_token=", req.full_url)
            return FakeResp(json.dumps({"scope": scope_str}).encode())

        buf = io.StringIO()
        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            with mock.patch("sys.stdout", buf):
                info = youtube_comments.check_scope_or_report(SECRET_TOKEN)

        out = buf.getvalue()
        self.assertTrue(info["has_force_ssl"])
        self.assertIn("youtube.force-ssl", out)
        self.assertIn("youtube.upload", out)
        self.assertNotIn(SECRET_TOKEN, out)

    def test_scope_missing_prints_marker_and_cli_exits_before_api_calls(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(req.full_url)
            if "tokeninfo" in req.full_url:
                return FakeResp(json.dumps({
                    "scope": "https://www.googleapis.com/auth/youtube.upload"
                }).encode())
            raise AssertionError(f"Should not call YouTube API when scope missing: {req.full_url}")

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_file = os.path.join(tmpdir, "summary.md")
            with mock.patch.object(youtube_upload, "access_token", return_value=SECRET_TOKEN):
                with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
                    with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary_file}):
                        with mock.patch("sys.stdout", buf):
                            with self.assertRaises(SystemExit) as cm:
                                youtube_comments.run_cli(["--mode", "list", "--output-dir", tmpdir])

            self.assertEqual(cm.exception.code, 1)
            out = buf.getvalue()
            self.assertIn("SCOPE_MISSING force-ssl", out)
            self.assertNotIn(SECRET_TOKEN, out)
            self.assertEqual(len(calls), 1)
            with open(summary_file, encoding="utf-8") as f:
                self.assertIn("SCOPE_MISSING force-ssl", f.read())

    def test_tokeninfo_http_error_never_leaks_token(self):
        def fake_urlopen(req, timeout=0):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"error": "invalid_token"}'),
            )

        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(RuntimeError) as cm:
                youtube_comments.fetch_token_scopes(SECRET_TOKEN)
        self.assertIn("400", str(cm.exception))
        self.assertIn("invalid_token", str(cm.exception))
        self.assertNotIn(SECRET_TOKEN, str(cm.exception))


class ListCommentsTest(unittest.TestCase):
    def test_list_filters_7_days_and_unanswered_and_resolves_video_title(self):
        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
        recent_ts = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old_ts = (now - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")

        threads = [
            # 1) 최근 7일, 답글 없음 -> 포함
            _make_thread("c_keep_1", "-agV2ZuGHw4", text="Amazing timelapse!", author="Alice", published_at=recent_ts),
            # 2) 최근 7일, 시청자 답글만 있음 -> 포함
            _make_thread(
                "c_keep_2",
                "-agV2ZuGHw4",
                text="How long did it take?",
                author="Bob",
                published_at=recent_ts,
                replies=[_make_reply("r1", "UC_OTHER_VIEWER", "Looks cool")],
            ),
            # 3) 최근 7일, 채널 주인 인라인 답글 있음 -> 제외
            _make_thread(
                "c_skip_inline",
                "-agV2ZuGHw4",
                text="Already answered",
                author="Charlie",
                published_at=recent_ts,
                replies=[_make_reply("r2", SHOWIT_ID, "Thanks Charlie!")],
            ),
            # 4) 최근 7일, 답글 6개 중 6번째에 채널 주인 답글(comments.list 폴백) -> 제외
            _make_thread(
                "c_skip_fallback",
                "-agV2ZuGHw4",
                text="Many replies thread",
                author="Dave",
                published_at=recent_ts,
                replies=[_make_reply("r3", "UC_OTHER_VIEWER", "bump")],
                total_reply_count=6,
            ),
            # 5) 최근 7일, 채널 주인 본인 최상위 댓글 -> 제외
            _make_thread(
                "c_skip_own",
                "-agV2ZuGHw4",
                text="Pinned by ShowIt",
                author="ShowIt",
                author_channel_id=SHOWIT_ID,
                published_at=recent_ts,
            ),
            # 6) 9일 전 댓글 -> 제외
            _make_thread("c_skip_old", "-agV2ZuGHw4", text="Old comment", author="Eve", published_at=old_ts),
        ]

        def fake_urlopen(req, timeout=0):
            url = req.full_url
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if "/commentThreads" in url:
                self.assertEqual(qs.get("allThreadsRelatedToChannelId"), [SHOWIT_ID])
                return FakeResp(json.dumps({"items": threads}).encode())
            if "/comments" in url:
                self.assertEqual(qs.get("parentId"), ["c_skip_fallback"])
                return FakeResp(json.dumps({
                    "items": [_make_reply("r6", SHOWIT_ID, "ShowIt replied here")]
                }).encode())
            if "/videos" in url:
                return FakeResp(json.dumps({
                    "items": [{
                        "id": "-agV2ZuGHw4",
                        "snippet": {"title": "Antarctic Base Built in 60s", "channelId": SHOWIT_ID},
                    }]
                }).encode())
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            res = youtube_comments.list_unanswered_comments(SECRET_TOKEN, now_utc=now)

        ids = [c["comment_id"] for c in res["comments"]]
        self.assertEqual(ids, ["c_keep_1", "c_keep_2"])
        first = res["comments"][0]
        self.assertEqual(
            set(first.keys()),
            {"comment_id", "video_id", "video_title", "author", "text", "published_at"},
        )
        self.assertEqual(first["video_id"], "-agV2ZuGHw4")
        self.assertEqual(first["video_title"], "Antarctic Base Built in 60s")
        self.assertEqual(first["author"], "Alice")
        self.assertEqual(first["text"], "Amazing timelapse!")
        self.assertEqual(res["stats"]["skipped_replied"], 2)
        self.assertEqual(res["stats"]["skipped_old"], 1)
        self.assertEqual(res["stats"]["skipped_own_top_level"], 1)

    def test_list_handles_zero_comments(self):
        def fake_urlopen(req, timeout=0):
            return FakeResp(json.dumps({"items": []}).encode())

        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            res = youtube_comments.list_unanswered_comments(SECRET_TOKEN)
        self.assertEqual(res["comments"], [])
        self.assertEqual(res["stats"]["unanswered_count"], 0)


class ReplySafetyGuardsTest(unittest.TestCase):
    def test_parse_bool_default_true(self):
        self.assertTrue(youtube_comments.parse_bool_default_true(None))
        self.assertTrue(youtube_comments.parse_bool_default_true(""))
        self.assertTrue(youtube_comments.parse_bool_default_true("true"))
        self.assertTrue(youtube_comments.parse_bool_default_true("yes"))
        self.assertTrue(youtube_comments.parse_bool_default_true("unexpected"))
        self.assertFalse(youtube_comments.parse_bool_default_true(False))
        self.assertFalse(youtube_comments.parse_bool_default_true("false"))
        self.assertFalse(youtube_comments.parse_bool_default_true("FALSE"))

    def test_batch_limit_max_10(self):
        items = [{"comment_id": f"c{i}", "text": "Thanks!"} for i in range(11)]
        with self.assertRaises(ValueError) as cm:
            youtube_comments.parse_replies_json(json.dumps(items))
        self.assertIn("BATCH_LIMIT_EXCEEDED", str(cm.exception))
        with self.assertRaises(ValueError):
            youtube_comments.process_replies(SECRET_TOKEN, items, dry_run=False)

    def test_text_validation_length_and_http_links(self):
        self.assertFalse(youtube_comments.validate_reply_text("")[0])
        self.assertFalse(youtube_comments.validate_reply_text("   ")[0])
        self.assertTrue(youtube_comments.validate_reply_text("a" * 300)[0])
        self.assertFalse(youtube_comments.validate_reply_text("a" * 301)[0])
        self.assertEqual(youtube_comments.validate_reply_text("Check http://example.com")[1], "http_link_forbidden")
        self.assertEqual(youtube_comments.validate_reply_text("Visit HTTPS://youtu.be/abc")[1], "http_link_forbidden")
        self.assertEqual(youtube_comments.validate_reply_text("See www.example.com")[1], "http_link_forbidden")
        self.assertTrue(youtube_comments.validate_reply_text("Thanks for watching! Next episode soon.")[0])

    def test_process_replies_safety_guards_and_dry_run(self):
        post_calls = []

        threads_db = {
            "c_ok": _make_thread("c_ok", "-agV2ZuGHw4", channel_id=SHOWIT_ID),
            "c_replied": _make_thread(
                "c_replied",
                "-agV2ZuGHw4",
                channel_id=SHOWIT_ID,
                replies=[_make_reply("r1", SHOWIT_ID, "Already replied")],
            ),
            "c_foreign_video": _make_thread("c_foreign_video", "FOREIGN_VID", channel_id=SHOWIT_ID),
            "c_foreign_thread": _make_thread("c_foreign_thread", "-agV2ZuGHw4", channel_id="UC_OTHER_CHANNEL"),
        }
        videos_db = {
            "-agV2ZuGHw4": {"id": "-agV2ZuGHw4", "snippet": {"title": "ShowIt Ep1", "channelId": SHOWIT_ID}},
            "FOREIGN_VID": {"id": "FOREIGN_VID", "snippet": {"title": "Other Video", "channelId": "UC_FOREIGN"}},
        }

        def fake_urlopen(req, timeout=0):
            url = req.full_url
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if req.get_method() == "POST":
                post_calls.append((url, json.loads(req.data.decode("utf-8"))))
                return FakeResp(json.dumps({"id": "new_reply_123"}).encode())
            if "/commentThreads" in url:
                cid = qs["id"][0]
                item = threads_db.get(cid)
                return FakeResp(json.dumps({"items": [item] if item else []}).encode())
            if "/videos" in url:
                vid = qs["id"][0]
                item = videos_db.get(vid)
                return FakeResp(json.dumps({"items": [item] if item else []}).encode())
            raise AssertionError(f"Unexpected URL: {url}")

        batch = [
            {"comment_id": "c_ok", "text": "Thank you so much!"},
            {"comment_id": "c_ok", "text": "Duplicate should be skipped"},
            {"comment_id": "c_replied", "text": "Should skip already replied"},
            {"comment_id": "c_foreign_video", "text": "Should reject foreign video"},
            {"comment_id": "c_foreign_thread", "text": "Should reject foreign thread"},
            {"comment_id": "c_missing", "text": "Should reject missing comment"},
            {"comment_id": "c_link", "text": "Look at https://spam.example.com"},
            {"comment_id": "c_long", "text": "x" * 301},
        ]

        # 1) dry_run=True (default): NEVER POSTs
        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            dry_res = youtube_comments.process_replies(SECRET_TOKEN, batch, dry_run=True)

        self.assertEqual(len(post_calls), 0)
        by_id = {r["comment_id"]: r for r in dry_res["results"] if r["reason"] != "duplicate_comment_id_in_batch"}
        self.assertEqual(by_id["c_ok"]["status"], "dry_run_ok")
        self.assertEqual(by_id["c_replied"]["status"], "skipped")
        self.assertEqual(by_id["c_replied"]["reason"], "already_replied_by_channel")
        self.assertEqual(by_id["c_foreign_video"]["status"], "rejected")
        self.assertIn("video_channel_mismatch", by_id["c_foreign_video"]["reason"])
        self.assertEqual(by_id["c_foreign_thread"]["status"], "rejected")
        self.assertEqual(by_id["c_missing"]["status"], "rejected")
        self.assertEqual(by_id["c_link"]["status"], "rejected")
        self.assertEqual(by_id["c_link"]["reason"], "http_link_forbidden")
        self.assertEqual(by_id["c_long"]["status"], "rejected")
        self.assertEqual(dry_res["summary"]["dry_run_ok"], 1)
        self.assertEqual(dry_res["summary"]["skipped"], 2)
        self.assertEqual(dry_res["summary"]["rejected"], 5)

        # 2) dry_run=False with valid comment: calls comments.insert once with exact payload
        with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
            live_res = youtube_comments.process_replies(
                SECRET_TOKEN,
                [{"comment_id": "c_ok", "text": "  Thanks for watching!  "}],
                dry_run=False,
            )

        self.assertEqual(len(post_calls), 1)
        post_url, post_body = post_calls[0]
        self.assertIn("/youtube/v3/comments?part=snippet", post_url)
        self.assertEqual(post_body, {
            "snippet": {"parentId": "c_ok", "textOriginal": "Thanks for watching!"}
        })
        self.assertEqual(live_res["summary"]["posted"], 1)
        self.assertEqual(live_res["results"][0]["reply_id"], "new_reply_123")


class WorkflowConfigTest(unittest.TestCase):
    def test_workflow_has_dispatch_no_cron_dry_run_default_and_scoped_secrets(self):
        wf_path = os.path.join(
            os.path.dirname(__file__), "..", ".github", "workflows", "showit-comments.yml"
        )
        with open(wf_path, encoding="utf-8") as f:
            content = f.read()

        self.assertIn("workflow_dispatch:", content)
        self.assertNotIn("\n  push:", content)
        self.assertNotIn("schedule:", content)
        self.assertNotIn("cron:", content)
        self.assertIn("mode:", content)
        self.assertIn("replies_json:", content)
        self.assertIn("dry_run:", content)
        self.assertIn("default: true", content)
        self.assertIn("SHOWIT_YT_REFRESH_TOKEN", content)
        self.assertIn("YT_CLIENT_ID", content)
        self.assertIn("YT_CLIENT_SECRET", content)
        self.assertNotIn("secrets.YT_REFRESH_TOKEN", content)


class CliEndToEndTest(unittest.TestCase):
    def test_cli_list_and_reply_dry_run_write_summary_and_artifacts(self):
        recent_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        thread = _make_thread("c_e2e_1", "-agV2ZuGHw4", text="Nice video!", author="Tester", published_at=recent_ts)
        post_called = []

        def fake_urlopen(req, timeout=0):
            url = req.full_url
            if req.get_method() == "POST":
                post_called.append(url)
                raise AssertionError("POST must not be called in list or reply dry_run")
            if "oauth2.googleapis.com/tokeninfo" in url:
                return FakeResp(json.dumps({
                    "scope": "https://www.googleapis.com/auth/youtube.force-ssl"
                }).encode())
            if "/channels?" in url:
                return FakeResp(json.dumps({
                    "items": [{"id": SHOWIT_ID, "snippet": {"title": "ShowIt", "customUrl": "@showit.gmcorp"}}]
                }).encode())
            if "/commentThreads" in url:
                return FakeResp(json.dumps({"items": [thread]}).encode())
            if "/videos" in url:
                return FakeResp(json.dumps({
                    "items": [{"id": "-agV2ZuGHw4", "snippet": {"title": "ShowIt Ep1", "channelId": SHOWIT_ID}}]
                }).encode())
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            summary_file = os.path.join(tmpdir, "step_summary.md")
            out_list = os.path.join(tmpdir, "list")
            out_reply = os.path.join(tmpdir, "reply")
            with mock.patch.object(youtube_upload, "access_token", return_value=SECRET_TOKEN):
                with mock.patch.object(youtube_comments.urllib.request, "urlopen", fake_urlopen):
                    with mock.patch.object(youtube_upload.urllib.request, "urlopen", fake_urlopen):
                        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary_file}):
                            rc1 = youtube_comments.run_cli(["--mode", "list", "--output-dir", out_list])
                            rc2 = youtube_comments.run_cli([
                                "--mode", "reply",
                                "--replies-json", json.dumps([{"comment_id": "c_e2e_1", "text": "Thank you!"}]),
                                "--dry-run", "true",
                                "--output-dir", out_reply,
                            ])

            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            self.assertEqual(post_called, [])
            with open(os.path.join(out_list, "comments.json"), encoding="utf-8") as f:
                comments = json.load(f)
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0]["comment_id"], "c_e2e_1")
            self.assertEqual(comments[0]["video_title"], "ShowIt Ep1")
            with open(os.path.join(out_reply, "showit_comments_reply.json"), encoding="utf-8") as f:
                rep_report = json.load(f)
            self.assertTrue(rep_report["dry_run"])
            self.assertEqual(rep_report["summary"]["dry_run_ok"], 1)
            self.assertEqual(rep_report["summary"]["posted"], 0)
            with open(summary_file, encoding="utf-8") as f:
                md = f.read()
            self.assertIn("mode=list", md)
            self.assertIn("mode=reply", md)
            self.assertNotIn(SECRET_TOKEN, md)


if __name__ == "__main__":
    unittest.main()
