"""Find public Douyin links, verify original captions, and append matching videos."""

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cohort import is_age_18_to_20_female
from update_dating import refresh_dating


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
    r'vlog|校园[日生]|上学日记|上课日记|大学[生日]|女大日常|日常生活|'
    r'读研日常|研究生日常|学习日常|自习日常|图书馆日常|宿舍日常|食堂|开学|返校|暑期学校',
    re.IGNORECASE,
)
OFF_TOPIC = re.compile(
    r'招生|报考|备考攻略|报志愿|高考|志愿填报|考研辅导|专接本|学业规划|选校|上班日常|'
    r'直播带货|论文教程|搬运|受害|悬疑案件|教资培训|高中生|初中生|小学生|'
    r'丹阳校区|苏州校区|常州校区|无锡校区|淮安校区|镇江校区'
)
NANJING_CONTEXT = re.compile(
    r'#南京(?:市)?(?=$|[\s#，。！、｜|])|'
    r'南京(?:市)?(?:上大学|上学|上课|读大学|读大[一二三四五]|读本科|读研|'
    r'念大学|念书|读书|求学|的?(?:大学生|女大学生|本科生|研究生|女大|高校|校园|校区))|'
    r'(?:大学生|本科生|研究生|女大)(?:在南京(?:市)?|南京(?:市)?(?:一日|一天|日常|校园))'
)
OTHER_STUDY_CITY = re.compile(
    r'在(?:苏州|无锡|常州|镇江|扬州|南通|盐城|连云港|泰州|宿迁|淮安|徐州|上海|杭州|合肥)'
    r'(?:市)?(?:上学|上大学|读大学|读本科|读研)'
)
COLLEGE_CONTEXT = re.compile(
    r'大学|高校|本科|研究生|读研|女大|研[一二三四]|大[一二三四五](?![些串片口批堆])'
)
CAMPUS_CONTEXT = re.compile(
    r'大学生|大学牲|女大|校园|在校|宿舍|寝室|舍友|早八|上学|上课|下课|新生|返校|开学|食堂|'
    r'读研|研究生|研[一二三]|大[一二三四五]|暑期学校|选课|实验室|自习|军训|课程'
)
SCHOOL_ALIASES = {
    '南艺': '南京艺术学院', '南理工': '南京理工大学', '南邮': '南京邮电大学',
    '南航': '南京航空航天大学', '南农': '南京农业大学', '南林': '南京林业大学',
}
POST_ID = re.compile(r'[0-9]{19}')
CANONICAL_PATH = re.compile(r'/(?:share/|m/)?video/([0-9]{19})/?')
OBJECTIVE = (
    'Return original public individual Douyin video pages at www.douyin.com/video/<id>. '
    'Find first-person daily life or study vlogs by university students in Nanjing, at any year '
    'or degree level. Look for original captions explicitly saying the creator studies in '
    'Nanjing, even if no university is named. When asked for an age, prioritize explicit '
    'self-reported ages. Exclude advertisements, reposts and other cities.'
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
    # Reserve one query for people who describe studying in Nanjing without naming a school.
    local_now = now.astimezone(timezone(timedelta(hours=8)))
    session = local_now.date().toordinal() * 2 + (local_now.hour >= 12)
    slot = session * 2
    schools = [SCHOOLS[(slot + offset) % len(SCHOOLS)] for offset in range(2)]
    city_phrase = ('在南京上学', '在南京上大学', '南京大学生的一天', '在南京读研')[session % 4]
    age = 18 + session % 3
    queries = [
        f'site:www.douyin.com/video/ {city_phrase} 大学生 校园日常 Vlog',
        f'site:www.douyin.com/video/ {schools[0]} {schools[1]} 大学生 读研 校园日常 Vlog {local_now.year}',
        f'site:www.douyin.com/video/ 南京 {age}岁 女大学生 校园日常 Vlog',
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
    school = campus_label(title)
    if not school:
        return None
    post = {'id': video_id, 'title': title, 'tag': school,
            'url': f'https://www.douyin.com/video/{video_id}', 'source': 'auto'}
    if is_age_18_to_20_female(title):
        post['age18To20Female'] = True
    return post


def campus_label(title):
    if not TOPICS.search(title) or not CAMPUS_CONTEXT.search(title) or OFF_TOPIC.search(title):
        return None
    schools = {school for school in SCHOOLS if school in title}
    for alias, school in SCHOOL_ALIASES.items():
        if re.search(rf'(?:^|[#\s]){alias}(?=$|[\s#·的校园在研大食宿开vV])', title):
            schools.add(school)
    if len(schools) == 1:
        return next(iter(schools))
    if schools:
        return '南京高校'
    if COLLEGE_CONTEXT.search(title) and NANJING_CONTEXT.search(title) and not OTHER_STUDY_CITY.search(title):
        return '南京'
    return None


def write_library(library):
    pending = LIBRARY.with_suffix('.json.tmp')
    pending.write_text(json.dumps(library, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    pending.replace(LIBRARY)


def update_library(now, links, discovered=None):
    library = json.loads(LIBRARY.read_text(encoding='utf-8'))
    videos = library.get('videos')
    if not isinstance(videos, list) or any(not isinstance(video, dict) for video in videos):
        raise ValueError('videos.json must contain a videos array of records')
    existing = {douyin_id(video.get('url')) for video in videos}
    existing.update(str(video.get('id')) for video in videos)
    urls = discovered if discovered is not None else (links or discover(now))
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
        if post and (len(new) < 8 or post.get('age18To20Female')):
            new.append(post)
    if candidates and not checked:
        raise RuntimeError('Could not verify any candidates; library files were not changed')
    if new:
        stamp = now.isoformat(timespec='seconds').replace('+00:00', 'Z')
        for post in new:
            post['addedAt'] = stamp
        library['videos'] = new + videos
        library['updatedAt'] = stamp
        write_library(library)
    print(f'New candidates: {len(candidates)}. Checked: {checked}. Added: {len(new)}.')


def run_updates(now, links):
    from update_preferred import refresh_preferred

    original = json.loads(LIBRARY.read_text(encoding='utf-8'))
    if not isinstance(original.get('videos'), list):
        raise ValueError('videos.json must contain a campus library')
    failures = []
    refreshed_sections = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        campus_search = pool.submit(discover, now) if not links else None

        def campus_search_links():
            if campus_search is not None:
                try:
                    yield from campus_search.result()
                except (OSError, RuntimeError, ValueError):
                    # The campus updater reports this error; the preferred feed has other sources.
                    return

        campus_links = [video['url'] for video in original['videos']
                        if video.get('review') != 'hidden' and douyin_id(video.get('url'))]
        jobs = {'preferred': pool.submit(refresh_preferred, original.get('preferred', {}),
                                         now, links or None, campus_links=campus_links,
                                         campus_search_links=campus_search_links())}
        if not links:
            jobs['dating'] = pool.submit(refresh_dating, original.get('dating', {}), now)
        try:
            update_library(now, links, campus_search.result() if campus_search is not None else None)
        except (OSError, RuntimeError, ValueError) as error:
            failures.append('Campus library: ' + str(error))
        for section, job in jobs.items():
            try:
                refreshed_sections[section] = job.result()
            except (OSError, RuntimeError, ValueError) as error:
                failures.append(f'{section}: {error}')
    if refreshed_sections:
        # Merge after the campus updater has completed its own write.
        current = json.loads(LIBRARY.read_text(encoding='utf-8'))
        current.update(refreshed_sections)
        write_library(current)
        for section, refreshed in refreshed_sections.items():
            print(f"{section}: {len(refreshed['posts'])} works after verification.")
    if len(failures) == 1 + len(jobs):
        raise RuntimeError(' | '.join(failures))
    for message in failures:
        print('::warning::' + message, file=sys.stderr)


if __name__ == '__main__':
    try:
        run_updates(datetime.now(timezone.utc), os.environ.get('VIDEO_LINKS', '').split())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
