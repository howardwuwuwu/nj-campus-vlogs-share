"""Refresh recent first-person dating posts from original public Douyin captions."""

import json
import re
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from urllib.error import URLError
from urllib.request import Request, urlopen

CHINA = timezone(timedelta(hours=8))
MAX_AGE_DAYS = 180
EMBED_API = "https://open.douyin.com/api/douyin/v1/video/get_iframe_by_video"
SEARCH_API = "https://mcp.exa.ai/mcp"
QUERIES = (
    '南京 "我想找" 对象 我今年 岁 南京同城 脱单',
    '南京 本人 女生 大学生 真诚找对象 交友脱单',
    '南京 单身 自我介绍 想脱单 我在南京 征友',
)
ORIGINAL_URL = re.compile(r"https://(?:www\.)?douyin\.com/video/(\d{19})/?(?:[?#]\S*)?$")
# These are declarations in the body. Hashtags and the search index never prove attributes.
PERSONAL = r"(?:本人|我)"
CLAUSE = r"(?:^|[，,。！!；;、\s])"
END = r"(?=$|[，,。！!；;、\s])"
PARTNER = r"(?:对象|男朋友|女朋友|男友|女友)"
ACTION = (r"脱单|求脱单|征[婚友]|找(?:到|个|一[个位])?(?:合适的|同城的|靠谱的|可以认真交往的)?"
          + PARTNER + r"|谈(?:一场|个|一段)?(?:认真的|甜甜的)?恋爱")
INTENT = re.compile(
    r"(?:" + PERSONAL + r"(?:在南京(?:工作|上学|上大学|生活)?)?(?:现在|也|真的|是来|这次|来|发帖|打算|准备|想要?|希望|在这[里儿]?|要|认真|真心|真诚){0,5}"
    r"|" + CLAUSE + r"(?:想要?|想要?认真|想要?真心|打算|希望|在线|真诚|真心|认真))(?P<action>" + ACTION + r")"
)
NANJING = r"南京(?:市)?(?!市|(?:[东南西北中]?路|[东南西北]?街|大道|旅游|旅行|出差|游玩|玩))"
STUDY = r"(?:上大学|读大学|读本科|读研|读大[一二三四]|读研[一二三]|读博)"
LOCATION = re.compile(
    r"(?:现居(?:住[在于]?)?|目前(?:住在|居住在|在)|常住(?:地[：:]?)?|坐标[：:]?|居住在|生活在|定居(?:在)?|人在|我(?:现在|一直|也)?在)" + NANJING
    + r"|" + CLAUSE + r"在" + NANJING + r"(?:生活|工作|上班|上学|" + STUDY + r")"
    + r"|(?:IP属地|作品定位|发布于)[：:\s]*" + NANJING + END, re.I)
EXCLUDE = re.compile(
    r"投稿|代发|转发|搬运|(?:同事|同学|舍友|室友|朋友|闺蜜|网友|小姐姐|小哥哥|她|他)(?:告诉我|说|表示)|替(?:人|朋友|闺蜜)|帮.{0,8}(?:脱单|征[婚友]|找对象|找[男女]朋友)|代.{0,3}(?:征婚|相亲)|"
    r"红娘|婚介|婚恋平台|相亲墙|脱单墙|交友群|脱单群|私信.{0,6}(?:报名|领取|登记|推荐)|"
    r"联系方式|微信|加微|v信|vx|粉丝群|二维码|1[3-9]\d{9}|"
    r"高中生|中学生|未成年|剧情|台词|演绎|段子|已经脱单|已脱单|已婚|有[男女]朋友了|"
    r"拒绝私信|不(?:接受|接|回)私信|勿扰|别(?:私信|联系)|请勿(?:私信|联系)|谢绝(?:私信|交友|征友)|不(?:再|是来|是想|想|要|打算|考虑)(?:再|来|要|找个)?(?:征[婚友]|找.{0,6}(?:对象|[男女]朋友)|脱单|谈恋爱)|"
    r"(?:即将|可能|打算|准备|计划|如果|曾经|以前|当时|之前).{0,6}(?:在南京|居南京|住南京)|"
    r"(?:来|去|到)南京(?:市)?(?:旅游|玩|出差)|离开南京|搬离南京|搬出南京", re.I)
AGE = re.compile(PERSONAL + r"(?:今年|现在|目前|刚满|已满|年龄[：:]?|是)?\s*(\d{2})\s*(?:周岁|岁)(?!的?时候|时|那年|那时候|以下|以上)")
CLAUSE_AGE = re.compile(CLAUSE + r"(?:今年|刚满|已满|年龄[：:]?)?(\d{2})\s*(?:周岁|岁)(?:女生|男生)?" + END)
BIRTH = re.compile(PERSONAL + r"(?:是|出生于|出生在)?\s*((?:19|20)\d{2})年(?:出生|生|的)")
WOMAN = re.compile(PERSONAL + r"(?:自己)?(?:今年|现在)?(?:\d{2}(?:周岁|岁)[，、\s]*)?(?:是|是个|是一名|是一个|性别[：:]?)?女(?:大学生|研究生|生|孩|士|性|(?=$|[\s，。；、]))")
STUDENT_ROLE = r"(?:女?大学生|本科生|研究生|在校大学生|大[一二三四]学生|研[一二三]学生)"
STUDENT = re.compile(PERSONAL + r"(?:现在|目前)?(?:是|是个|是一名|是一个|在读)?"
                     + STUDENT_ROLE + r"|" + CLAUSE + r"(?:在读|在校)?" + STUDENT_ROLE + END
                     + r"|在南京(?:市)?" + STUDY)
CLAUSE_WOMAN = re.compile(CLAUSE + r"(?:女|女生|女大学生|女研究生)" + END)
PAST = re.compile(r"以前|当时|当初|当年|那时|当我|曾经|如果我|等我|当你|假如|假设")
FIND_PREFERENCE = re.compile(r"(?:择偶(?:要求|标准)|理想型|对象要求|对[对另]方要求|对方(?:最好|需要|要求|是)|希望(?:对方|你)|要求(?:对方|你)|想找(?:一[个位]|个)?(?:年龄|\d{2}岁)|想认识(?:一[个位]|个)?(?:年龄|\d{2}岁))[：:]?")


def attributes(caption, published, today, city_from_poi=False):
    if not 0 <= (today - published).days < MAX_AGE_DAYS:
        return None
    # A tag such as #南京同城 or #想脱单 describes a topic, not the speaker.
    if EXCLUDE.search(caption):
        return None
    caption = re.sub(r"#[^\s#]+", " ", caption)
    caption = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"', " ", caption)
    if PAST.search(caption):
        return None
    self_text = FIND_PREFERENCE.split(caption, maxsplit=1)[0]
    intent = INTENT.search(self_text)
    if not re.search(PERSONAL, self_text) or not intent or not (city_from_poi or LOCATION.search(self_text)):
        return None
    own_ages = [int(match[1]) for pattern in (AGE, CLAUSE_AGE) for match in pattern.finditer(self_text)]
    ages = [(age, age) for age in own_ages]
    for match in BIRTH.finditer(self_text):
        upper = published.year - int(match[1])
        ages.append((upper - 1, upper))
    if not ages or any(lo < 18 or hi > 110 for lo, hi in ages):
        return None
    if max(lo for lo, _ in ages) > min(hi for _, hi in ages):
        return None
    lower, upper = max(lo for lo, _ in ages), min(hi for _, hi in ages)
    action = intent["action"]
    if re.search(r"男朋友|男友", action):
        interest = "想找男朋友"
    elif re.search(r"女朋友|女友", action):
        interest = "想找女朋友"
    elif "征婚" in action:
        interest = "本人征婚"
    elif "征友" in action:
        interest = "公开征友"
    else:
        interest = "想找对象"
    woman = bool(WOMAN.search(self_text) or CLAUSE_WOMAN.search(self_text))
    return {"interest": interest, "student": bool(STUDENT.search(self_text)),
            "woman18To20": woman and lower >= 18 and upper <= 20}


def fetch(url, payload=None):
    headers = {"User-Agent": "Nanjing-Douyin-Feed/1.0"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    request = Request(url, data=body, headers=headers)
    try:
        response = urlopen(request, timeout=12)
    except URLError as error:
        # The embed host occasionally closes the connection during its TLS handshake.
        if payload is not None or not url.startswith(EMBED_API + "?") or not isinstance(
                error.reason, (ssl.SSLEOFError, ConnectionResetError)):
            raise
        response = urlopen(request, timeout=12)
    with response:
        return response.read().decode("utf-8")


def search_dates(raw):
    if raw.lstrip().startswith("{"):
        response = json.loads(raw)
    else:
        response = next((json.loads(line[5:].strip()) for line in raw.splitlines()
                         if line.startswith("data:") and '"result"' in line), {})
    result = response.get("result")
    if not isinstance(result, dict) or result.get("isError") or not isinstance(result.get("content"), list):
        raise ValueError("search response was unsuccessful")
    found = {}
    for item in result["content"]:
        if item.get("type") != "text":
            continue
        for block in re.split(r"\n(?=Title: )", item.get("text", "")):
            link = re.search(r"^URL: (\S+)\s*$", block, re.M)
            original = ORIGINAL_URL.fullmatch(link[1]) if link else None
            # Use the explicit publication line from the indexed original page.
            stamp = re.search(r"^\s*发布时间[：:]\s*(\d{4}-\d\d-\d\d)\s+\d\d:\d\d", block, re.M)
            if original and stamp:
                video_id = original[1]
                published = date.fromisoformat(stamp[1])
                # The creation bits only flag mismatched snippets; they never supply dates.
                created = datetime.fromtimestamp(int(video_id) >> 32, CHINA).date()
                if abs((created - published).days) <= 1:
                    found[video_id] = published
    return found


def discover(today):
    found = {}
    for query in QUERIES:
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "web_search_exa", "arguments": {
                "query": f"site:www.douyin.com/video/ {query} {today.year}",
                "objective": "Find original recent first-person dating invitations by adults living or studying in Nanjing. Return original Douyin video URLs and the publication time from each original page. Exclude agencies, reposts, and social commentary.",
                "numResults": 12}}}
        found.update(search_dates(fetch(SEARCH_API, payload)))
    return found


def original_profile(data):
    author = data.get("author")
    author = author if isinstance(author, dict) else {}
    sec_uid = author.get("sec_uid")
    if isinstance(sec_uid, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,160}", sec_uid):
        return f"https://www.douyin.com/user/{sec_uid}"
    for value in [author.get("profile_url"), data.get("author_profile_url"), data.get("author_url")]:
        if isinstance(value, str) and re.fullmatch(r"https://www\.douyin\.com/user/[A-Za-z0-9_-]{8,160}/?", value):
            return value.rstrip("/")
    return None


def check_post(video_id, published, today):
    response = json.loads(fetch(f"{EMBED_API}?video_id={video_id}"))
    if response.get("err_no") == 28003004:
        return None
    if response.get("err_no") != 0:
        raise ValueError("public embed lookup failed")
    data = response.get("data", {})
    player = "https://open.douyin.com/player/video?vid=" + video_id
    caption = data.get("video_title")
    if not isinstance(caption, str) or not re.search(r"src=[\"']" + re.escape(player) + r"(?:&|[\"'])", data.get("iframe_code", "")):
        raise ValueError("missing original caption or official player")
    # Standard embeds often omit author and POI. Only use metadata explicitly tied
    # to the original work, never the language, copyright region or a search snippet.
    poi = data.get("poi_info") or data.get("poi")
    poi_city = (poi.get("city_name") or poi.get("city")) if isinstance(poi, dict) else None
    flags = attributes(caption, published, today, city_from_poi=poi_city in ("南京", "南京市"))
    if flags is None:
        return None
    post = {"id": video_id, "publishedAt": published.isoformat(), **flags}
    profile = original_profile(data)
    if profile:
        post["profileUrl"] = profile
    return post


def refresh_dating(previous, now):
    """Return a full refreshed index. A failed request leaves persistence to the caller."""
    today = now.astimezone(CHINA).date()
    existing = previous.get("posts", [])
    found = discover(today)
    # Recheck previously admitted posts, including opt-outs, edited captions and removals.
    for post in existing:
        if not re.fullmatch(r"\d{19}", post["id"]):
            raise ValueError("invalid id in existing index")
        found[post["id"]] = date.fromisoformat(post["publishedAt"])
    eligible = [(video_id, when) for video_id, when in found.items()
                if 0 <= (today - when).days < MAX_AGE_DAYS]
    eligible.sort(key=lambda row: (row[1], row[0]), reverse=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(check_post, video_id, published, today) for video_id, published in eligible]
        verified = [future.result() for future in futures]
    posts = [post for post in verified if post is not None]
    return {"checkedAt": now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "posts": posts}


if __name__ == "__main__":
    try:
        print(json.dumps(refresh_dating({}, datetime.now(timezone.utc)), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"Dating index refresh failed: {exc}")
