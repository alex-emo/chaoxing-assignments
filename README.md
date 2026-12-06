# 学习通作业抓取器

> 独立小工具：输入学习通账号密码 → 自动登录 → 拉收件箱 → 导出作业 JSON。
> 纯 HTTP 接口，无需浏览器、无需手动导出 cookie。

## 目录

```
chaoxing-assignments/
├── fetch_assignments.py     # 全部逻辑（单文件）
├── requirements.txt
├── README.md
└── output/                  # 默认输出目录
    └── assignments.json     # 最近一次抓取结果（git 忽略即可，含作业链接）
```

## 使用说明

单文件脚本：**账号密码 → 登录学习通 → 拉收件箱 → 过滤出作业 → 存 JSON**。纯接口，无浏览器。

### 安装
```bash
pip install requests cryptography
```

### 运行

```bash
# 交互式（会提示输入账号、密码不回显）
python3 fetch_assignments.py

# 一行命令（默认写 output/assignments.json）
python3 fetch_assignments.py -u 你的手机号 -p '你的密码'

# 额外标注提交状态（每条作业多请求一次作业页）
python3 fetch_assignments.py -u 手机号 -p 密码 --with-status
```

参数：

| 参数 | 说明 |
|---|---|
| `-u/--user` | 手机号/超星号，不填则交互输入 |
| `-p/--passwd` | 密码，不填则 `getpass` 隐藏输入 |
| `-f/--fid` | 学校 fid，默认 `200`（南信大）。取登录页 URL 里的 `fid=` |
| `-o/--out` | 输出 JSON，默认 `output/assignments.json` |
| `--with-status` | 额外判定 `todo/done/pending`，会多发 N 个请求 |
| `--keep-notices` | 在 meta 里记录原始通知条数 |

### 输出结构

```json
{
  "meta": {
    "fetchedAt": "2026-12-06T16:32:42",
    "account": "181****57",
    "fid": "200",
    "noticeCount": 20,
    "assignmentCount": 9,
    "withStatus": true
  },
  "assignments": [
    {
      "workId": "59223862",
      "course": "思想道德与法治",
      "title": "课程作业2026-2027第一次",
      "startAt": "2026-12-05 13:00",
      "deadline": "2026-12-12 13:00",
      "url": "https://mooc1-api.chaoxing.com/examApi/intoexamorwork?taskrefId=59223862&…",
      "courseId": "267460784",
      "clazzId": "155647893",
      "publishAt": "2026-12-05 13:00:03",
      "sender": "学习通知",
      "noticeId": "$CACG$c070246a-…",
      "expired": false,
      "status": "todo",
      "score": "",
      "viewUrl": "https://mooc1-api.chaoxing.com/mooc-ans/mooc2/work/dowork?…"
    }
  ]
}
```

字段说明：

| 字段 | 含义 |
|---|---|
| `workId` | 作业 id（= `examOrWorkId`），**唯一键**，用于去重 |
| `course/title` | 课程名、作业名（来自通知正文「课程名称/作业名称」） |
| `deadline` | 通知正文「结束时间」；提醒类通知没有此字段则为 `""` |
| `url` | 作业入口（`examApi/intoexamorwork`，带 enc） |
| `courseId/clazzId` | 课程与班级 id，用于后续拼课程内页面 |
| `expired` | `deadline` 早于今天 |
| `status` | `todo` 未交 / `done` 已交 / `pending` 已交待批阅 / `unknown` 未判定 |
| `score` | 抓到的分数（仅 `--with-status`） |
| `viewUrl` | 跟随 302 后真实落地页 |

### 已知行为
- 收件箱每页 20 条，脚本自动翻页到 `lastPage`。
- **只抓收件箱**（老师发的通知/私信转通知）。课程内直接布置的作业如果没发通知，不会出现在这里。
- 通知正文里的时间有时不带秒（`2026-12-12 13:00`），正则已兼容。
- 同一作业可能有多条通知（发布 + 到期提醒），按 `workId` 去重、保留 `deadline` 最晚的一条。
- 签到卡 / 公告卡在 `attachmentType=25` 里混着，用正文是否含「作业名称：」过滤掉。
- IM「消息」页的卡片点不进去（前端没绑定 click），所以走 `notice` 接口是对的。

## 状态与分数的判定口径（重要）

- 状态来自作业页的跳转路径：
  - `/mooc2/work/dowork` → `todo`（未完成）
  - `/mooc2/work/view` → 已提交，再看有没有出分
- 分数**只认**页面里的 `<span class="resultNum"><i>98.1</i>分</span>`。
  正文里的「一. 单选题（共52题，100分）」是**题型满分**，不是得分——早期版本误用它，会把 98.1 显示成 100、把 97.5 显示成 87.5。
- 没有 `resultNum` 的已交作业（主观题待批阅、或尚未出分）分数留空，不要再猜。
- 「本次作业以最高分数为最终成绩」：重做不会覆盖已得的高分。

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
- 若带 `containTwoFactorLogin` —— 账号开了双因子，脚本中止，改用浏览器登录后 `--cookie`

> 验证记录：浏览器里扫码后页面自动跳 `i.chaoxing.com/base`，cookie 从 109 字符涨到 749 字符，`i.chaoxing.com/base/getNoticeCount` 返回 `{"status":true}`。

## 已知限制：收件箱只给最近 20 条

`getNoticeList` 的 `lastGetId` 翻页**不生效**（2026-12 实测）：带上一页返回的 `lastGetId` 再请求，
拿到的还是同一页 20 条，`lastPage` 恒为 0。脚本现在的处理是「uuid 去重 + 无新条目即停」，
并在输出里打一行警告，同时把 `meta.noticeCapped` 写成 `true`。

后果：**更早发布、但没出现在最近 20 条里的作业通知抓不到**。例如：

- 自己的账号：20 条通知 → 9 个作业，`人工智能通识I 实验1-3 Raptor`（ddl 2026-12-11）不在里面；
- 同学账号（只有 11 条通知，未满一页）：同一条却能抓到。

也就是说，本工具抓的是「老师发过的作业通知」，不是「课程里全部作业」。要覆盖没发通知的作业，
得走课程侧（`cards` 页里 `api/work` 的 iframe，或课程页作业 tab），目前未实现。

