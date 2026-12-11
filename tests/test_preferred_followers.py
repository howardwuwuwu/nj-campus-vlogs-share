import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import update_preferred as feed


class PreferredFollowerTests(unittest.TestCase):
    video_id = "1111111111111111111"
    user_id = "abcdefgh"
    profile = "https://www.douyin.com/user/abcdefgh"
    caption = "我在南京上大学，女大学生的一天"
    now = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)

    def check(self, *, metadata=None, card=None, indexed=None, homepage=None, old=None):
        envelope = {"err_no": 0, "data": {"video_title": self.caption,
                    "iframe_code": f'<iframe src="https://open.douyin.com/player/video?vid={self.video_id}"></iframe>'}}
        author = {"sec_uid": self.user_id, "nickname": "示例", "user_age": 19, "follower_count": metadata}
        browser = feed.PublicBrowser()
        panel = ("示例", card, self.profile, None) if card is not None else None
        block = f"{self.caption}\n[示例]({self.profile})\n粉丝：{indexed}\n获赞" if indexed is not None else ""
        with patch.object(feed, "fetch", return_value=json.dumps(envelope)), \
             patch.object(feed, "_share_metadata", return_value={"author": author}), \
             patch.object(browser, "panel", return_value=panel), \
             patch.object(feed, "_live_profile", return_value=(19, homepage)) as lookup:
            row, denied = feed._check(self.video_id, block, old, self.now, browser)
        return row, denied, lookup.call_count

    def test_false_zero_from_each_source_requires_profile(self):
        for source in ("metadata", "card", "indexed"):
            with self.subTest(source=source):
                row, denied, calls = self.check(**{source: 0}, homepage=294)
                self.assertEqual((row["followers"], row["followersSource"], calls), (294, "official", 1))
                self.assertTrue(row["followersFromProfile"])
                self.assertIsNone(denied)

    def test_genuine_zero_and_limit(self):
        row, _, _ = self.check(metadata=0, homepage=0)
        self.assertEqual(row["followers"], 0)
        self.assertTrue(row["followersFromProfile"])
        row, denied, _ = self.check(card=0, homepage=5000)
        self.assertIsNone(row)
        self.assertIn("profile:" + self.user_id, denied)

    def test_unreadable_profile_preserves_only_previously_verified_count_and_date(self):
        old, _, _ = self.check(metadata=0, homepage=294)
        old.update(followersAsOf="2026-11-01", followersCheckedAt="2026-11-01T02:00:00Z")
        for value, verified in ((294, False), (0, True), (0, False)):
            with self.subTest(value=value, verified=verified):
                previous = {**old, "followers": value, "followersFromProfile": verified}
                row, _, calls = self.check(indexed=0, old=previous)
                self.assertEqual(calls, 1)
                if value == 0 and not verified:
                    self.assertIsNone(row)
                else:
                    self.assertEqual((row["followers"], row["followersAsOf"], row["followersCheckedAt"]),
                                     (value, previous["followersAsOf"], previous["followersCheckedAt"]))
        self.assertIsNone(self.check(card=0)[0])

    def test_nonzero_behavior_and_age_fields(self):
        row, _, calls = self.check(metadata=4999)
        self.assertEqual((row["followers"], calls, row["profileAge18To20"], row["age18To20"]),
                         (4999, 0, True, False))
        self.assertIsNone(self.check(metadata=5000)[0])
        self.assertIsNone(self.check()[0])

    def test_full_profile_must_match_author_and_explicit_field(self):
        for data, expected in (({"sec_uid": self.user_id, "follower_count": 0}, 0),
                               ({"sec_uid": self.user_id, "follower_count": 294}, 294),
                               ({"sec_uid": "anotherauthor", "follower_count": 30}, None),
                               ({"sec_uid": self.user_id}, None),
                               ({"sec_uid": self.user_id, "follower_count": -1}, None)):
            with self.subTest(data=data):
                page = {"loaderData": {"user_(id)/page": {"userInfoRes": {"user": data},
                        "awemeList": [{"author": {"sec_uid": self.user_id, "follower_count": 0}}],
                        "recommended": {"user": {"sec_uid": self.user_id, "follower_count": 123}}}}}
                with patch.object(feed, "fetch", return_value="window._ROUTER_DATA = " + json.dumps(page)):
                    self.assertEqual(feed._live_profile(self.profile)[1], expected)

    def test_repeated_profile_lookups_share_one_page_request(self):
        browser = feed.PublicBrowser()
        with patch.object(feed, "_live_profile", return_value=(19, 294)) as query, \
             ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(browser.profile, [self.profile] * 8)), [(19, 294)] * 8)
        query.assert_called_once_with(self.profile)

    def test_different_works_share_confirmed_zero_over_simultaneous_card_total(self):
        profile_row, _, _ = self.check(card=0, homepage=0)
        card_row, _, _ = self.check(metadata=10)
        card_row["id"] = "2222222222222222222"
        with patch.object(feed, "_pages", return_value={}), \
             patch.object(feed, "_check", side_effect=lambda _, __, old, *args: (old, None)):
            result = feed.refresh_preferred({"posts": [card_row, profile_row]}, self.now,
                                            links=[feed.VIDEO + self.video_id])
        self.assertEqual(len(result["posts"]), 2)
        for row in result["posts"]:
            self.assertEqual(row["followers"], 0)
            self.assertTrue(row["followersFromProfile"])
