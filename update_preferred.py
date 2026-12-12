"""Maintain the city video feed using public original works and their author panels."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from unicodedata import normalize
from urllib.error import HTTPError

from cohort import AGE, AGE_LABEL_PREFIX, AGE_LABEL_SUFFIX, AGE_PREFIX, AGE_CONTEXT_PREFIX
from cohort import AGE_CONTEXT_SUFFIX, FEMALE, OTHER_PERSON_OR_PAST, age_number
from update_dating import CHINA, EMBED_API, LOCATION, ORIGINAL_URL, SEARCH_API, fetch, original_profile

CAP = 5000
PROFILE = re.compile(r"https://www\.douyin\.com/user/([a-zA-Z0-9_-]{8,160})/?")
VIDEO = "https://www.douyin.com/video/"
REJECT = re.compile(
    r"搬运|投稿|帮拍|路人街拍|采访|偶遇|高中生|中学生|未成年|招生|南京路|南京[东西]路|去南京玩|来南京旅行|"
    r"(?:丹阳|苏州|常州|无锡|淮安|镇江)校区|"
    r"微信号|加微|加我微信|\bvx[：:]|1[3-9]\d{9}|"
    r"(?:现居|我住在|常住|在)(?:上海|苏州|无锡|常州|杭州|北京|广州|深圳|重庆|成都|武汉|西安|合肥|天津|镇江|扬州)"
    r"(?:市)?(?:[，。！、# \t]|生活|上大学|上学|工作|读研|读书|读本科|$)")
STUDENT = re.compile(r"女大学生|女大(?!学院)|女本科生|女研究生|大学生|本科生|研究生|在南京(?:读大学|上大学|读研|上学)|大[一二三四]女生")
OWN_SEX = re.compile(FEMALE + r"|女研究生|女本科生")
BIRTH = re.compile(r"(?<![0-9])((?:19|20)?[0-9]{2})(?:年(?:出生的?|生的?|的)?(?:新传|工科|理科|文科|美术|新闻传播专业)?|(?=女))(?:女研究生|女本科生|" + FEMALE + ")")
SELF_AGE = re.compile(r"(?:我|本人)(?:是|今年|现在|刚满|已满)?\s*$")
FEMALE_AFTER_AGE = re.compile(r"^\s*(?:的\s*)?(?:女研究生|女本科生|" + FEMALE + ")")
MINOR = re.compile(r"(?:我|本人)(?:今年|现在|是|才|刚满|已满)?\s*1[0-7]岁|1[0-7]岁的?(?:女大学生|女生|女孩)")
PANEL = re.compile(
    r"(?:^|\n)[ \t]*(?P<name>[^\n]{1,100})[ \t]*\n+[ \t]*"
    r"粉丝\s*[：:]?\s*(?P<count>(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?[万亿]?)\s*获赞", re.M)
QUERIES = (
    "南京 女大学生 06年 07年 vlog 南京高校",
    "在南京上大学 女生 19岁 20岁 女生日常",
    "南京 18岁 19岁 20岁 女生 穿搭 生活日常",
    "南京 女本科生 女研究生 校园 vlog 我今年",
    "南京校园 06女大 07女大 我的一天",
    "南京 大学女生 满课 女大学生 生日 vlog",
)
NEW_WORK_LIMIT = 12
RECENT_CHECK_LIMIT = NEW_WORK_LIMIT * 8
_index_resume_at = 0.0


class _IndexLimited(ValueError):
    pass


def _fingerprint(video_id):
    return sha256(video_id.encode("ascii")).hexdigest()[:16]


def _select_candidates(groups, known, documents, recent):
    # Interleave sources first so that one full result page cannot crowd out the others.
    ordered = dict.fromkeys(vid for row in zip_longest(*groups) for vid in row if vid and vid not in known)
    recent_order = {token: rank for rank, token in enumerate(recent)}
    profiles = {post.get("profileUrl") for post in known.values()}
    first, repeats = [], []
    for vid in sorted(ordered, key=lambda vid: recent_order.get(_fingerprint(vid), -1)):
        _, _, profile = _metrics(documents.get(VIDEO + vid, ""))
        if profile and profile in profiles:
            repeats.append(vid)
        else:
            first.append(vid)
        if profile:
            profiles.add(profile)
    return (first + repeats)[:NEW_WORK_LIMIT]


def _pages(method, arguments):
    global _index_resume_at
    if monotonic() < _index_resume_at:
        raise _IndexLimited("public index is rate-limited")
    try:
        raw = fetch(SEARCH_API, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": method, "arguments": arguments}})
    except HTTPError as exc:
        if exc.code != 429:
            raise
        delay = 300
        retry = (exc.headers or {}).get("Retry-After", "")
        if retry.isdigit():
            delay = int(retry)
        elif retry:
            try:
                delay = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                pass
        _index_resume_at = max(_index_resume_at, monotonic() + max(0, delay))
        raise _IndexLimited("public index returned HTTP 429") from exc
    if raw.lstrip().startswith("{"):
        msg = json.loads(raw)
    else:
        msg = next((json.loads(line[5:].strip()) for line in raw.splitlines()
                    if line.startswith("data:") and ('"result"' in line or '"error"' in line)), {})
    result = msg.get("result", {})
    if msg.get("error") or result.get("isError") or not isinstance(result.get("content"), list):
        if re.search(r"rate[ -]?limit|too many requests|\b429\b", raw, re.I):
            _index_resume_at = max(_index_resume_at, monotonic() + 300)
            raise _IndexLimited("public index reported a rate limit")
        raise ValueError("public index request unsuccessful")
    pages = {}
    for item in result["content"]:
        if item.get("type") != "text":
            continue
        for block in re.split(r"\n(?=Title: |URL: )" if method == "web_fetch_exa" else r"\n(?=Title: )",
                              item.get("text", "")):
            url = re.search(r"^URL: (https://\S+)[ \t]*$", block, re.M)
            if url:
                pages[url[1]] = block
    return pages


def search(query):
    return _pages("web_search_exa", {
        "query": query, "numResults": 12,
        "objective": "Original public Douyin pages only. Include the creator's own caption, "
                     "author panel and exact follower count when shown. Exclude reposts."})


def _stamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _count(value):
    if type(value) is int:
        return value if value >= 0 else None
    if not isinstance(value, str) or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", value):
        return None
    return int(value.replace(",", ""))


def _compact(value):
    return re.sub(r"\s+", "", normalize("NFKC", value))


def _panel_count(raw):
    exact = _count(raw)
    if exact is not None:
        return exact
    # Rounded figures near or above the boundary exclude the work. Never
    # turn them into a fabricated exact public follower count below the cap.
    rounded = re.fullmatch(r"(\d+(?:\.\d+)?)([万亿])", raw)
    if rounded and float(rounded[1]) * (10000 if rounded[2] == "万" else 100000000) >= CAP:
        return CAP
    return None


def _metrics(block):
    # Only an author panel has the adjacent labelled fan/like totals. Do not
    # treat unlabelled profile-page figures, commenter text, or likes as fans.
    panels = []
    for match in PANEL.finditer(block or ""):
        name = match["name"].strip()
        link = re.fullmatch(r"\[([^\]]+)\]\((https://www\.douyin\.com/user/[\w-]+/?)\)", name)
        count = _panel_count(match["count"])
        if count is not None:
            panels.append((link[1] if link else name, count, link[2].rstrip("/") if link else None))
    distinct = set(panels)
    return distinct.pop() if len(distinct) == 1 else (None, None, None)


def _published(block, metadata):
    value = metadata.get("create_time")
    if type(value) is int:
        try:
            return datetime.fromtimestamp(value, CHINA).date()
        except (OverflowError, OSError, ValueError):
            pass
    stamp = re.search(r"^\s*发布时间[：:]\s*(\d{4}-\d\d-\d\d)\s+\d\d:\d\d", block or "", re.M)
    if stamp:
        return date.fromisoformat(stamp[1])
    return None


def _stated_age_range(text, published):
    ages = []
    for m in AGE.finditer(text):
        before, after = text[:m.start()], text[m.end():]
        if AGE_CONTEXT_PREFIX.search(before) or AGE_CONTEXT_SUFFIX.match(after):
            continue
        if (AGE_LABEL_PREFIX.search(before) or AGE_LABEL_SUFFIX.match(after) or AGE_PREFIX.search(before)
                or SELF_AGE.search(before) or FEMALE_AFTER_AGE.match(after)):
            own = age_number(m[1])
            ages.append((own, own))
    if published:
        for m in BIRTH.finditer(text):
            val = int(m[1])
            year = val if len(m[1]) == 4 else (2000 + val if val <= published.year % 100 else 1900 + val)
            upper = published.year - year
            ages.append((upper - 1, upper))
    if ages:
        return max(a for a, _ in ages), min(b for _, b in ages)
    return None


def _attributes(caption, published, public_age=None, poi_city=None, *, profile_female=None, profile_nanjing=False):
    from update_feed import OTHER_STUDY_CITY, campus_label

    text = normalize("NFKC", caption)
    if (REJECT.search(text) or OTHER_STUDY_CITY.search(text) or OTHER_PERSON_OR_PAST.search(text)
            or profile_female is False or (not OWN_SEX.search(text) and profile_female is not True)):
        return None
    student = bool(STUDENT.search(text))
    city = (poi_city in ("南京", "南京市") or LOCATION.search(text) or campus_label(text)
            or (not poi_city and profile_nanjing is True))
    if not city:
        return None
    age_range = _stated_age_range(text, published)
    if age_range is not None:
        lower, upper = age_range
        if not 18 <= lower <= upper <= 105:
            return None
        young = upper <= 20
    else:
        if type(public_age) is not int or not 18 <= public_age <= 105:
            return None
        # A profile's age cannot establish the person's age when this work was posted.
        young = False
    return student, young


class PublicBrowser:
    def __init__(self):
        self.binary = shutil.which("google-chrome") or shutil.which("chromium")
        if not self.binary and sys.platform == "darwin":
            mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
            self.binary = str(mac) if mac.is_file() else None
        self.node = shutil.which("node")
        self.workers = BoundedSemaphore(2)
        self.lock = Lock()
        self.budget = {True: 4, False: 6}
        self.profile_locks = {}
        self.profile_results = {}
        self.headers = {}

    def profile(self, url):
        if not PROFILE.fullmatch(url):
            return None, None
        with self.lock:
            lock = self.profile_locks.setdefault(url, Lock())
        with lock:
            if url not in self.profile_results:
                self.profile_results[url] = _live_profile(url)
            return self.profile_results[url]

    def _read(self, known, *arguments):
        if not self.binary or not self.node:
            return None
        with self.lock:
            if not self.budget[known]:
                return None
            self.budget[known] -= 1
        with self.workers:
            directory = tempfile.mkdtemp(prefix="preferred-douyin-")
            try:
                helper = Path(__file__).with_name("read_public_work.cjs")
                result = subprocess.run([self.node, str(helper), self.binary, directory, *arguments],
                                        capture_output=True, timeout=22, check=True, text=True)
                return json.loads(result.stdout) if result.stdout else None
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                return None
            finally:
                shutil.rmtree(directory, ignore_errors=True)

    def panel(self, video_id, caption, known, with_profile=False):
        panel = self._read(known, video_id, *(["--with-profile"] if with_profile else []))
        if not panel:
            return None
        url = ORIGINAL_URL.fullmatch(panel["url"])
        profile = panel["profile"]
        if (not url or url[1] != video_id or _compact(caption) not in _compact(panel["title"])
                or not PROFILE.fullmatch(profile)):
            return None
        if with_profile:
            with self.lock:
                self.headers[profile] = panel.get("header") or {}
        count = _panel_count(panel["count"])
        if count is None:
            return None
        published = date.fromisoformat(panel["date"]) if panel.get("date") else None
        return panel["name"], count, profile, published

    def header(self, profile, name):
        identifier = PROFILE.fullmatch(profile)
        if not identifier:
            return {}
        with self.lock:
            lock = self.profile_locks.setdefault(profile, Lock())
        with lock:
            if profile not in self.headers:
                self.headers[profile] = self._read(False, "profile:" + identifier[1]) or {}
            header = self.headers[profile]
        if header.get("profile") != profile.rstrip("/") or (name and header.get("name") != name):
            return {}
        return header


def _share_roots(url):
    page = fetch(url)
    for match in re.finditer(r"window\._ROUTER_DATA\s*=\s*|<script[^>]*type=[\"']application/json[\"'][^>]*>\s*", page):
        try:
            obj, _ = json.JSONDecoder().raw_decode(page[match.end():].lstrip())
        except ValueError:
            continue
        yield obj


def _share_metadata(video_id):
    for root in _share_roots(f"https://www.iesdouyin.com/share/video/{video_id}/"):
        stack = [root]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if str(node.get("aweme_id")) == video_id and isinstance(node.get("author"), dict):
                    return node
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    return {}


def _public_age(author):
    for field in ("user_age", "age"):
        value = author.get(field)
        if type(value) is int and 1 <= value <= 105:
            return value
    return None


def _live_profile(profile):
    identifier = PROFILE.fullmatch(profile)[1]
    ages, counts = set(), set()
    try:
        for root in _share_roots(f"https://www.iesdouyin.com/share/user/{identifier}/"):
            stack = [("", root)]
            while stack:
                key, node = stack.pop()
                if not isinstance(node, dict) or "aweme_id" in node:
                    continue
                if node.get("sec_uid") == identifier:
                    age, count = _public_age(node), _count(node.get("follower_count"))
                    if age is not None:
                        ages.add(age)
                    if count is not None:
                        counts.add(count)
                # Homepage recommendations and individual work cards are not an
                # independent confirmation of the profile's own follower total.
                for field in ("loaderData", "data", "user", "userInfo", "user_info", "profile",
                              "userInfoRes", "user_detail", "userDetail", "userData"):
                    if isinstance(node.get(field), dict):
                        stack.append((field, node[field]))
                if key == "loaderData":
                    stack.extend((k, v) for k, v in node.items() if k.startswith(("user_(", "user/")))
    except (ValueError, OSError):
        pass
    return (ages.pop() if len(ages) == 1 else None, counts.pop() if len(counts) == 1 else None)


def _profile_age(profile, name):
    # The search index can corroborate adulthood but has no reliable crawl date.
    try:
        page = _pages("web_fetch_exa", {"urls": [profile], "maxCharacters": 1200}).get(profile, "")
    except (ValueError, OSError):
        return None
    header = page.split("最新作品发布时间", 1)[0].split("## 作品", 1)[0]
    if not re.search(r"^#\s+" + re.escape(name) + r"\s*$", header, re.M):
        return None
    match = re.search(r"^抖音号[：:][^\n]{0,160}?(?<!\d)(\d{1,2})岁(?:\s|$)", header, re.M)
    return int(match[1]) if match else None


def _check(video_id, block, old, now, browser):
    from update_feed import OTHER_STUDY_CITY

    envelope = json.loads(fetch(f"{EMBED_API}?video_id={video_id}"))
    if envelope.get("err_no") == 28003004:
        return None, None
    embed = envelope.get("data") or {}
    caption = embed.get("video_title")
    player = re.escape("https://open.douyin.com/player/video?vid=" + video_id)
    if envelope.get("err_no") != 0 or not isinstance(caption, str) or not re.search(
            "src=[\"']" + player + "(?:&|[\"'])", embed.get("iframe_code") or ""):
        raise ValueError("official original unavailable")
    if (REJECT.search(caption) or OTHER_STUDY_CITY.search(caption)
            or OTHER_PERSON_OR_PAST.search(caption) or MINOR.search(caption)):
        return None, None
    try:
        metadata = _share_metadata(video_id)
    except (OSError, ValueError):
        metadata = {}
    author = metadata.get("author") or embed.get("author") or {}
    author = author if isinstance(author, dict) else {}
    profile = original_profile(metadata) or original_profile(embed)
    name = author.get("nickname")
    count = _count(author.get("follower_count"))
    saw_zero = count == 0
    published = _published(block, metadata)
    poi = metadata.get("poi_info") or embed.get("poi_info") or {}
    city = (poi.get("city_name") or poi.get("city")) if isinstance(poi, dict) else None
    public_age = _public_age(author)
    need_header = not old and _attributes(caption, published, public_age, city) is None
    if count is None or not profile:
        panel = browser.panel(video_id, caption, bool(old), with_profile=need_header)
        if panel:
            panel_name, panel_count, panel_profile, panel_date = panel
            if (not profile or panel_profile == profile) and (not name or panel_name == name):
                name, count, profile = panel_name, panel_count, panel_profile
                published = panel_date or published
                saw_zero |= count == 0
    original_author_profile = profile
    if old and old["authorKey"].startswith("profile:") and profile:
        if old["authorKey"] != "profile:" + profile.rsplit("/", 1)[-1]:
            return None, None
    source = "official"
    observed_at = _stamp(now) if count is not None else None
    # Indexed pages can be older than retrieval time, even when fetched today.
    as_of = now.astimezone(CHINA).date().isoformat() if count is not None else None
    indexed_name, indexed_count, indexed_profile = _metrics(block)
    if _compact(caption) not in _compact(block or "") or (profile and indexed_profile and indexed_profile != profile):
        indexed_count = None
    if old and old.get("author") and indexed_name != old["author"] and not (profile and profile == indexed_profile):
        indexed_count = None
    if indexed_count == 0 and (not name or indexed_name == name):
        saw_zero = True
        profile = profile or indexed_profile
    keep_official = old and old.get("followersSource") == "official" and indexed_count is not None and indexed_count < CAP
    if count is None and indexed_count is not None and not keep_official and (not name or indexed_name == name):
        count, name, source = indexed_count, indexed_name, "indexed"
        profile = profile or indexed_profile
    unchanged = bool(old and _compact(caption) == _compact(old.get("title") or ""))
    if unchanged and not profile and old.get("profileUrl") and PROFILE.fullmatch(old["profileUrl"]):
        profile = old["profileUrl"]
    from_profile = False
    header = {}
    if need_header and original_author_profile and (count is None or count < CAP):
        header = browser.header(original_author_profile, name)
        header_count = _panel_count(header.get("count", ""))
        if header.get("female") is False:
            return None, None
        if header_count is not None and header_count > 0:
            count, source, from_profile, saw_zero = header_count, "official", True, False
            observed_at = _stamp(now)
            as_of = now.astimezone(CHINA).date().isoformat()
        header_age = _public_age(header)
        if header_age is not None and (public_age is None or public_age >= 18):
            public_age = header_age
    if saw_zero and (count is None or count < CAP):
        age, count = browser.profile(profile) if profile else (None, None)
        public_age = age if age is not None else public_age
        from_profile = count is not None
        source = "official"
        observed_at = _stamp(now) if from_profile else None
        as_of = now.astimezone(CHINA).date().isoformat() if from_profile else None
    if count is not None and count >= CAP:
        denied = set((old or {}).get("authorAliases", []))
        if old:
            denied.add(old["authorKey"])
        if profile:
            denied.add("profile:" + profile.rsplit("/", 1)[-1])
        return None, denied
    if public_age is None and profile and not saw_zero and (count is not None or old):
        public_age, _ = browser.profile(profile)
    observed_profile_age = public_age
    profile_evidence = {"profile_female": header.get("female"), "profile_nanjing": header.get("nanjing") is True}
    attrs = _attributes(caption, published, public_age, city, **profile_evidence)
    if not attrs and not old and count is not None and profile and name and public_age is None:
        public_age = _profile_age(profile, name)
        attrs = _attributes(caption, published, public_age, city, **profile_evidence)
    if type(public_age) is int and 0 < public_age < 18:
        denied = set((old or {}).get("authorAliases", []))
        if old:
            denied.add(old["authorKey"])
        if profile:
            denied.add("profile:" + profile.rsplit("/", 1)[-1])
        return None, denied
    # Keep a past editorial verification of the unchanged original and visibly
    # dated subscriber count if its public panel is unavailable on this check.
    if unchanged:
        declared = _stated_age_range(normalize("NFKC", caption), published)
        if declared is not None and not 18 <= declared[0] <= declared[1] <= 105:
            return None, None
        student, young = attrs or (False, False)
        prior_young = old.get("age18To20") is True and (declared is None or declared[1] <= 20)
        attrs = (student or old.get("student") is True, young or prior_young)
        if count is None:
            count, source, as_of = _count(old.get("followers")), old.get("followersSource"), old.get("followersAsOf")
            observed_at = old.get("followersCheckedAt")
            from_profile = old.get("followersFromProfile") is True
        name = name or old.get("author")
    if count is None or count >= CAP or (count == 0 and not from_profile) or attrs is None:
        return None, None
    if not profile and name and not old:
        # A nickname alone cannot identify an author. Require both the original
        # title in their published works and the exact matching profile heading.
        for url, content in search(f'site:www.douyin.com/user/ "{name}" "{caption[:22]}"').items():
            if (PROFILE.fullmatch(url) and re.search(r"^#\s+" + re.escape(name) + r"\s*$", content, re.M)
                    and len(caption) >= 14 and caption in content):
                profile = url.rstrip("/")
                break
    key = "profile:" + profile.rsplit("/", 1)[-1] if profile else None
    if not old and not key:
        return None, None
    post = {"id": video_id, "title": caption, "authorKey": old["authorKey"] if old else key,
            "author": name or "", "followers": count, "followersSource": source,
            "student": attrs[0], "age18To20": attrs[1], "addedAt": (old or {}).get("addedAt") or _stamp(now)}
    if as_of:
        post["followersAsOf"] = as_of
    if observed_at:
        post["followersCheckedAt"] = observed_at
    if from_profile:
        post["followersFromProfile"] = True
    if profile:
        post["profileUrl"] = profile
    if observed_profile_age is not None:
        post["profileAge18To20"] = 18 <= observed_profile_age <= 20
        post["profileAgeCheckedAt"] = _stamp(now)
    aliases = set((old or {}).get("authorAliases", []))
    if key and post["authorKey"] != key:
        aliases.add(key)
    if aliases:
        post["authorAliases"] = sorted(aliases)
    return post, None


def refresh_preferred(previous, now, links=None, *, campus_links=(), campus_search_links=()):
    """Fetch candidate works, recheck known authors, and keep independent failures isolated."""
    known = {p["id"]: p for p in previous.get("posts", [])}
    recent = dict.fromkeys(previous.get("recentChecks", []))
    documents = {}
    if links:
        targets = [m[1] for link in links if (m := ORIGINAL_URL.fullmatch(link))]
    else:
        from update_feed import SCHOOLS, douyin_id

        local = now.astimezone(CHINA)
        slot = local.date().toordinal() * 2 + (local.hour >= 12)
        queried = 0
        groups = []
        for phrase in (QUERIES[slot % len(QUERIES)], f"{SCHOOLS[slot % len(SCHOOLS)]} 女大学生 校园日常 vlog"):
            try:
                found = search(f"site:www.douyin.com/video/ {phrase} {local.year}")
                group = []
                for url, document in found.items():
                    vid = douyin_id(url)
                    if vid:
                        group.append(vid)
                        documents.setdefault(VIDEO + vid, document)
                groups.append(group)
                queried += 1
            except (OSError, ValueError) as exc:
                print(f"Preferred discovery unavailable: {exc}", file=sys.stderr)
                if isinstance(exc, _IndexLimited):
                    break
        groups.append([vid for url in campus_search_links if (vid := douyin_id(url))])
        catalog = list(dict.fromkeys(vid for url in campus_links if (vid := douyin_id(url)) and vid not in known))
        if catalog:
            start = slot * 4 % len(catalog)
            groups.append(catalog[start:] + catalog[:start])
        targets = _select_candidates(groups, known, documents, recent)
        if not queried and not targets:
            raise RuntimeError("Preferred discovery unavailable and no campus candidates to inspect")

    ids = list(known)
    if ids:
        offset = (now.date().toordinal() * 2 + (now.hour >= 12)) * 8 % len(ids)
        ids = (ids[offset:] + ids[:offset])[:8]
    new_ids = [i for i in dict.fromkeys(targets) if i not in known][:NEW_WORK_LIMIT]
    ids += new_ids
    if ids:
        try:
            # Full original pages can expose the author panel omitted by search snippets.
            pages = _pages("web_fetch_exa", {"urls": [VIDEO + i for i in ids], "maxCharacters": 12000})
            for url, page in pages.items():
                if _metrics(page)[1] is not None or url not in documents:
                    documents[url] = page
        except (OSError, ValueError):
            pass
    identity = {alias: row["authorKey"] for row in known.values() for alias in row.get("authorAliases", [])}
    excluded_authors = set()
    browser = PublicBrowser()
    ok = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {i: pool.submit(_check, i, documents.get(VIDEO + i, ""), known.get(i), now, browser) for i in ids}
        for i, job in jobs.items():
            try:
                row, drop_author = job.result()
            except (OSError, ValueError) as exc:
                print(f"Preferred verification {i}: {exc}", file=sys.stderr)
                continue
            ok += 1
            if drop_author:
                excluded_authors.update(drop_author)
            if row:
                known[i] = row
            else:
                known.pop(i, None)
    if not links:
        # A failing endpoint still spent a slot. Let never-tried works go first
        # next time, and retry earlier attempts when no fresher candidates remain.
        for i in new_ids:
            token = _fingerprint(i)
            recent.pop(token, None)
            recent[token] = None
    if ids and not ok and not links and new_ids:
        print("::warning::No preferred candidate could be verified; saved only the candidate rotation.", file=sys.stderr)
        return {**previous, "posts": previous.get("posts", []), "recentChecks": list(recent)[-RECENT_CHECK_LIMIT:]}
    if ids and not ok:
        raise RuntimeError("No preferred candidate could be verified")
    # Prefer the historical identity when a previously archived creator gains a
    # canonical profile. Gather aliases before removing works from a denied author.
    identity.update({alias: row["authorKey"] for row in known.values() for alias in row.get("authorAliases", [])})
    denied = {identity.get(k, k) for k in excluded_authors}
    aliases_by_key = {}
    for alias, key in identity.items():
        aliases_by_key.setdefault(key, set()).add(alias)
    posts = []
    for post in known.values():
        key = identity.get(post["authorKey"], post["authorKey"])
        if key not in denied:
            merged = {**post, "authorKey": key}
            if key in aliases_by_key:
                merged["authorAliases"] = sorted(aliases_by_key[key])
            posts.append(merged)
    # A fresh account-level measurement also applies to that author's other
    # works, even if one of the original pages temporarily failed to load.
    profile_ages = {}
    for p in [*previous.get("posts", []), *posts]:
        stamp = p.get("profileAgeCheckedAt")
        if type(p.get("profileAge18To20")) is not bool or not isinstance(stamp, str):
            continue
        try:
            observed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if stamp != _stamp(observed) or observed > now:
            continue
        key = identity.get(p["authorKey"], p["authorKey"])
        # On a tie prefer the outside-range observation conservatively.
        age = (stamp, not p["profileAge18To20"])
        profile_ages[key] = max(profile_ages.get(key, age), age)
    latest = {}
    for p in posts:
        if p.get("followersSource") != "official" or not p.get("followersAsOf"):
            continue
        confirmed = p.get("followersFromProfile") is True
        if p["followers"] == 0 and not confirmed:
            continue
        observation = (p["followersAsOf"], p.get("followersCheckedAt", ""), confirmed, p["followers"])
        latest[p["authorKey"]] = max(latest.get(p["authorKey"], observation), observation)
    for p in posts:
        if p["authorKey"] in profile_ages:
            p["profileAgeCheckedAt"], outside_range = profile_ages[p["authorKey"]]
            p["profileAge18To20"] = not outside_range
        else:
            p.pop("profileAge18To20", None)
            p.pop("profileAgeCheckedAt", None)
        if p["authorKey"] in latest:
            p["followersAsOf"], observed_at, confirmed, p["followers"] = latest[p["authorKey"]]
            if confirmed:
                p["followersFromProfile"] = True
            else:
                p.pop("followersFromProfile", None)
            if observed_at:
                p["followersCheckedAt"] = observed_at
            p["followersSource"] = "official"
    posts = [p for p in posts if p["followers"] != 0 or p.get("followersFromProfile") is True]
    result = {"checkedAt": _stamp(now), "posts": sorted(posts, key=lambda p: p["id"], reverse=True)}
    if recent:
        result["recentChecks"] = list(recent)[-RECENT_CHECK_LIMIT:]
    return result
