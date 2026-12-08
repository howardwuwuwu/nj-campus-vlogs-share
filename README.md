# 南京高校校园日常

这是 GitHub Pages 静态版，支持站内嵌入、上下切换、复制链接和打开原片。抖音播放由官方嵌入提供，需要时点击画面开始播放。视频删除或禁止外嵌时，可通过「原片」在抖音查看可用状态。

`index.html` 是页面入口，`styles.css` 和 `feed.js` 提供样式和操作。`videos.json` 包含从原站公开接口取得的 54 条片库记录，以及抽查后加入的复核标记。片库在 GitHub 仓库内管理。

## 本地预览

在本目录里运行 `python3 -m http.server 8000` 并打开 [本地预览](http://localhost:8000/)。

## GitHub Pages 发布

将本目录中的文件（包含隐藏文件 `.nojekyll`）放到目标仓库的 `main` 分支根目录。打开仓库的 **Settings → Pages**，在 **Source** 选择 **Deploy from a branch**，选择 **main** 和 **/ (root)** 后保存。发布完成后的站点网址会显示在同一页面。 [GitHub Pages 发布文档](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

## 在 GitHub 上更新片库

打开仓库的 `videos.json`，点击铅笔图标，在 `videos` 数组内新增、编辑或删除一条记录。新增记录可用 `{"id":"自定义唯一编号","title":"视频标题","url":"抖音视频完整链接"}` 的结构，还可填写 `author`（作者）、`tag`（学校或主题）和 `duration`（时长）。提交变动到发布分支后，GitHub Pages 会重新发布。批量更新时可以把完整的 `videos.json` 提交到仓库。

带有 `review: "hidden"` 的记录已从观看页隐藏。带有 `review: "metadata"` 的记录仍可观看，页面显示待核对提示。`reviewNote` 记下复核原因。核实或更正后，删除该条记录的 `review` 和 `reviewNote` 就能恢复正常展示。
