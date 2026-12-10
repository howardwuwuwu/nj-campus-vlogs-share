"""Find public Douyin links, verify original captions, and append matching videos."""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cohort import classify


LIBRARY = Path(__file__).with_name('videos.json')
SEARCH_URL = 'https://mcp.exa.ai/mcp'
EMBED_API = 'https://open.douyin.com/api/douyin/v1/video/get_iframe_by_video'
SCHOOLS = (
    '南京大学', '东南大学', '南京师范大学', '南京艺术学院', '河海大学', '南京理工大学',
    '南京航空航天大学', '南京农业大学', '南京邮电大学', '南京工业大学', '南京信息工程大学',
    '南京林业大学', '南京医科大学', '南京中医药大学', '南京审计大学', '南京财经大学',
    '中国药科大学', '南京晓庄学院', '金陵科技学院', '南京工程学院', '南京传媒学院',
)
TOPICS = re.compile(
    r'vlog|校园[日生]|上学日记|上课日记|大学[生日]|女大日常|'
    r'学习日常|自习日常|图书馆日常|宿舍日常|食堂日常', re.IGNORECASE
)
OFF_TOPIC = re.compile(
    r'招生|报考|备考攻略|报志愿|考研辅导|专接本|学业规划|选校|上班日常|'
    r'直播带货|论文教程|丹阳校区|苏州校区|常州校区|无锡校区'
)
NANJING_TAG = re.compile(r'#南京(?=$|[\s#，。！、｜|])')
CAMPUS_CONTEXT = re.compile(r'大学|校园|在校|宿舍|早八|上课')
POST_ID = re.compile(r'[0-9]{19}')
CANONICAL_PATH = re.compile(r'/(?:share/|m/)?video/([0-9]{19})/?')
OBJECTIVE = (
    'Return original public individual Douyin video pages at www.douyin.com/video/<id>. '
    'Find Nanjing campus vlogs whose original captions describe the female student as a first- or '
    'second-year undergraduate (大一 or 大二) or explicitly state she is 18, 19 or 20. '
    'Exclude graduate and upper-year students, uncertain demographics, ads and other cities.'
)


def request(url, payload=None):
    args = ['curl', '-4', '--http1.1', '-fsS', '--connect-timeout', '6', '--max-time', '20']
    if payload is not None:
        args += ['-H', 'Content-Type: application/json', '-H',
                 'Accept: application/json, text/event-stream', '--data-binary', '@-']
    result = subprocess.run(args + [url], input=payload, capture_output=True,
                            text=True, encoding='utf-8', check=True)
    return result.stdout


def douyin_id(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme != 'https' or parts.username or parts.password or parts.port
                or parts.hostname not in {'douyin.com', 'www.douyin.com', 'm.douyin.com',
                                          'jingxuan.douyin.com', 'www.iesdouyin.com'}):
            return None
    except ValueError:
        return None
    direct_match = CANONICAL_PATH.fullmatch(parts.path)
    if direct_match:
        return direct_match[1]
    for name in ('modal_id', 'vid'):
        candidate = parse_qs(parts.query).get(name, [''])[0]
        if POST_ID.fullmatch(candidate):
            return candidate
    return None


def read_search_results(raw):
    if raw.lstrip().startswith('{'):
        message = json.loads(raw)
    else:
        # The public streaming endpoint emits a JSON-RPC response in its data event.
        message = next((json.loads(line[6:]) for line in raw.split('\n')
                        if line.startswith('data: ') and '"id":' in line), {})
    result = message.get('result')
    if not isinstance(result, dict) or result.get('isError') or message.get('error'):
        raise ValueError('Search provider returned an unsuccessful response')
    structured = result.get('structuredContent', {}).get('results')
    if isinstance(structured, list):
        return [row.get('url') for row in structured if isinstance(row, dict)]
    text = '\n'.join(item.get('text', '') for item in result.get('content', [])
                     if item.get('type') == 'text')
    return re.findall(r'^URL: (https://\S+)', text, flags=re.MULTILINE)


def discover(now):
    # Search city-wide captions too, since some creators tag Nanjing without naming their school.
    local_now = now.astimezone(timezone(timedelta(hours=8)))
    session = local_now.date().toordinal() * 2 + (local_now.hour >= 12)
    slot = session * 2
    schools = [SCHOOLS[(slot + offset) % len(SCHOOLS)] for offset in range(2)]
    year_term = ('大一女生', '大二女生')[session % 2]
    city_term = ('大一女生', '大二文科女', '18岁女大学生', '19岁女大学生', '20岁女大学生')[session % 5]
    age = 18 + session % 3
    queries = [
        f'site:www.douyin.com/video/ 南京 {city_term} 校园日常 Vlog 早八 宿舍 上课',
        f'site:www.douyin.com/video/ {schools[0]} {year_term} 校园日常 Vlog {local_now.year}',
        f'site:www.douyin.com/video/ {schools[1]} {age}岁 女大学生 校园日常 Vlog {local_now.year}',
    ]
    urls = []
    successful = 0
    for query in queries:
        payload = json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': 'web_search_exa', 'arguments': {
                'query': query, 'objective': OBJECTIVE, 'numResults': 18,
            }},
        })
        try:
            urls.extend(read_search_results(request(SEARCH_URL, payload)))
            successful += 1
        except (subprocess.CalledProcessError, ValueError) as exc:
            print(f'Search failed for one query: {exc}', file=sys.stderr)
    if not successful:
        raise RuntimeError('No search query completed successfully; library files were not changed')
    print(f'Searched Nanjing and {", ".join(schools)}. Search results: {len(urls)}.')
    return urls


def verified_post(video_id):
    data = json.loads(request(f'{EMBED_API}?video_id={video_id}'))
    if data.get('err_no') == 28003004:  # Official error for a non-public video.
        return None
    if data.get('err_no') != 0:
        raise ValueError(f'Embed API returned {data.get("err_no")}')
    fields = data.get('data', {})
    title = fields.get('video_title')
    iframe = fields.get('iframe_code')
    expected_player = f'https://open.douyin.com/player/video?vid={video_id}'
    if (not isinstance(title, str) or not isinstance(iframe, str)
            or not re.search(rf'src=["\']{re.escape(expected_player)}(?:&|["\'])', iframe)):
        return None
    title = ' '.join(title.split())
    cohort = classify(title)
    school = campus_label(title)
    if not cohort or not school:
        return None
    return {'id': video_id, 'title': title, 'tag': school, 'cohort': cohort,
            'url': f'https://www.douyin.com/video/{video_id}', 'source': 'auto'}


def campus_label(title):
    if not TOPICS.search(title) or OFF_TOPIC.search(title):
        return None
    schools = [school for school in SCHOOLS if school in title]
    if len(schools) == 1:
        return schools[0]
    if not schools and NANJING_TAG.search(title) and CAMPUS_CONTEXT.search(title):
        return '南京高校'
    return None


def update_library(now, links):
    library = json.loads(LIBRARY.read_text(encoding='utf-8'))
    videos = library.get('videos')
    if not isinstance(videos, list) or any(not isinstance(video, dict) for video in videos):
        raise ValueError('videos.json must contain a videos array of records')
    existing = {douyin_id(video.get('url')) for video in videos}
    existing.update(str(video.get('id')) for video in videos)
    urls = links if links else discover(now)
    candidates = {video_id for url in urls for video_id in [douyin_id(url)]
                  if video_id and video_id not in existing}
    if not links:
        # The high bits correlate with creation time. Use them only to screen out stale
        # search results and sort candidates, never as a verified date on the public page.
        earliest = int((now - timedelta(days=365)).timestamp())
        latest = int((now + timedelta(days=1)).timestamp())
        candidates = {video_id for video_id in candidates
                      if earliest <= (int(video_id) >> 32) <= latest}
    new = []
    checked = 0
    for video_id in sorted(candidates, key=int, reverse=True)[:24]:
        try:
            post = verified_post(video_id)
            checked += 1
        except (subprocess.CalledProcessError, ValueError) as exc:
            print(f'Could not verify video {video_id}: {exc}', file=sys.stderr)
            continue
        if post:
            new.append(post)
        if len(new) == 4:
            break
    if candidates and not checked:
        raise RuntimeError('Could not verify any candidates; library files were not changed')
    if new:
        stamp = now.isoformat(timespec='seconds').replace('+00:00', 'Z')
        for post in new:
            post['addedAt'] = stamp
        library['videos'] = new + videos
        library['updatedAt'] = stamp
        pending = LIBRARY.with_suffix('.json.tmp')
        pending.write_text(json.dumps(library, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        pending.replace(LIBRARY)
    print(f'New candidates: {len(candidates)}. Checked: {checked}. Added: {len(new)}.')


if __name__ == '__main__':
    try:
        update_library(datetime.now(timezone.utc), os.environ.get('VIDEO_LINKS', '').split())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
