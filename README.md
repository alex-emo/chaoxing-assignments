# 南京元宇宙大学-学习通作业抓取器

> 独立小工具：登录学习通 → 读课程列表 → 逐课程打开「作业」页 → 导出作业 JSON（含提交状态）。
> 纯 HTTP 接口，无需浏览器、无需手动导出 cookie。

## 目录

```
chaoxing-assignments/
├── fetch_assignments.py     # 主脚本（单文件，课程列表页路径）
├── scan_course.py           # 早期原型：知识点卡片路径（仅作参考）
├── requirements.txt
├── README.md
├── NOTES.md                 # 接口 / 踩坑笔记
├── tests/                   # 纯解析函数单测（不联网）
├── .config                  # 课程清单（首次运行自动生成；# 注释掉不需要的）
└── output/                  # 默认输出目录
    └── assignments.json     # 最近一次抓取结果（git 忽略即可，含作业链接）
```

## 使用说明

单文件脚本：**登录 → 课程列表 → 按名字挑课程 → 读每门课的作业列表 → 存 JSON**。

### 安装
```bash
pip install requests cryptography
```

### 运行

```bash
# 扫码登录（推荐）：不传 --courses 时按 .config 选课程（首次运行自动生成，填入全部课程）
python3 fetch_assignments.py --qr

# 只抓指定的几门（逗号分隔课程名，按名字匹配，不写死 id）
python3 fetch_assignments.py --qr --courses "人工智能通识I,线性代数,程序设计基础"

# 抓账号下全部课程
python3 fetch_assignments.py --qr --courses all

# 账号密码登录
python3 fetch_assignments.py -u 你的手机号 -p '你的密码'
```

课程选择优先级：`--courses`（本次临时指定；`all` = 全部课程）> `.config`（平时用这个）。

```text
# 学习通课程清单：需要抓取的课程保留一行，不需要的在行首加 #
# 首次运行自动创建，已填入账号下的全部课程（默认全部启用）
人工智能通识I
线性代数
# 军事理论（同济大学版）        ← 行首加 # 后就不再抓这门
程序设计基础
```

`.config` 不存在时会自动创建，并填入账号下的**全部课程**（默认全部启用），之后按它筛选；
`--courses` 的匹配规则是**精确优先，找不到再按包含匹配**。脚本会先把所有课程名打印出来，方便复制进 `.config`。

### 测试（纯解析函数，不联网）

```bash
python3 -m unittest discover -s tests -v
```

覆盖：课程卡解析、课程页 hidden 字段、作业行四种状态（含逾期推断）、剩余时间换算、课程名匹配、
`.config` 读写、登录态缓存存取（含 600 权限）、输出汇总。

参数：

| 参数 | 说明 |
|---|---|
| `-u/--user` | 手机号/超星号，不填则交互输入 |
| `-p/--passwd` | 密码，不填则 `getpass` 隐藏输入 |
| `-f/--fid` | 学校 fid，默认 `200`（南信大）。取登录页 URL 里的 `fid=` |
| `--courses` | 逗号分隔的课程名，临时覆盖 `.config`；`all` = 全部课程 |
| `--config` | 课程配置文件路径，默认脚本目录下的 `.config`（不存在会自动创建） |
| `-o/--out` | 输出 JSON，默认 `output/assignments.json` |
| `--qr` | 扫码登录（不需要密码） |
| `--qr-timeout` | 扫码等待秒数，默认 180 |
| `--qr-dir` | 二维码存放目录，默认 `output/qr` |
| `--cache` | 登录态缓存文件，默认脚本目录下 `.user_cache.json` |
| `--no-cache` | 不使用缓存，强制重新扫码/输密码登录 |
| `--no-status` | 兼容旧参数：本路径状态直接来自列表页，开关无效 |

### 抓取链路（纯接口）

| 步骤 | 请求 | 说明 |
|---|---|---|
| 1 | `GET https://i.chaoxing.com/base` | 从 HTML 里取 `visit/interaction?s=<token>` |
| 2 | `GET` 上面的 interaction URL | 建立 mooc2-ans 会话 |
| 3 | `POST https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata` | form: `courseType=1&pageHeader=0&fid=200…`，返回全部课程卡 |
| 4 | 逐课程 `GET https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=…&clazzid=…&cpi=…&pageHeader=8` | 302 到课程页；从 hidden 字段取 `workEnc`（作业列表 enc） |
| 5 | `GET https://mooc1.chaoxing.com/mooc2/work/list?courseId=…&classId=…&cpi=…&ut=s&t=…&stuenc=…&enc=<workEnc>` | 服务端渲染的作业列表，直接解析 |

要点：

- 作业列表的 `enc`（= 课程页 hidden 字段 `workEnc`）**必填**：缺了会返回「提示」错误页；`ut/t/stuenc` 可省。
- `pageHeader=8` 是课程页的「作业」tab。
- `enc` 按课程稳定，同一门课多次请求可复用。

### 输出结构

```json
{
  "meta": {
    "fetchedAt": "2026-12-06T18:40:00",
    "account": "181****57",
    "loginMethod": "qr",
    "fid": "200",
    "courseCount": 15,
    "scannedCourses": [{"name": "人工智能通识I", "workCount": 9}],
    "workCount": 9
  },
  "courses": [
    {
      "course": "人工智能通识I",
      "courseId": "265819908",
      "clazzId": "154434405",
      "works": [
        {
          "workId": "59067715",
          "title": "作业8（第六章 机器学习 作业）",
          "statusRaw": "已完成",
          "status": "done",
          "remaining": "剩余53小时25分钟",
          "deadlineEstimate": "2026-12-09 00:05",
          "url": "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/task?courseId=…"
        }
      ]
    }
  ],
  "assignments": [
    {
      "workId": "59067715",
      "title": "作业8（第六章 机器学习 作业）",
      "statusRaw": "已完成",
      "status": "done",
      "remaining": "剩余53小时25分钟",
      "deadlineEstimate": "2026-12-09 00:05",
      "url": "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/task?courseId=…",
      "course": "人工智能通识I",
      "courseId": "265819908",
      "clazzId": "154434405"
    }
  ]
}
```

字段说明：

| 字段 | 含义 |
|---|---|
| `workId` | 作业 id，唯一键 |
| `title` | 作业名（列表页标题） |
| `statusRaw` | 页面原文：`已完成` / `未交` / `待批阅` / `未开始` |
| `status` | 归一化：`done` / `todo` / `pending` / `expired` / `unknown`（`expired` = 逾期，单独分组） |
| `remaining` | 页面上的倒计时原文，如「剩余53小时25分钟」，无则 `""` |
| `deadlineEstimate` | 由倒计时换算的截止时间（精确到分钟，仅供参考） |
| `expired` | 是否已过截止时间（`未交` 且无倒计时，或页面写「已过期」时为 `true`） |
| `url` | 作业入口（`mooc-ans/mooc2/work/task?…`，带 enc） |

### 已知行为
- 课程列表接口返回**全部修读中课程**（含已结束的），脚本照单全收，再按 `.config` / `--courses` 过滤。
- 作业列表页一次渲染全部作业，无分页。
- 页面显示「暂无作业」的课程：`works` 为空数组，不报错。
- 提交状态直接来自列表页每行的 `已完成 / 未交 / 待批阅 / 未开始`，不需要再逐条请求作业页。
- 平台对**已过截止时间**的作业不再渲染倒计时（连 `.time` 节点都没有）。脚本据此把「`未交` + 无倒计时」判定为逾期：`status=expired`、终端归入「已逾期」分组并打 `❗已逾期`；「`未开始`」无倒计时不算逾期。
- 本路径**不抓分数**：列表页没有分数。需要分数时再单独进作业页抓 `resultNum`（旧 `resolve_status()` 仍保留在脚本里）。

## 提交状态与分数（口径）

- 列表页每行的状态文案是权威来源：
  - `已完成` → `done`
  - `待批阅` → `pending`
  - `未交` / `未开始` → `todo`
  - `已过期` / `已结束` → `expired`（逾期是独立状态，不混入「未交」）
- 认不出的文案 → `unknown`，不猜。
- 逾期是脚本推断的独立状态：列表页对截止后的作业不再渲染倒计时，「`未交` + 无倒计时」⇒ `expired`；JSON 里同时保留 `statusRaw: "未交"` 与 `url`，方便点进去核对。
- 分数只认作业页里的 `<span class="resultNum"><i>98.1</i>分</span>`；
  正文「一. 单选题（共52题，100分）」是题型满分，**不是**得分。

## 扫码登录（推荐）

不用把密码写进命令行 / 脚本，直接扫二维码：

```bash
python3 fetch_assignments.py --qr
```

1. 二维码**直接画在 kitty 终端里**（用 kitty graphics protocol），同时存到 `output/qr/qr_YYYYmmdd-HHMMSS.png`；
   每次运行/换码都会生成新文件，并**删掉该目录里旧的二维码**，只保留最新一张；
2. 学习通 App →「扫一扫」→ 手机上点「确认登录」；
3. 终端每 3 秒轮询，成功后打印 `[扫码登录] 登录成功`，继续抓作业。

可选参数：`--qr-timeout 300`（多等一会儿）、`--qr-dir output/myqr`（换存放目录）。

显示降级链：kitty 内直接用图形协议贴图 → 有 `kitten` 时用 `kitten icat` → 桌面环境 `xdg-open` → 什么都没有就只打印路径。

### 底层 4 个接口（与网页 JS 同源，已封装在 `login_qr()`）

| 步骤 | 请求 | 说明 |
|---|---|---|
| 1 | `GET passport2.chaoxing.com/login?fid=&refer=` | 建立会话 cookie |
| 2 | `POST passport2.chaoxing.com/refreshQRCode` | 返回 `{uuid, enc}` |
| 3 | `GET passport2.chaoxing.com/createqr?uuid=<uuid>&fid=<fid>` | 270×270 JPEG 二维码 |
| 4 | `POST passport2.chaoxing.com/getauthstatus/v2`（body: `enc/uuid/doubleFactorLogin=0/forbidotherlogin=false`） | 轮询登录状态 |

状态语义：

- `{"mes":"未登录","type":"3","status":false}` —— 未扫码
- `type:"2"` —— 二维码失效，脚本自动换码（最多 3 次）并提示重扫
- `status:true` —— 手机已确认；此时 cookie 已写入同一 Session，可直接复用
- 若带 `containTwoFactorLogin` —— 账号开了双因子，脚本中止，改用扫码或账号密码登录

> 验证记录：浏览器里扫码后页面自动跳 `i.chaoxing.com/base`，cookie 从 109 字符涨到 749 字符，`i.chaoxing.com/base/getNoticeCount` 返回 `{"status":true}`。

## 登录缓存

登录成功后会通过 `save_session_cache()` 把 cookie 写到脚本目录下的 `.user_cache.json`（权限 `600`），
下次运行 `ensure_login()` 会先读它、调 `check_login()` 校验：

- 校验通过 → 打印「复用缓存登录态」，**不再扫码/输密码**；
- 校验失败（过期/被踢） → 打印「缓存登录态已失效，重新登录」，走正常登录流程，成功后覆盖缓存；
- `--no-cache` → 跳过缓存，强制重新登录。

```bash
python3 fetch_assignments.py                      # 首次：扫码 → 写入缓存
python3 fetch_assignments.py                      # 之后：直接复用，秒过登录
python3 fetch_assignments.py --no-cache           # 强制重新登录
python3 fetch_assignments.py --cache /tmp/xx.json # 指定缓存路径
```

注意：缓存文件里是**登录凭证**，不要提交/发给别人；脚本已把 `.user_cache.json` 加进 `.gitignore`。
想「退出登录」直接删掉该文件即可。每次启动仍会调一次 `check_login()` 做校验（多 1 个请求），避免带着过期 cookie 白跑。

## 已知限制

- 课程列表接口依赖 `i.chaoxing.com/base` 里的 `interaction?s=` 临时 token；脚本每次运行都先 GET base 重新取，token 过期也不影响。
- 课程页结构若改版（hidden 字段改名），`fetch_course_works()` 会返回 `error` 并在 meta 的 `scannedCourses` 里标出，不会静默丢数据。
- 收件箱路径（`fetch_notices` / `parse_assignments` / `resolve_status`）已不参与主流程，仅作为旧代码保留；其 `lastValue` 分页坑见 [NOTES.md](NOTES.md) 第 2 节。
