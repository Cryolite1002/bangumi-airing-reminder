# Bangumi 追番更新 & 本月热门提醒

一个运行在 GitHub Actions 上的 Bangumi 放送追踪工具：

- 每天抓取 Bangumi 当前在播动画，生成「本月热门 Top10」榜单图片；
- 追踪指定番剧的放送进度，发现新增已播集数时生成更新通知图；
- 追踪状态保存在仓库的 `state/progress.json`，跨运行、跨机器持久化；
- 图片提交到公开仓库后，通过 GitHub raw 公网 URL 嵌入 **Server酱** Markdown 消息，推送到微信消息详情；
- 不读取 Bangumi 用户收藏，不需要 Bangumi Token，也不做网页服务。

> 本项目只整理 Bangumi 的公开作品数据，适合学习与个人追番提醒。榜单和评分请以 Bangumi 原站及实际放送为准。

---

## 效果预览

### 本月热门 Top10

![本月热门 Top10](output/monthly_top10.png)

### 追番更新通知图

单部作品（750×1000）：

![单部更新通知图](output/update_notification.png)

多部作品合并到同一张长图（同宽、高度自适应）：

![多部更新通知图](output/update_notification_multi.png)

> 图片内容会随抓取日期变化；`update_notification.png` 只在检测到新集时更新。

---

## 功能说明

### 1. 本月在播热度榜

- **数据来源**：公开接口 `GET https://api.bgm.tv/calendar`；
- **候选池**：当前在播动画，且 `type=2`；
- **排序口径**：`collection.doing`（当前在看人数）降序；同分依次按评分人数、评分、`subject_id` 升序；
- **去重**：同一 `subject_id` 只保留首次出现；
- **下载字段**：对 Top10 调用 `GET /v0/subjects/{id}` 补充 `tags` 和 `images.medium`；
- **题材标签**：按题材词表选第一个题材/类型标签，跳过日期、制作公司、原名别名、原作类型等元数据；没有则回退到面向人群标签，再回退到放送星期；
- **封面**：优先详情返回的 `images.medium`，下载失败/字段缺失时使用纯色圆角占位块 + 番名首字，**不会跳过卡片或出现缺图**；
- **持久化**：全部候选按日期保存进 SQLite `daily_hot`，Top N 写入 `data/latest_hot.json`。

> 这不是 Bangumi 官方“本月热门”榜单，而是按当前在看人数计算的**自定义在播热度榜**，图片底部已注明。

渲染规格：

- 750×1200 竖版 PNG；
- 10 张卡片两列 × 五行（单列放不下 100×140 封面），卡片高度自适应；
- 卡片包含名次、封面、粗体番名、评分、题材标签；
- 居中文字使用 Pillow `draw.textbbox()` 量宽后定位，长标题按实际宽度截断并加省略号。

### 2. 追番更新提醒

这里的“追番进度”指**作品更新到第几话**，不是用户的个人观看进度。

#### 关注哪些番

在 `config.yaml` 填写 Bangumi 条目 ID：

```yaml
progress:
  tracked_subjects:
    - 554779
    - 622288
```

条目 ID 可以从 `https://bgm.tv/subject/<ID>` 获取。当前仅支持手动关注列表，不会自动追踪全部在播动画。

#### 判定规则

对每部关注作品：

1. `GET /v0/subjects/{id}` 获取标题、总集数、评分、简介、封面等；
2. `GET /v0/episodes?subject_id={id}&type=0&limit=200&offset=...` 分页获取本篇章节（排除 OP/ED/特别篇）；
3. `airdate` 非空且 `<= 今天（Asia/Shanghai）` 的章节算已播；
4. 首次看到某部作品时只建立**基线**，当前所有已播章节都记为已处理，但**不发送历史更新**；
5. 后续运行中，出现尚未处理的已播 `episode_id` 即视为新集；
6. 一次新增 1 集或多集都会记录；多部作品同时更新会聚合成一条 Server酱 消息、一张多卡片通知图；
7. 只有 Server酱返回 `code == 0` 后才标记 `handled_at/notified_at`。

如果推送失败、缺少 SendKey 或图片无法公开访问，新集保持待通知状态，下次运行会继续尝试。

#### 更新通知图规格

单部更新为 750×1000 竖版、白色大卡片居中；多部更新合并到同一张图，宽度保持 750，高度随卡片数量增长，不缩小字体和封面。

每张卡片包含：

- 180×250 圆角封面（来源 `images.medium`，失败用纯色占位块 + 番名首字）；
- 32px 粗体番名；
- 强调色 `#5b8def` 的新集数「第 X 话」，一次新增多集附「本次 +N 集」；
- 右上角红色圆角 `NEW` 标签；
- 放送日期与星期（Bangumi 只提供日期，无具体时刻）；
- 评分（缺失显示「暂无评分」）；
- `summary` 压缩空白后截断 60 字，最多三行（缺失则不显示）；
- 底部放送进度条「已播出 N 话 / 全 M 话」。

### 3. 图片如何推送到微信

Server酱只接受公网图片 URL，不接受本地文件或 base64。因此云端发布流程是：

```text
检测到更新
→ Pillow 渲染 output/update_notification.png
→ git add / commit / push 到公开 GitHub 仓库
→ 根据新提交 SHA 生成 raw URL
→ 轮询确认 URL 可访问
→ Server酱 desp 内嵌 ![追番更新通知图](raw URL)
→ 微信消息详情中显示图片
→ 成功后标记已通知 → 导出状态 JSON → 再提交回仓库
```

- 图片 URL 带 commit SHA，同名文件内容更新后 URL 自动变化，避免微信/Server酱缓存旧图；
- Markdown 图片只在消息**详情页**显示；微信聊天列表卡片通常只显示标题摘要；
- 月卡同样支持带图推送，默认**每周一**（`notify.monthly.cadence: weekly`）。

---

## 快速开始：GitHub Actions 部署（推荐）

适合不想维护服务器的用户：不需要下载代码到本地，也不需要安装 Python。

### 1. Fork 仓库

在 GitHub 页面点击 **Fork**，把仓库复制到自己的账号下。仓库需要是 **Public**，这样 `raw.githubusercontent.com` 的图片 URL 才能被 Server酱匿名访问。

### 2. 启用 Actions

进入自己 Fork 的 **Actions** 页面，如果提示需要启用工作流，点击启用。Fork 仓库的定时任务默认可能未激活。

工作流文件：[.github/workflows/daily.yml](.github/workflows/daily.yml)

- 每天 UTC 01:00（北京时间 09:00）自动运行；
- 支持 Actions 页面手动 `Run workflow`；
- 已声明 `permissions: contents: write`，用于提交图片和状态文件。

如果账号或组织限制了 `GITHUB_TOKEN` 写入，请到仓库 **Settings → Actions → General → Workflow permissions** 选择允许读写，或使用规则允许工作流里的 `contents: write`。

### 3. 配置 Server酱 Secret

1. 打开 <https://sct.ftqq.com/>，微信扫码登录并关注其服务号，复制 SendKey；
2. 在自己仓库的 **Settings → Secrets and variables → Actions → New repository secret**；
3. Name 填：

   ```text
   SERVERCHAN_SEND_KEY
   ```

4. Value 填你的 SendKey（不要写进 `config.yaml`，不要提交到仓库）。

Server酱免费版每天可发送 5 条。日常通常每天最多两条：有更新时一条更新通知，加上默认周一一条热门月卡，仍在免费额度内。

### 4. 配置自己的关注列表

直接在自己仓库中编辑 [config.yaml](config.yaml)：

```yaml
progress:
  tracked_subjects:
    - 554779
    - 622288
```

填写 Bangumi 条目 ID（数字）。留空 `[]` 时跳过追番进度，仅生成热门月卡。

可同时修改：

```yaml
hot:
  top_n: 10

notify:
  monthly:
    enabled: true
    cadence: "weekly"    # daily | weekly | month_first | never
```

### 5. 手动运行一次验收

进入 **Actions → Bangumi Daily → Run workflow → Run workflow**。

首次运行行为：

- 抓取当前放送日历，生成并提交 `output/monthly_top10.png`；
- 若配置了 `tracked_subjects`：第一次只建立基线，写入并提交 `state/progress.json`，**不发送历史集数更新**；
- 月卡只有达到推送频率（默认周一）时才通过 Server酱发送；
- 之后每天自动检查，发现新集后生成带图通知。

### 6. 如何确认成功

- Actions 最新运行是绿色成功；
- 仓库出现 bot 的 `chore: update generated images ...` 提交；
- `output/monthly_top10.png` 已更新；
- 配置关注列表后，首次运行会出现 `state/progress.json` 提交；
- 微信消息详情能打开图片；
- 有更新时，日志中能看到公开图片 URL 和「Server酱带图推送成功」。

---

## 配置说明

完整默认配置见 [config.yaml](config.yaml)。

### `http`

| 字段 | 说明 |
|---|---|
| `base_url` | Bangumi API 地址，默认 `https://api.bgm.tv` |
| `timeout_seconds` | HTTP 超时秒数 |
| `max_retries` | 429/5xx/网络错误的最大重试次数 |
| `backoff_seconds` | 指数退避基数 |
| `user_agent` | 公开调用请使用可识别项目的描述性 UA |
| `trust_env_proxy` | 是否读取 `HTTPS_PROXY` 等代理环境变量 |

### `hot`

| 字段 | 说明 |
|---|---|
| `top_n` | `latest_hot.json` 与月卡导出的名次数量；SQLite 始终保存全部候选 |
| `db_path` | SQLite 文件，默认 `data/bangumi.db` |
| `latest_json_path` | 月卡渲染输入，默认 `data/latest_hot.json` |

### `render`

| 字段 | 默认 | 说明 |
|---|---|---|
| `monthly_output_path` | `output/monthly_top10.png` | 月卡输出 |
| `update_output_path` | `output/update_notification.png` | 更新通知图输出 |
| `image_timeout_seconds` | `12` | 下载封面的超时 |
| `detail_request_interval_seconds` | `0.25` | 补充 Top10 详情时的请求间隔 |
| `bold_font_path` / `regular_font_path` | 空 | 留空自动查找中文字体，或指定字体文件 |

自动字体查找顺序包含 Windows 微软雅黑/黑体、Linux Noto Sans CJK/文泉驿、macOS PingFang。Linux 上若缺字体，执行：

```bash
sudo apt-get update && sudo apt-get install -y fonts-noto-cjk
```

### `progress`

| 字段 | 说明 |
|---|---|
| `tracked_subjects` | 要追踪的 Bangumi 条目 ID 列表，正整数且自动去重 |
| `request_interval_seconds` | 多个作品相邻 API 请求间隔 |

### `state`

| 字段 | 说明 |
|---|---|
| `progress_state_path` | 状态文件，默认 `state/progress.json` |

### `notify.monthly`

| 字段 | 说明 |
|---|---|
| `enabled` | 是否推送月卡；`false` 时仍生成并提交月卡图片，但不发 Server酱 |
| `cadence` | `daily` 每天、`weekly` 每周一（默认）、`month_first` 每月 1 日、`never` 从不 |

### `notify.serverchan`

| 字段 | 说明 |
|---|---|
| `enabled` | Server酱总开关 |
| `key_env` | 保存 SendKey 的环境变量名，默认 `SERVERCHAN_SEND_KEY` |
| `api_base_url` | 默认 `https://sctapi.ftqq.com` |
| `timeout_seconds` | 推送 HTTP 超时 |
| `channel` | 可选推送通道；留空使用默认 |

---

## 本地运行

### 环境要求

- Python 3.12 或更高版本；
- 访问 `api.bgm.tv` 与封面 CDN 的网络；
- 中文字体（Windows 通常自带，Linux 安装 `fonts-noto-cjk`）。

```powershell
git clone https://github.com/Cryolite1002/bangumi-airing-reminder.git
cd bangumi-airing-reminder

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

Linux/macOS 激活命令为 `source .venv/bin/activate`。

### 常用命令

```powershell
# 只预览：不写数据库/JSON/PNG，不发送，不修改状态
python main.py --dry-run

# 实时运行全部功能：写本地 data/、output/；本地模式发送文字通知
python main.py

# 只检查追番进度
python main.py --only progress

# 只更新热门榜、latest_hot.json 和本地月卡图片
python main.py --only hot

# 离线调试解析/排序（仅热门榜样例，不生成正式图）
python main.py --from-file tests\fixtures\calendar_sample.json --dry-run

# 按云端发布链路运行：提交/推送图片与状态，并发送带图消息
python main.py --publish-images
```

说明：

- `--dry-run` 不能与 `--publish-images` 同时用；
- `--from-file` 只能用于热门榜离线调试，不能与 `--only progress` 或 `--publish-images` 同用；
- 普通本地运行不带 `--publish-images` 时：追番更新仍会生成 `output/update_notification.png`，但 Server酱只发文字；月卡只生成到本地，不自动发送；
- `--publish-images` 需要当前目录是 Git 仓库、有 `origin` 远程且当前账号有 push 权限，远程仓库为 Public。

### 本地设置 Server酱 Key

```powershell
$env:SERVERCHAN_SEND_KEY = "你的SendKey"
```

```bash
export SERVERCHAN_SEND_KEY="你的SendKey"
```

### 本地网络/代理

国内网络直连 Bangumi 可能超时或连接被重置。`requests` 会读取代理环境变量：

```powershell
$env:HTTPS_PROXY = "http://127.0.0.1:7897"
```

```bash
export HTTPS_PROXY="http://127.0.0.1:7897"
```

不要把带密码的代理地址写进仓库。

---

## 输出与数据持久化

### 仓库文件

```text
output/
├── monthly_top10.png              # 每次运行更新，用于月卡推送
├── update_notification.png        # 有新增已播集时更新，用于更新通知
└── update_notification_multi.png  # 多部更新合图样例
state/
└── progress.json                  # 首次配置 tracked_subjects 后自动生成
```

### 本地/临时数据（`.gitignore` 忽略）

```text
data/
├── bangumi.db                     # daily_hot + progress_state + progress_episodes
└── latest_hot.json                # 最近一次月卡渲染输入
```

### SQLite 表

- `daily_hot`：每天所有在播候选的名次、评分、在看/看过/想看人数、封面等；
- `progress_state`：每部关注作品的最新已播话数、最新章节、下一话日期、最近检查/通知时间；
- `progress_episodes`：每部作品已经播出的本篇章节、首次/最近出现时间、`handled_at`、`notified_at`。

### `state/progress.json`

JSON 包含 `schema_version`、`exported_at`、`progress_state`、`progress_episodes`。每次运行时：

1. 若文件存在，先导入 SQLite（新机器可恢复基线、已处理章节、已通知时间）；
2. 运行结束后导出；
3. `--publish-images` 或 GitHub Actions 会把状态提交回仓库。

如果状态文件存在但损坏，程序会报错中止，不会静默当成首次运行。

---

## 项目结构

```text
bangumi-airing-reminder/
├── .github/workflows/daily.yml   每日定时 / 手动 Actions 工作流
├── config.yaml                   用户配置
├── main.py                       入口
├── requirements.txt / requirements-dev.txt
├── pyproject.toml                pytest 配置
├── bangumi_reminder/
│   ├── cli.py                    命令行编排、发布/推送/状态提交顺序
│   ├── config.py                 配置校验
│   ├── client.py                 Bangumi HTTP 客户端（重试、分页）
│   ├── models.py                 数据模型
│   ├── hot.py                    /calendar 清洗、题材/排序、月卡 payload
│   ├── pipeline.py               热门榜：抓取→排序→SQLite/JSON
│   ├── storage.py                daily_hot、latest_hot、月卡数据导出
│   ├── monthly_render.py         月卡 Pillow 渲染、字体、封面下载与占位
│   ├── progress.py               章节进度计算、文本消息 Markdown
│   ├── progress_store.py         progress_state/progress_episodes/通知去重
│   ├── progress_state_file.py    state/progress.json 导入导出
│   ├── progress_pipeline.py      追番基线、新集检测、推送与重试状态
│   ├── update_render.py          单部/多部更新通知图
│   ├── notifications.py          Server酱 Turbo 客户端
│   ├── delivery.py               月卡推送频率、月卡带图文案
│   └── publish.py                git commit/push、GitHub raw URL、可访问性轮询
├── output/                       渲染结果
├── tests/                        离线单元/集成测试与样例响应
└── README.md
```

---

## 测试

```powershell
pip install -r requirements-dev.txt
pytest
```

测试全部离线，不访问真实 Bangumi、Server酱或 GitHub，覆盖：

- `/calendar` 过滤、去重、缺失字段、排序、题材标签选择；
- HTTP 重试、404、无效 JSON、章节分页；
- SQLite 同日覆盖、事务回滚、跨日历史；
- 追番基线、一次多集、多作品、失败重试、通知去重；
- 封面/详情下载失败时的 placeholder 回退；
- 月卡 750×1200、单/多更新图布局、`draw.textbbox()` 居中、省略号；
- Server酱请求格式与错误脱敏；
- Git 发布器真实临时仓库 commit/push 测试、raw URL 生成；
- `state/progress.json` 导入导出、损坏保护、模拟 Actions 新机器恢复后推送；
- 月卡推送频率、带图 Markdown、GitHub Actions 工作流结构。

---

## 常见问题

### Q1：第一次运行为什么没有收到追番更新消息？

这是正常的：第一次只建立基线，不会把某部番过去已经播出的几十集一次性推送。之后检测到新增已播集才会提醒。

### Q2：Actions 定时任务没有自动运行？

- Fork 仓库需要先在 Actions 页面启用工作流；
- 定时只在仓库默认分支生效，工作流要求 `main`；
- GitHub `schedule` 是 UTC，`0 1 * * *` 对应北京时间 09:00；
- Actions 定时可能因平台负载延迟几分钟到几十分钟；可先手动 `Run workflow`。

### Q3：有文字消息，但图片不显示？

- 仓库必须是 Public，`raw.githubusercontent.com/...` 才能匿名访问；
- 查看运行日志里是否有「公开图片」URL，以及是否等待到 URL 可访问；
- 图片只会在 Server酱消息**详情页**显示，且需点击/展开详情；
- 确认使用的是 `--publish-images` 模式（GitHub Actions 已默认使用）；
- 若图片 URL 404，检查 bot 提交是否成功、文件路径是否仍在 `output/`。

### Q4：没有收到微信消息？

按顺序检查：

1. `config.yaml` 的 `notify.serverchan.enabled: true`；
2. GitHub Secret 名称必须为 `SERVERCHAN_SEND_KEY`；
3. 是否首次运行仅建基线；
4. 月卡默认只在周一；其他天只有追番更新才发送；
5. Server酱是否已关注/未屏蔽，免费额度是否用完；
6. Actions 运行日志中的通知结果。

### Q5：Actions 在 `git push` 时失败？

- Settings → Actions → General → Workflow permissions 允许读写，或允许工作流 `contents: write`；
- 确保分支没有保护规则阻止 `github-actions[bot]` 推送；
- 工作流已配置 `concurrency`，避免同一仓库并发运行冲突。

### Q6：所有封面都变成纯色块 + 首字？

这通常表示封面 CDN 下载失败或 API 缺少 `images.medium`。代码按要求保留卡片并生成占位，不会缺图或跳过。查看日志中「封面占位」的 subject_id 和网络连接。

### Q7：中文显示成方框？

运行环境缺少中文字体。Linux 安装 `fonts-noto-cjk`，或在 `render.bold_font_path` / `render.regular_font_path` 指定字体文件。

### Q8：程序报「状态文件无法读取/版本不支持」？

`state/progress.json` 存在但损坏或 schema 不符。不要直接删除后运行，否则会重新建立基线；可从 git 历史恢复上一次正常的状态文件，或按 `schema_version: 1` 修正结构。

### Q9：会不会重复推送同一集？

成功推送后会在 `progress_episodes` 记录 `handled_at/notified_at`，后续不再重复。若推送失败则保留待通知。若 Server酱已成功但随后状态提交失败，下一次可能重复一次，这是优先不漏提醒的取舍。月卡没有跨运行“本月已推送”去重，手动在同一天重复运行可能再次推送月卡。

### Q10：为什么有的标签看起来像公司名？

题材标签由 `monthly_render.THEME_TAGS` 词表选择，只从词表中取第一个命中的题材。若 API 返回的 tags 没有命中词表，会回退到面向人群标签/放送星期。可在词表中扩展喜欢的题材。

---

## 已知限制与注意事项

- **公开仓库**：默认发布器只支持公开 GitHub raw URL；私有仓库需要自行换成对象存储或其他图片托管。
- **不是官方榜**：本月热门按当前在播作品的 `doing` 计算，不是官方月度榜单，也不是严格意义的当月新增热度。
- **仅手动关注列表**：只检查 `tracked_subjects`，不会自动跟踪所有在播动画。
- **集数口径**：只计算 `type=0` 本篇且 `airdate` 已到的章节；无日期、特别篇、OP/ED 不计入。
- **API 变更**：Bangumi 接口或字段变化可能导致抓取失败，请查看 Actions 日志。
- **公开可见数据**：公开仓库会保存生成的图片与 `state/progress.json`，其中包括你的关注条目 ID、放送进度、检查/通知时间；不要放入不希望公开的信息。
- **安全**：不要把 `SERVERCHAN_SEND_KEY`、代理账号密码或 `.env` 提交到仓库；SendKey 只从环境变量读取。
- **礼貌抓取**：程序已设置请求间隔、超时与重试上限，请勿降低间隔进行高频请求。数据与图片版权归 Bangumi 及原作者所有，本项目仅供学习与个人参考。
