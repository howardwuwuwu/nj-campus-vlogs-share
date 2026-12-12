import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import update_preferred as feed


class ProfileBadgeTests(unittest.TestCase):
    vid = "1111111111111111111"
    profile = "https://www.douyin.com/user/abcdefgh"
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)

    def check(self, caption="今天的校园日常 vlog", *, header=None, poi="南京市", official_link=True):
        author = {"nickname": "测试", "follower_count": 120}
        if official_link:
            author["sec_uid"] = "abcdefgh"
        meta = {"author": author, "poi_info": {"city_name": poi}}
        page = {"err_no": 0, "data": {"video_title": caption,
                "iframe_code": f'<iframe src="https://open.douyin.com/player/video?vid={self.vid}"></iframe>'}}
        header = {"profile": self.profile, "name": "测试", "age": 19, "female": True, "count": "120", **(header or {})}
        browser = feed.PublicBrowser()
        with patch.object(feed, "fetch", return_value=json.dumps(page)), patch.object(feed, "_share_metadata", return_value=meta), \
             patch.object(browser, "_read", return_value=header) as read, patch.object(browser, "profile", return_value=(None, None)), \
             patch.object(browser, "panel", return_value=None), patch.object(feed, "_profile_age", return_value=None):
            row, _ = feed._check(self.vid, "", None, self.now, browser)
        return row, read.call_count

    def test_original_links_to_a_matching_public_profile_with_explicit_badges(self):
        row, calls = self.check()
        self.assertEqual(calls, 1)
        self.assertEqual((row["followers"], row["profileAge18To20"], row["age18To20"]), (120, True, False))
        self.assertTrue(row["followersFromProfile"])

    def test_age_gender_identity_and_count_must_be_supported(self):
        for overrides in ({"female": None}, {"female": False}, {"age": None}, {"age": 17},
                          {"count": "5000"}, {"profile": self.profile + "x"}, {"name": "另一位"}):
            with self.subTest(overrides=overrides):
                self.assertIsNone(self.check(header=overrides)[0])
        self.assertIsNone(self.check(official_link=False)[0])

    def test_city_badge_must_be_explicit_and_cannot_override_other_city_or_repost(self):
        self.assertIsNotNone(self.check(poi=None, header={"nanjing": True})[0])
        self.assertIsNone(self.check(poi="江苏", header={"nanjing": False})[0])
        self.assertIsNone(self.check(poi="上海", header={"nanjing": True})[0])
        for caption in ("南京林业大学淮安校区的一天", "我在淮安上大学", "搬运校园日常", "我是17岁女生"):
            with self.subTest(caption=caption):
                self.assertIsNone(self.check(caption, header={"nanjing": True})[0])
