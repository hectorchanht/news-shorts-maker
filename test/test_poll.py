"""Tests for scripts/poll.py. No network, no subprocess, no fonts, no models.

@expectedFailure marks a known bug in the poller: when it is fixed the run turns
red with "unexpected success", and the decorator should be removed.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import poll  # noqa: E402

RESULT = {"caption_zh": "譯文", "image_texts": [], "warnings": []}


def post(pid, media_type="IMAGE"):
    return {"post_id": pid, "url": f"https://www.instagram.com/p/S{pid}/",
            "post_caption": f"caption {pid}", "media_type": media_type}


def touch(*args):
    """Stands in for anything that writes its second argument."""
    with open(args[1], "w") as f:
        f.write("x")


class PollerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        blocked = mock.Mock(side_effect=AssertionError("test reached the outside world"))
        self.patch(poll.subprocess, "run", blocked)
        self.patch(poll.urllib.request, "urlopen", blocked)
        self.patch(poll.time, "sleep", lambda *_: None)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)
        return value


class MainTest(PollerCase):
    def setUp(self):
        super().setUp()
        self.patch(poll, "_BOLD_FONT_PATH", poll._BOLD_FONT_PATH)  # main() reassigns it
        self.patch(poll, "_ensure_bold_font", lambda path: None)
        self.patch(poll, "resolve_media_urls", lambda *a: [])
        self.patch(poll, "download", touch)
        self.patch(poll, "watermark_image", touch)
        self.patch(poll, "download_video", touch)
        self.patch(poll, "paddle_ocr", mock.Mock(side_effect=RuntimeError("not installed")))
        self.translate = self.patch(poll, "translate", mock.Mock(return_value=RESULT))

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)

    def main(self, posts, *args):
        def cli(cmd, *rest, **_):
            if cmd == "posts":
                return {"posts": list(posts)}
            wanted = rest[rest.index("--id") + 1]
            return {"posts": [p for p in posts if p["post_id"] == wanted]}
        with mock.patch.object(poll, "cli", cli), \
                mock.patch.object(sys, "argv", ["poll.py", "--state-dir", self.dir,
                                                "--worker-url", "https://worker.test", *args]):
            return poll.main()

    def queue(self, name="review_queue.json"):
        return poll.load_json(self.path(name), [])

    def state(self, name="watermark.json"):
        return poll.load_json(self.path(name), None)

    def test_new_posts_are_queued_oldest_first_and_only_once(self):
        posts = [post("2"), post("1")]  # Instagram lists the newest first
        self.assertEqual(self.main(posts), 0)
        self.assertEqual(self.main(posts), 0)
        self.assertEqual([d["post_id"] for d in self.queue()], ["1", "2"])
        self.assertEqual(self.state()["seen_ids"], ["1", "2"])
        self.assertEqual(self.translate.call_count, 2)

    def test_draft_names_the_source_and_says_unofficial(self):
        self.main([post("1")])
        text = self.queue()[0]["suggested_post"]
        self.assertIn("譯文", text)
        self.assertIn("非官方中文翻譯，原文以 @senatorhawley 為準", text)

    def test_worker_warnings_reach_the_reviewer(self):
        self.translate.return_value = {"caption_zh": "", "warnings": ["caption/SEO failed: 3046"]}
        self.main([post("1")])
        self.assertEqual(self.queue()[0]["warnings"], ["caption/SEO failed: 3046"])

    def test_each_source_and_target_has_its_own_state_files(self):
        self.main([post("1")], "--source", "trump")
        self.main([post("1")], "--source", "hawley", "--target", "en")
        self.assertEqual(len(self.queue("review_queue_trump.json")), 1)
        english = self.queue("review_queue_hawley_en.json")
        self.assertEqual(len(english), 1)
        self.assertEqual(english[0]["suggested_post"], "caption 1\n\n📎 Via @senatorhawley")
        self.assertFalse(os.path.exists(self.path("review_queue.json")))

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.main([post("1")], "--dry-run"), 0)
        self.translate.assert_not_called()
        self.assertIsNone(self.state())
        self.assertEqual(self.queue(), [])

    def test_a_failing_post_is_retried_then_given_up_and_blocks_no_other(self):
        def translate(url, source, caption, *a, **k):
            if caption == "caption 1":
                raise RuntimeError("worker down")
            return RESULT
        self.translate.side_effect = translate
        posts = [post("2"), post("1")]
        for run in (1, 2):
            self.main(posts)
            self.assertEqual(self.state()["failures"], {"1": run})
            self.assertEqual(self.state()["seen_ids"], ["2"])
        self.main(posts)
        self.assertEqual(self.state()["seen_ids"], ["1", "2"])
        self.assertEqual([d["post_id"] for d in self.queue()], ["2"])

    def test_rate_limit_stops_the_run_without_counting_a_failure(self):
        self.translate.side_effect = RuntimeError("RATE_LIMITED: 429")
        self.main([post("2"), post("1")])
        self.assertEqual(self.translate.call_count, 1)
        self.assertEqual(self.state()["failures"], {})
        self.assertEqual(self.state()["seen_ids"], [])

    def test_without_paddleocr_the_worker_gets_the_image_urls(self):
        self.patch(poll, "resolve_media_urls", lambda *a: ["https://cdn/a.jpg"])
        self.main([post("1")])
        call = self.translate.call_args
        self.assertEqual(call.args[3], [])
        self.assertEqual(call.kwargs["image_urls"], ["https://cdn/a.jpg"])

    def test_video_subtitles_keep_their_own_timing_when_one_is_missing(self):
        self.patch(poll, "transcribe_segments", lambda path: [
            {"start": 0, "end": 1, "text": "a"}, {"start": 1, "end": 2, "text": "b"},
            {"start": 2, "end": 3, "text": "c"}])
        burn = self.patch(poll, "burn_subtitles", mock.Mock())
        self.translate.return_value = {**RESULT, "segments_zh": [
            {"i": 2, "text_zh": "丙。"}, {"i": 0, "text_zh": "甲"}, {"i": 1, "text_zh": ""}]}
        self.main([post("1", "VIDEO")])
        self.assertEqual(poll._parse_srt(burn.call_args.args[1]), [(0, 1, "甲"), (2, 3, "丙")])
        draft = self.queue()[0]
        self.assertEqual((draft["video_watermark"], draft["subtitle_segments"]), ("subtitled", 2))

    def test_failed_subtitle_burn_falls_back_to_a_watermarked_clip(self):
        self.patch(poll, "transcribe_segments", lambda path: [{"start": 0, "end": 1, "text": "a"}])
        self.patch(poll, "burn_subtitles", mock.Mock(side_effect=RuntimeError("ffmpeg")))
        self.patch(poll, "watermark_video", touch)
        self.translate.return_value = {**RESULT, "segments_zh": [{"i": 0, "text_zh": "甲"}]}
        self.main([post("1", "REEL")])
        draft = self.queue()[0]
        self.assertEqual((draft["video_watermark"], draft["subtitle_segments"]), ("ok", 0))
        self.assertNotIn("字幕", draft["suggested_post"])

    @unittest.expectedFailure
    def test_known_bug_a_damaged_queue_file_is_not_overwritten(self):
        damaged = '[{"post_id": "old1"}, {"post_id": "old2"}'
        self.write("review_queue.json", damaged)
        with contextlib.suppress(Exception):  # stopping is fine, losing drafts is not
            self.main([post("1")])
        kept = ""
        for name in os.listdir(self.dir):
            if os.path.isfile(self.path(name)):
                with open(self.path(name), encoding="utf-8") as f:
                    kept += f.read()
        self.assertIn("old1", kept)

    @unittest.expectedFailure
    def test_known_bug_the_seen_cap_keeps_the_post_just_processed(self):
        old = [str(n) for n in range(200, 200 + poll.SEEN_CAP)]
        self.write("watermark.json", json.dumps({"seen_ids": old, "failures": {}}))
        self.main([post("1000")])  # sorts before "200" as text
        self.assertIn("1000", self.state()["seen_ids"])

    @unittest.expectedFailure
    def test_known_bug_an_unexpected_error_counts_as_a_failure(self):
        self.translate.side_effect = ValueError("bad shape")
        self.main([post("1")])
        self.assertEqual(self.state()["failures"], {"1": 1})

    @unittest.expectedFailure
    def test_known_bug_ocr_reads_the_original_not_our_watermark(self):
        self.patch(poll, "resolve_media_urls", lambda *a: ["https://cdn/a.jpg"])
        ocr = mock.Mock(return_value=("TEXT", 0.9))
        self.patch(poll, "paddle_ocr", lambda: ocr)
        self.main([post("1")])
        self.assertEqual(os.path.basename(ocr.call_args.args[0]), "src0.jpg")

    @unittest.expectedFailure
    def test_known_bug_one_unwatermarked_image_is_not_reported_ok(self):
        self.patch(poll, "resolve_media_urls", lambda *a: ["https://cdn/a.jpg", "https://cdn/b.jpg"])

        def watermark(src, dest, text):
            if src.endswith("src0.jpg"):
                raise OSError("font")
            touch(src, dest)
        self.patch(poll, "watermark_image", watermark)
        self.main([post("1")])
        self.assertNotEqual(self.queue()[0]["watermark"], "ok")


class TranslateTest(PollerCase):
    def curl(self, *replies):
        def reply(code, body):
            return types.SimpleNamespace(returncode=0, stderr=b"",
                                         stdout=f"{body}\nHTTP_CODE:{code}".encode())
        return self.patch(poll.subprocess, "run", mock.Mock(side_effect=[reply(*r) for r in replies]))

    def call(self):
        return poll.translate("https://worker.test/", "trump", "hi", [],
                              segments=[{"start": 0, "end": 1, "text": "a"}])

    def test_sends_indexed_segments_to_the_translate_route(self):
        curl = self.curl((200, '{"caption_zh": "譯"}'))
        self.assertEqual(self.call(), {"caption_zh": "譯"})
        self.assertIn("https://worker.test/translate", curl.call_args.args[0])
        sent = json.loads(curl.call_args.kwargs["input"])
        self.assertEqual((sent["source"], sent["target"]), ("trump", "zh"))
        self.assertEqual(sent["segments"], [{"i": 0, "text_en": "a"}])

    def test_retries_429_and_5xx(self):
        curl = self.curl((503, "busy"), (429, "slow"), (200, "{}"))
        self.assertEqual(self.call(), {})
        self.assertEqual(curl.call_count, 3)

    def test_gives_up_after_four_attempts(self):
        curl = self.curl(*[(500, "down")] * 4)
        with self.assertRaisesRegex(RuntimeError, "after 4 attempts: HTTP 500"):
            self.call()
        self.assertEqual(curl.call_count, 4)

    def test_a_client_error_is_not_retried(self):
        curl = self.curl((400, "bad"))
        with self.assertRaisesRegex(RuntimeError, "rejected: HTTP 400"):
            self.call()
        self.assertEqual(curl.call_count, 1)


class HelperTest(PollerCase):
    def test_run_marks_rate_limits(self):
        for stderr, message in (("HTTP 429", "^RATE_LIMITED"), ("nope", "^command failed")):
            done = types.SimpleNamespace(returncode=1, stdout="", stderr=stderr)
            with mock.patch.object(poll.subprocess, "run", return_value=done):
                with self.assertRaisesRegex(RuntimeError, message):
                    poll.run(["x"])

    def test_shortcode_from_url(self):
        for kind in ("p", "reel", "reels"):
            self.assertEqual(poll.shortcode_from_url(f"https://www.instagram.com/{kind}/AbC-1/?x=1"), "AbC-1")
        self.assertIsNone(poll.shortcode_from_url(None))

    def test_media_urls_prefer_post_fields_and_skip_the_profile_picture(self):
        detail = {"profile_picture_url": "https://cdn/me.jpg",
                  "children": [{"image_url": "https://cdn/a.jpg"}, {"image_url": "https://cdn/a.jpg"}]}
        self.assertEqual(poll.resolve_media_urls(detail, "u"), ["https://cdn/a.jpg"])
        self.patch(poll, "oembed_thumbnail", lambda url: "https://cdn/thumb.jpg")
        self.assertEqual(poll.resolve_media_urls({}, "u"), ["https://cdn/thumb.jpg"])

    def test_ocr_boxes_read_top_to_bottom_then_left_to_right(self):
        boxes = [("world", (60, 11, 100, 21)), ("below", (0, 50, 40, 60)), ("hello", (0, 10, 50, 20))]
        self.assertEqual(poll.lines_from_boxes(boxes), "hello world\nbelow")

    def test_srt_round_trip(self):
        path = os.path.join(self.dir, "subs.srt")
        poll.write_srt([{"start": 1.5, "end": 3661.25, "text": "你好"}], path)
        with open(path, encoding="utf-8") as f:
            self.assertIn("00:00:01,500 --> 01:01:01,250", f.read())
        self.assertEqual(poll._parse_srt(path), [(1.5, 3661.25, "你好")])

    def test_subtitle_text_is_trimmed_and_split_without_losing_words(self):
        self.assertEqual(poll.clean_subtitle("我哋唔使負責。」"), "我哋唔使負責」")
        self.assertEqual(poll.clean_subtitle("加 3.5 億！？ "), "加 3.5 億")
        self.assertEqual(poll._split_cue("短句"), ["短句"])
        line = "如果你整爛咗，就要賠錢畀人哋"
        self.assertEqual(poll._split_cue(line, 10), ["如果你整爛咗，", "就要賠錢畀人哋"])


if __name__ == "__main__":
    unittest.main()
