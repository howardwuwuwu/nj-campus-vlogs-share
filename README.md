# 南京高校校园日常

校园 Vlog 通过抖音官方播放器嵌入。播放、切换、复制链接和打开原片都在网站上进行，片库由 GitHub 仓库管理。

## 自动更新

GitHub Actions 每天早上 7:17、晚上 7:17（UTC+8）搜索南京高校的校园日常视频。Exa 网页搜索只提供候选链接。程序从抖音官方外嵌接口读取原片标题，检查标题是否明确提到目标学校和校园生活，过滤明显跑题、无法外嵌和重复的链接。每次最多新增 4 条。如果没有符合条件的结果，片库不会增加条目。搜索覆盖取决于公开索引。

新片追加到 `videos.json` 后，同一次工作流会发布 GitHub Pages。观看页每 5 分钟和切回标签页时检查片库。已有新片会加入队列，当前视频继续播放。

在仓库的 **Actions → Update video library and publish → Run workflow** 可以立即运行一次。留空会自动搜索。也可以填完整抖音原片地址，多个链接用空格分隔，仍会按同样的规则核验。

## 维护片库

在 GitHub 中编辑 `videos.json` 的 `videos` 数组，提交到 `main` 后会自动发布。新增记录需要 `id`、`title` 和完整的原片 `url`。可选字段包括 `author`、`tag` 和 `duration`。需要暂停播放的条目请设置 `"review": "hidden"`，这样自动任务也会识别它已经在库。`"review": "metadata"` 会保留播放并显示待核对提示。`reviewNote` 记录复核原因。

## 本地预览

从仓库目录运行 `python3 -m http.server 8000`，然后打开 [本地预览](http://localhost:8000/)。运行 `python3 update_feed.py` 可本地搜索并核验候选，确认结果后再提交 `videos.json`。
