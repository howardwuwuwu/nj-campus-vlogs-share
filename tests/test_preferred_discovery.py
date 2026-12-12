import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import update_feed as campus
import update_preferred as feed


def video_id(n):
    return f"{n:019d}"


class PreferredDiscoveryTests(unittest.TestCase):
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)

    def test_budget_is_shared_and_recent_checks_rotate(self):
        groups = [[video_id(n) for n in range(start, start + 12)] for start in (10, 30, 50, 70)]
        known = {groups[0][0]: {"profileUrl": "https://www.douyin.com/user/abcdefgh"}}
        duplicate_profile = f"[甲]({known[groups[0][0]]['profileUrl']})\n粉丝：123\n获赞"
        documents = {feed.VIDEO + groups[1][0]: duplicate_profile}
        pass_one = feed._select_candidates(groups, known, documents, [])
        self.assertEqual(len(set(pass_one)), 12)
        for group in groups:
            self.assertGreaterEqual(len(set(pass_one).intersection(group)), 2)
        self.assertNotIn(groups[0][0], pass_one)
        self.assertNotIn(groups[1][0], pass_one)
        history = [feed._fingerprint(vid) for vid in pass_one]
        pass_two = feed._select_candidates(groups, known, documents, history)
        self.assertFalse(set(pass_one).intersection(pass_two))
        self.assertEqual(feed._select_candidates([pass_one], known, {}, history), pass_one)

    def test_manual_links_bypass_recent_checks_and_do_not_run_discovery(self):
        vid = video_id(10)
        previous = {"posts": [], "recentChecks": [feed._fingerprint(vid)]}
        with patch.object(feed, "search", side_effect=AssertionError("unexpected discovery")), \
             patch.object(feed, "_pages", return_value={}), patch.object(feed, "_check", return_value=(None, None)) as check:
            result = feed.refresh_preferred(previous, self.now, links=[feed.VIDEO + vid])
        self.assertEqual(check.call_args.args[0], vid)
        self.assertEqual(result["recentChecks"], previous["recentChecks"])

    def test_all_failures_advance_rotation_without_claiming_a_successful_check(self):
        urls = [feed.VIDEO + video_id(n) for n in range(13)]
        documents = dict.fromkeys(urls, "search hit")
        retained = {"id": video_id(99), "authorKey": "profile:abcdefgh", "followers": 50}
        previous = {"checkedAt": "2026-12-01T00:00:00Z", "posts": [retained]}
        with patch.object(feed, "search", return_value=documents), patch.object(feed, "_pages", return_value={}), \
             patch.object(feed, "_check", side_effect=OSError("temporarily unavailable")) as check, redirect_stderr(io.StringIO()):
            first = feed.refresh_preferred(previous, self.now)
            self.assertEqual(first["checkedAt"], previous["checkedAt"])
            self.assertEqual(first["posts"], [retained])
            self.assertEqual(len(first["recentChecks"]), 12)
            self.assertNotIn(video_id(12), [call.args[0] for call in check.call_args_list])

            def retry(vid, *args):
                if vid == video_id(12):
                    return {"id": vid, "authorKey": "profile:different", "followers": 42}, None
                raise ValueError("temporarily unavailable")
            check.side_effect = retry
            second = feed.refresh_preferred(first, self.now)
            self.assertEqual(second["checkedAt"], feed._stamp(self.now))
            self.assertEqual({post["id"] for post in second["posts"]}, {video_id(99), video_id(12)})

    def test_rate_limit_uses_campus_links_and_skips_additional_index_calls(self):
        vids = [video_id(n) for n in range(16)]
        limited = HTTPError("https://example.org", 429, "rate limited", {"Retry-After": "90"}, None)
        for reply in (limited, json.dumps({"result": {"isError": True, "content": [
                {"type": "text", "text": "Too many requests"}]}})):
            with self.subTest(reply=type(reply).__name__), patch.object(feed, "_index_resume_at", 0.0), \
                 patch.object(feed, "fetch", side_effect=[reply]) as index, \
                 patch.object(feed, "_check", return_value=(None, None)) as check, redirect_stderr(io.StringIO()):
                result = feed.refresh_preferred({}, self.now, campus_search_links=[
                    "https://www.douyin.com/search/x?modal_id=" + vid for vid in vids])
                self.assertEqual(index.call_count, 1)
                self.assertEqual(check.call_count, 12)
                self.assertEqual(len(result["recentChecks"]), 12)
                self.assertNotIn(vids[0], result["recentChecks"])

    def test_campus_results_are_shared_without_a_second_search(self):
        fresh = [feed.VIDEO + video_id(20)]
        catalog = [feed.VIDEO + video_id(30)]
        def preferred(previous, now, links, *, campus_links, campus_search_links):
            self.assertEqual(list(campus_search_links), fresh)
            self.assertEqual(campus_links, catalog)
            return {"posts": []}

        with tempfile.TemporaryDirectory() as temp:
            library = Path(temp) / "videos.json"
            library.write_text(json.dumps({"videos": [{"url": catalog[0]}]}))
            with patch.object(campus, "LIBRARY", library), patch.object(campus, "discover", return_value=fresh) as discover, \
                 patch.object(campus, "update_library") as update, patch.object(campus, "refresh_dating", return_value={"posts": []}), \
                 patch.object(feed, "refresh_preferred", side_effect=preferred):
                campus.run_updates(self.now, [])
            discover.assert_called_once_with(self.now)
            update.assert_called_once_with(self.now, [], fresh)


if __name__ == "__main__":
    unittest.main()
