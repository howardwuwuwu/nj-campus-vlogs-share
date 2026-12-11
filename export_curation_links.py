"""Verify local Douyin Curation Assistant candidates for the Pages workflow."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from update_dating import ORIGINAL_URL
from update_preferred import PROFILE, VIDEO, refresh_preferred


def keyword_links(directory):
    path = directory / "douyin_curation_assistant.db"
    if not path.is_file():
        print("未找到工作台 SQLite 数据库。", file=sys.stderr)
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='works'").fetchone():
            print("工作台尚未建立作品表。", file=sys.stderr)
            return []
        rows = db.execute("""
            SELECT json_extract(json, '$.workUrl') FROM works
            WHERE json_valid(json) AND json_extract(json, '$.discoverySource') = 'keyword'
              AND instr(json_extract(json, '$.keywordSource'), '南京') > 0
            ORDER BY updatedAt DESC, id
        """)
        return [row[0] for row in rows]


def supplementary_links(directory):
    path = directory / "nanjing-search.json"
    if not path.is_file():
        print("尚无本地补充搜索文件。", file=sys.stderr)
        return []
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict) or not isinstance(result.get("query"), str):
        raise ValueError("补充搜索文件缺少查询词")
    if "南京" not in result["query"]:
        print("补充文件的查询词未包含南京。", file=sys.stderr)
        return []
    if result.get("status") != "ok":
        messages = {"verification_required": "搜索页要求验证", "login_required": "搜索页要求登录",
                    "no_results": "搜索页未找到结果", "unavailable": "本次搜索暂不可用"}
        print("补充搜索：" + messages.get(result.get("status"), "缺少成功状态") + "。", file=sys.stderr)
        return []
    if not isinstance(result.get("links"), list):
        raise ValueError("补充搜索文件缺少原片链接列表")
    return result["links"]


def verified_links(directory, previous, now):
    seen_ids = {post["id"] for post in previous}
    seen_authors = set()
    for post in previous:
        seen_authors.add(post["authorKey"])
        seen_authors.update(post.get("authorAliases", []))
        profile = PROFILE.fullmatch(post.get("profileUrl") or "")
        if profile:
            seen_authors.add("profile:" + profile[1])
    candidates = []
    for read in (keyword_links, supplementary_links):
        try:
            links = read(directory)
        except (sqlite3.Error, OSError, ValueError) as exc:
            print(f"工作台来源读取失败：{exc}", file=sys.stderr)
            continue
        for link in links:
            match = ORIGINAL_URL.fullmatch(link) if isinstance(link, str) else None
            if match and match[1] not in seen_ids:
                candidates.append(VIDEO + match[1])
                seen_ids.add(match[1])
    if not candidates:
        print("没有待核验的南京新作品。", file=sys.stderr)
        return []

    # The library verifier and one workflow dispatch both accept twelve new works.
    accepted = []
    for start in range(0, len(candidates), 12):
        batch = candidates[start:start + 12]
        try:
            result = refresh_preferred({"posts": []}, now, links=batch)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"此批原片暂时无法核验：{exc}", file=sys.stderr)
            continue
        for post in result["posts"]:
            identities = {post["authorKey"], *post.get("authorAliases", []), "work:" + post["id"]}
            if identities.isdisjoint(seen_authors):
                accepted.append(VIDEO + post["id"])
            seen_authors.update(identities)
            if len(accepted) == 12:
                return accepted
    if not accepted:
        print("此次没有核验通过的新作者作品。", file=sys.stderr)
    return accepted


def main():
    parser = argparse.ArgumentParser(description="核验工作台南京作品，输出可交给 GitHub Actions 的原片链接。")
    parser.add_argument("directory", type=Path, help="工作台的 jsonData 目录")
    args = parser.parse_args()
    library = Path(__file__).with_name("videos.json")
    previous = json.loads(library.read_text(encoding="utf-8"))["preferred"]["posts"]
    links = verified_links(args.directory, previous, datetime.now(timezone.utc))
    if links:
        print(" ".join(links))


if __name__ == "__main__":
    main()
