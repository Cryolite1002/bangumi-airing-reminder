# Bangumi 在播热门榜 + 追番更新提醒

当前已完成端到端链路：功能一「本月在播热度榜」+ 功能二「追番更新提醒」，GitHub Actions 每天定时运行，生成的 PNG 提交到公开仓库并用 GitHub raw 公网 URL 嵌入 Server酱 Markdown 消息，追番状态通过仓库里的 `state/progress.json` 跨运行保留。

```text
GitHub Actions 每天 09:00（北京时间）/ 手动 workflow_dispatch
                    │
        ┌───────────┴────────────┐
        ▼                        ▼
功能一：本月在播热度榜          功能二：追番进度跟踪
GET /calendar                   config.yaml 里的 tracked_subjects
        ↓                                ↓
过滤动画、去重、按在看人数排序      GET /v0/subjects/{id}
        ↓                         GET /v0/episodes?subject_id=...&type=0
SQLite daily_hot 全量快照            ↓
        ↓                         计算已播集数 / 最新话 / 下一话
data/latest_hot.json（Top N）        ↓
        ↓                         与上次状态比较，发现新增已播集
  Pillow 渲染 750×1200 月度卡片        ↓
        ↓                     Pillow 渲染单部/多部更新通知图
output/monthly_top10.png           output/update_notification.png
        └──────────────┬─────────────────┘
                       ▼
        git commit + push 到公开仓库 → raw.githubusercontent.com/.../<commit>/...
                       ↓
        Server酱 desp 内嵌 ![图片](公网rawURL) → 微信消息详情
                       ↓
        追番成功通知后标记 handled_at/notified_at → 导出 state/progress.json → 提交回仓库
```

本地不带 `--publish-images` 运行仍兼容原来的“生成到本地 + 发文字”模式；云端工作流使用 `--publish-images` 执行上面的完整发布链路。
**不读取** Bangumi 用户收藏，不需要 Bangumi Token。

---

## 一、功能一：本月在播热度榜

口径：

- 候选池：Bangumi `/calendar` 当前在播的 `type=2` 动画；
- 主排序：`collection.doing`（当前在看人数）从高到低；
- 同分规则：评分人数 `rating.total` → 评分 `rating.score` → `subject_id` 升序；
- 同一 `subject_id` 去重，保留首次出现；
- 自定义榜，不是官方“本月热门”，渲染图片时应注明排序依据；
- SQLite 保存全部有效候选；`latest_hot.json` 只导出 Top N。

### 任务一：`output/monthly_top10.png` 渲染

- Pillow 生成竖版 **750×1200 PNG**；
- 顶部居中标题「本月热门 Top10」，居中文字均由 `draw.textbbox()` 量真实墨迹宽度后反推 x；
- 10 张卡片若单列竖排，每张至少 140px 高的封面加间距在 1200px 内放不下，因此采用规范允许的**两列 × 五行**回退布局，卡片高度由可用区域自适应（当前 189px）；
- 每张卡片包含：大号粗体名次、100×140 圆角 12 的封面、26px 粗体番名（按实际宽度最多两行，超出加省略号）、评分、一句话标签；
- 渲染前对 Top10 调用 `GET /v0/subjects/{id}` 补充 `tags` 和 `images.medium`；标签优先从 `monthly_render.THEME_TAGS` 题材词表按 API 顺序取第一个题材/类型标签，跳过「2026年10月」日期、制作公司/工作室、原名别名、原作类型等元数据；没有题材标签时再用面向人群词，最后回退到放送星期，再缺失显示「新番」；
- 封面由带超时的 `requests` 从 API 返回的 `images.medium` 下载并做圆角裁剪；
- **下载失败、解码失败或 URL 缺失不会跳过卡片或静默缺图**：统一生成纯色圆角占位块，并在中央绘制番名首字（同样用 textbbox 居中），终端报告占位数量与 subject_id；
- 明细接口失败时仍保留该卡片，标签回退到星期、封面回退到 `/calendar` 中已返回的 `images.medium`；
- PNG 先写 `.tmp` 再替换，避免留下半张图。

真实演示文件：[output/monthly_top10.png](output/monthly_top10.png)。该次快照为 2026-12-31，共 114 条日历候选，Top10 封面全部成功下载，无占位。

---

## 二、功能二：追番进度跟踪

### 1. “进度”的含义

不是“用户自己看到第几集”，而是**作品放送进度**：

- 当前已经播到第几话；
- 总共多少话；
- 下一话是什么、哪天播；
- 相比上次是否新增了已播出的集。

### 2. 用户怎么指定追哪些番

编辑 [config.yaml](config.yaml)：

```yaml
progress:
  tracked_subjects:
    - 101
    - 202
  request_interval_seconds: 1.0
```

- 填 Bangumi 条目 ID：`https://bgm.tv/subject/12345` → `12345`；
- 留空 `[]` 则跳过追番进度，不访问相关接口；
- 当前只实现“指定条目 ID”的关注列表；没有实现自动跟踪全部在播动画的模式。

### 3. 数据来源

对配置中的每部作品：

```http
GET https://api.bgm.tv/v0/subjects/{subject_id}
GET https://api.bgm.tv/v0/episodes?subject_id={subject_id}&type=0&limit=200&offset=0
```

- 条目详情取 `name`、`name_cn`、`eps`；
- 章节只取 `type=0` 本篇，排除 OP/ED/特别篇；
- `/v0/episodes` 自动按 `data`、`total` 分页，每页最多 200 条；
- `airdate <= 今天` 的章节算已播，`airdate > 今天` 的算未来；空日期不算已播；
- “今天”使用 `Asia/Shanghai` 日期；
- 最新已播章节按 `airdate`、`sort`、`episode_id` 取最后一条；
- 下一话取所有未来章节中 `airdate` 最早的一条。

### 4. 首次运行：建立基线，不推送历史集数

第一次看到某部作品时，它当前所有已播集都会标记为“已处理”，但不会发 Server酱。

例如第一次检查：

```text
示例阿尔法：已播第 1、2 话，第 3 话未来才播
→ 记录基线 {1, 2}
→ 不推送
```

这样新用户不会因为刚接入就被几十集历史更新刷屏。

### 5. 后续运行：发现新增已播集才提醒

每次检查会拿到当前所有已播章节的 `episode_id`。数据库里 `handled_at` 为空的已播章节就是“待通知新集”。

```text
上次基线：{1, 2}
本次已播：{1, 2, 3}     ← 第 3 话刚满足播出日期
新增：{3}
→ 生成通知、调用 Server酱
→ Server酱返回 code == 0
→ 才把第 3 话写成已处理、已通知
```

- 同一集不会重复提醒；
- 一次检查如果同一部番新增多集，会在一条消息里全部列出；
- 如果同时追踪多部番，一次运行会把它们**聚合成一条消息**，只消耗一次 Server酱发送次数；
- 第一次之后新加入 `tracked_subjects` 的作品，同样先建立基线，不把旧集当更新推送；
- 如果某部番已经全部播完，通常没有新集，不会发送；
- 如果作品从关注列表移除，历史状态保留在数据库中但不再检查；再次加入时不会重新建基线。

### 6. 发送失败和待发送状态

规则是**宁可下次重试，也不要误标记为已通知**：

```text
发现新集
  ├─ 没有配置 Key / 通知关闭
  │    → 新集留在待通知状态，不标记 handled_at
  │    → 下次配好 Key 再运行，会补发
  ├─ Server酱网络失败 / HTTP 非 200 / code != 0
  │    → 同样保留待通知状态，下次重试
  └─ 发送成功
       → 写入 handled_at、notified_at、last_notified_at
```

- Server酱 通知器本身**不做自动重试**，避免对方其实已收到但响应丢失时造成同一集重复推送；重试发生在下一次定时检查。
- 如果 Server酱 已成功但本地写状态失败，下一次可能重复发送一次。这是“至少一次”投递的常见取舍，优先保证不漏提醒。
- 工具不知道也不判断用户有没有真的观看，只依据公开放送日期和 `handled_at` 状态去重。

### 7. 通知内容

单部作品新增一集时，标题类似：

```text
追番更新｜示例阿尔法 更新至第 3 话
```

多部作品：

```text
追番更新｜2 部动画、共 3 集更新
```

正文是 Markdown，包含：

- 新播出章节及 Bangumi 章节链接、播出日期；
- 当前已播出话数 / 总话数；
- 下一话及日期；
- Bangumi 条目链接。

Server酱 `title` 截断到 60 字符、`desp` 截断到 32000 字符。

### 8. 任务二：更新通知图

每当本轮检测到 `events`（新增已播章节）且不是 `--dry-run`，会调用 [update_render.py](bangumi_reminder/update_render.py) 生成 `output/update_notification.png`；没有更新时不覆盖旧图。云端 `--publish-images` 模式下该图先提交/公开，再作为 Markdown 图片嵌入推送正文；普通本地模式仍按原来的文字推送兼容。

- 单部更新：竖版 **750×1000**，白色大卡片水平、垂直居中；
- 多部更新：**合并到同一张图**，宽度仍为 750，按卡片纵向排列、高度随数量增长（保持 180×250 封面和 32px 番名不缩小）；
- 封面：**180×250**，圆角半径 20，来自条目 `images.medium`；下载/解码失败或字段缺失时用纯色圆角占位块 + 番名首字，并在终端报告占位 subject_id；
- 番名：**32px 粗体**，最多两行，超长按像素宽度加省略号；
- 新集数：最新新增集显示为 **“第 X 话”**，强调色 `#5b8def`；一次新增多集时附“本次 +N 集”；
- 右上角 **NEW**：红色圆角胶囊 + 白色粗体字，使用 `draw.textbbox()` 居中；
- 放送信息：新集 `airdate` + 星期，如 `2026-12-26 · 周六`（API 只有播出日期，无具体时刻）；
- 评分：如 `★ 7.8`；缺失则显示“暂无评分”；
- 简介：取条目详情 `summary`，压缩空白后**截断为 60 字**并加省略号，最多三行；缺失则不显示该段；
- 底部放送进度面板：`已播出 N 话 / 全 M 话` + 按比例绘制的强调色进度条；
- 仍使用 `resolve_font_paths()` 自动查找中文字体，配置 `render.bold_font_path` / `regular_font_path` 可覆盖；
- `--dry-run` 不发送也不写更新通知图。

真实数据演示（封面/简介/评分/章节来自 Bangumi API；用两个不同日期快照模拟“上次基线 → 本次多出新集”的检测结果）：

- 单部：[output/update_notification.png](output/update_notification.png)，剧情《学生会也有洞！》更新至第 12 话；
- 多部：[output/update_notification_multi.png](output/update_notification_multi.png)，两部作品合图，第一部一次新增 2 集、第二部新增 1 集。

> 云端发布模式下 Server酱消息会在 `desp` 顶部包含 `![追番更新通知图](https://raw.githubusercontent.com/...)`；Server酱要求在消息详情页查看 Markdown 图片。

---

## 三、Server酱配置

### 1. 注册并取得 SendKey

使用 Server酱 Turbo：<https://sct.ftqq.com/>，微信扫码登录并关注其服务号，复制 SendKey。

### 2. Key 不要写进配置文件

[config.yaml](config.yaml) 只写环境变量名：

```yaml
notify:
  serverchan:
    enabled: true
    key_env: "SERVERCHAN_SEND_KEY"
    api_base_url: "https://sctapi.ftqq.com"
    timeout_seconds: 15
    channel: ""
```

Windows PowerShell 当前终端设置：

```powershell
$env:SERVERCHAN_SEND_KEY = "你的SendKey"
```

Linux/macOS：

```bash
export SERVERCHAN_SEND_KEY="你的SendKey"
```

GitHub Actions 以后应放在 Repository Secret，不要提交真实 Key。`.env` 已在 `.gitignore`，但本项目不会自动读取 `.env`。

### 3. 接口细节

- `POST https://sctapi.ftqq.com/{SENDKEY}.send`
- 表单字段：`title`、`desp`、可选 `channel`
- 返回 JSON `code == 0` 才算成功；
- 错误信息不会把 SendKey 或包含 Key 的 URL 输出到终端；
- Server酱免费额度目前每天 5 条，聚合推送可节省次数。

### 4. GitHub Actions 云端发布与状态持久化

工作流位于 [.github/workflows/daily.yml](.github/workflows/daily.yml)：

```text
每天 UTC 01:00（北京时间 09:00）或手动 Run workflow
→ checkout main
→ Python 3.12 + requirements（含 Pillow）
→ 安装 fonts-noto-cjk 中文字体
→ python main.py --publish-images
```

`--publish-images` 的执行顺序：

1. 如配置了 `progress.tracked_subjects`，先把仓库中的 `state/progress.json` 导入临时 SQLite（全新 runner 因此能恢复基线/已处理章节/已通知状态）；
2. 抓取热门榜与追番进度、渲染 PNG；
3. `GitRawPublisher` 对生成的图片执行 `git add → git commit → git push`；
4. 用新提交 SHA 生成 `https://raw.githubusercontent.com/<owner>/<repo>/<sha>/output/....png`；
5. 用 HTTP GET 轮询直到图片公开可访问；
6. Server酱 消息 `desp` 内嵌 Markdown 图片：

   ```markdown
   ![追番更新通知图](https://raw.githubusercontent.com/.../output/update_notification.png)
   ```

7. 只有 Server酱 返回 `code == 0` 才在 SQLite 标记 `handled_at/notified_at`；
8. `export_progress_state()` 写 `state/progress.json`，`GitRawPublisher` 再提交并 push 状态；
9. 如果本轮 Server酱发送失败，状态保持“待通知”，下次运行仍会重试（可能重复提交相同图片不会产生新提交，但当前 HEAD 已包含该图，URL 仍可用）。

图片 URL 带 **commit SHA**，同一个 `output/update_notification.png` 被新内容覆盖后 URL 会变化，不需要担心微信/Server酱缓存旧图。

用户配置：

1. 仓库必须是 **Public**（公开仓库的 raw URL 可无需认证访问；私有仓库需要改用对象存储并自定义发布器）；
2. Actions 页面启用工作流；
3. Settings → Secrets and variables → Actions 新增 `SERVERCHAN_SEND_KEY`；
4. 若 GitHub 账户/组织限制了 `GITHUB_TOKEN`，需要在 Actions → General → Workflow permissions 允许读写，工作流本身已声明 `permissions: contents: write`；
5. 编辑自己 Fork 的 `config.yaml` 的 `progress.tracked_subjects` 填要追的番剧 ID；
6. 手动 Run workflow 验收。第一次追番只建基线；月卡默认每周一推送，可在 `notify.monthly.cadence` 改为 `daily`、`month_first`、`never` 或 `enabled: false`。

本地想模拟云端发布时（有推送权限且仓库公开）：

```powershell
$env:SERVERCHAN_SEND_KEY = "你的SendKey"
python main.py --publish-images
```

不带 `--publish-images` 的本地运行不会提交/推送文件，也不会自动发送月卡。

---

## 四、目录

```text
bangumi-airing-reminder/
├── config.yaml                   抓取 + 关注列表 + Server酱配置
├── main.py                       命令行入口
├── requirements.txt              运行依赖
├── requirements-dev.txt          测试依赖
├── bangumi_reminder/
│   ├── config.py                 读取/校验配置、读取 Key 环境变量名
│   ├── client.py                 /calendar、/v0/subjects、/v0/episodes 请求与重试
│   ├── models.py                 SubjectSnapshot、Episode、AiredProgress 等
│   ├── hot.py                    热门清洗、去重、排序、latest_hot payload
│   ├── storage.py                daily_hot 表、latest_hot.json
│   ├── pipeline.py               功能一抓取→排序→持久化
│   ├── progress.py               章节清洗、已播/下一话计算、通知 Markdown
│   ├── progress_store.py         progress_state / progress_episodes 状态
│   ├── progress_pipeline.py      功能二：基线、新集检测、推送、去重
│   ├── progress_state_file.py    state/progress.json 导入/导出
│   ├── notifications.py          Server酱客户端、Key 环境变量读取
│   ├── delivery.py               月卡推送频率与带图 Markdown 文案
│   ├── publish.py                Git commit/push → GitHub raw 公网图片 URL
│   ├── monthly_render.py         任务一：详情补充、封面下载/占位、Pillow 月卡
│   ├── update_render.py          任务二：单部/多部更新通知图
│   └── cli.py                    命令行参数与终端输出
├── .github/workflows/daily.yml   GitHub Actions 每日定时/手动运行
├── state/progress.json           云端跨运行保存的追番状态（首次有追踪后生成）
├── tests/
│   ├── fixtures/calendar_sample.json
│   └── test_*.py                 离线测试
├── data/                         运行后生成，已忽略
    ├── bangumi.db                daily_hot + progress_state + progress_episodes
    └── latest_hot.json
└── output/                       渲染结果（提交/保留）
    ├── monthly_top10.png         750×1200 本月热门 Top10 卡片
    ├── update_notification.png   单部更新通知图 750×1000
    └── update_notification_multi.png  多部更新合图 750×1604
```

---

## 五、安装

需要 Python 3.12 或更高版本。

```powershell
cd C:\Users\user\Desktop\bangumi-airing-reminder
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Linux/macOS 用 `source .venv/bin/activate`。

国内网络直连 `api.bgm.tv` 不稳定时，`requests` 会读取代理环境变量：

```powershell
$env:HTTPS_PROXY = "http://127.0.0.1:7897"
```

```bash
export HTTPS_PROXY="http://127.0.0.1:7897"
```

`config.yaml` 中 `http.trust_env_proxy: true` 表示允许读取这些环境变量。连接超时、429、5xx 会按配置退避重试；404 不重试。不要把带密码的代理地址写进仓库。

---

## 六、运行方式

### 1. 两个功能都运行

```powershell
python main.py
```

- 热门榜：实时抓取并写 `daily_hot`、刷新 `latest_hot.json`，随后补充 Top10 的 tags / `images.medium` 并生成 `output/monthly_top10.png`；
- 追番进度：读取 `tracked_subjects`，有新集就尝试 Server酱文字推送，并生成 `output/update_notification.png`；
- `tracked_subjects: []` 时追番部分直接跳过；
- 只要追番部分发现新集但通知器未配置或发送失败，命令返回非 0，方便以后 Actions 标记失败。

本地运行默认只写本地/发文字，不自动 commit/push 图片或发送月卡。GitHub Actions 使用：

```powershell
python main.py --publish-images
```

该模式会先导入/导出 `state/progress.json`，把图片与状态 commit+push，再用公开 raw URL 发带图消息；`--publish-images` 不能与 `--dry-run` 或 `--from-file` 同用。工作流的 `SERVERCHAN_SEND_KEY` 由 Repository Secret 提供。

### 2. 只运行追番进度

```powershell
python main.py --only progress
```

### 3. 只运行热门榜

```powershell
python main.py --only hot
```

实时模式会完成抓取 → SQLite → `latest_hot.json` → 图片渲染。终端会打印图片尺寸、两列/行数、卡片高度，以及详情回退和封面占位数量。

字体配置：

```yaml
render:
  monthly_output_path: "output/monthly_top10.png"
  update_output_path: "output/update_notification.png"
  image_timeout_seconds: 12
  detail_request_interval_seconds: 0.25
  bold_font_path: ""     # 留空自动查找；Windows 找到微软雅黑，Linux 找到 Noto CJK
  regular_font_path: ""
```

如果部署环境没有任何中文字体，请安装 `fonts-noto-cjk` 或在配置中显式指定粗体/常规字体文件。

### 4. dry-run：只预览，不写库、不推送

```powershell
python main.py --only progress --dry-run
```

- 如果已有数据库，只读已有基线/状态，计算并显示发现的“新集”；
- 不发送、不修改 `handled_at`、不写 `latest_hot.json`；
- 如果没有数据库，所有作品视为首次基线；
- dry-run 即使发现新集也返回 0，因为没有写状态，下一次正式运行仍会识别为新增。
- 热门榜的 `--dry-run` 不写 SQLite/JSON，也不渲染正式 PNG。

### 5. 离线调试热门榜

```powershell
python main.py --from-file tests\fixtures\calendar_sample.json --dry-run
```

`--from-file` 仅用于热门榜的 `/calendar` 原始 JSON；不能和 `--only progress` 一起用。样例是人工构造数据，不是当前真实榜单。

### 6. 测试

```powershell
pip install -r requirements-dev.txt
pytest
```

测试全部离线，覆盖：

- 热门榜过滤、缺失字段、排序和 JSON payload；
- HTTP 重试、404、非法 JSON、分页；
- SQLite 同一天重跑覆盖、失败回滚、跨日历史；
- 章节归一化、已播/未来边界、最新/下一话；
- 首次基线不推送；
- 新增一集只推送一次、重复检查不重复；
- 缺失 Key、Server酱失败时保留待通知并在下次补发；
- 多作品聚合成一条消息；
- 单个作品抓取失败不阻断其他作品；
- 成功后才标记 `handled_at/notified_at`；
- CLI 成功/待通知/空关注列表行为。
- Pillow 月卡：textbbox 居中、按像素宽度省略/换行、占位块首字、圆角封面、两列五行布局；
- 封面下载超时/404/坏数据回退占位，详情失败回退日历字段，均不会跳过卡片。
- 更新通知图：单部 750×1000、多部同图、封面/文案/强调色/NEW 标签、简介 60 字截断、失败封面占位、CLI 更新时自动生成、无更新不生成。
- 带图发布：Server酱正文图片 Markdown、月卡推送频率、Git commit/push 与 raw URL（使用临时真实 git 仓库测试）、状态导入/导出往返与损坏保护、跨“全新 runner”状态恢复后更新推送成功、发布失败不标记已通知、CLI 月卡带图推送、GitHub Actions 工作流结构。

---

## 七、SQLite 状态说明

同一个 `data/bangumi.db` 现在包含：

### `daily_hot`

功能一的每日热门候选快照（原有）。

### `progress_state`

每部关注作品的最新状态：

| 字段 | 含义 |
|---|---|
| `subject_id` / `title` | 条目 ID / 展示标题 |
| `total_episodes` | 总话数，可空 |
| `aired_count` | 已播话数 |
| `latest_aired_episode_id/sort/airdate` | 最新已播章节 |
| `next_air_date` / `next_episode_sort` | 下一话日期与话数 |
| `initialized_at` | 第一次建基线时间 |
| `last_checked_at` | 最近一次成功抓取时间 |
| `last_notified_at` | 最近一次成功推送时间，可空 |

### `progress_episodes`

只保存已经播出的本篇章节：

| 字段 | 含义 |
|---|---|
| `subject_id` / `episode_id` | 作品与章节 ID |
| `sort` / `title` / `airdate` | 话数、标题、播出日期 |
| `first_seen_at` / `last_seen_at` | 第一次/最近一次出现在已播集合 |
| `handled_at` | 已建基线或已成功通知；为空表示待通知 |
| `notified_at` | 真正通过 Server酱成功通知的时间；基线为 NULL |

判定依据是 `episode_id` 而不是“已播数量差”。即使旧集缺失、排期调整或一次新增多集，也不会因为序号算错而重复/漏发。

---

## 八、当前边界与后续

- 任务一、任务二渲染、GitHub raw 图片托管、Server酱带图 Markdown、每日 GitHub Actions 和 `state/progress.json` 跨运行持久化均已实现；需要在 Fork 中配置 Secret、`tracked_subjects` 并在真实微信中验收。
- `--publish-images` 依赖公开 GitHub 仓库的 raw 匿名访问；若仓库私有，需要换成对象存储发布器。
- 月卡默认只在周一推送（`notify.monthly.cadence: weekly`），可在配置中改为 `daily`、`month_first`、`never` 或关闭；周一若同时有追番更新会发送两条消息，仍在 Server酱免费额度内。
- Server酱消息成功但写状态失败可能重复一次；发送失败不会丢待通知。
- 不读取用户收藏，不写 Bangumi，不需要 Token。
- 只实现配置 `tracked_subjects` 的追番列表；全部在播自动追踪、公众号多用户分发不在当前范围。
