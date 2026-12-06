# 学习通作业抓取：已知事实

入口：https://i.chaoxing.com （课程列表 / 收件箱 / 消息都从这里进）
本项目只解决一件事：**把老师发的作业列出来，并标出未完成**。

## 1. 登录

- 密码登录：`GET https://passport2.chaoxing.com/login?fid=200&refer=https%3A%2F%2Fi.chaoxing.com%2Fbase`
  → `POST https://passport2.chaoxing.com/fanyalogin`
  （`uname`/`password` 用 AES-128-CBC 加密，key=iv=`u2oh6Vu^HWe4_AES`，PKCS7，输出 base64）
- 扫码登录：`POST /refreshQRCode` 取 uuid/enc → `GET /createqr?uuid=…` 出图
  → 轮询 `POST /getauthstatus/v2`，`status:true` 即成功；`type:"2"` 表示码过期要换码
- 成功后 cookie 落在同一 Session，`https://i.chaoxing.com/base/getNoticeCount` 可验证登录态

## 2. 收件箱（作业通知的来源）

- 页面：`https://i.chaoxing.com` → 收件箱 → 实为 iframe
  `https://notice.chaoxing.com/pc/notice/myNotice?s=<token>`，最终渲染
  `https://notice.chaoxing.com/res/pc/mobileHtml/html/inbox.html`
- 接口：
  - `GET https://notice.chaoxing.com/mobile/notice/getNoticeList?type=2&tag=[&lastValue=<游标>]`
  - 返回 `{"notices":{"lastPage":0,"lastGetId":"<下一个游标>","list":[…]}}`，每页 20 条
- **坑（关键）**：分页参数叫 `lastValue`，取值是上一页返回的 `lastGetId`。
  用 `lastGetId=` 当参数名时服务端不翻页，永远返回同一页 20 条 —— 这就是"只能看到最近 20 条"的原因。
  页面本身是滚动到底部触发下一页。

## 3. 通知 → 作业

- 只处理 `content` 里含「作业名称：」的通知（纯签到/公告卡跳过），关键词：
  `课程名称：` / `作业名称：` / `开始时间：` / `结束时间：`
- 时间可能不带秒：正则用 `\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?`
- `attachment` 是**字符串**，要再 `json.loads` 一次；取 `attachmentType == "25"` 的元素
- 有用字段：`att_web.examOrWorkId`（去重键，即 workId）、`title`、`url`、`courseId`、`clazzId`
- 同一 workId 会有多条通知（发布 + 结束提醒），保留 ddl 最晚的一条

## 4. 提交状态

- 请求通知里带的 `url`（`mooc1-api.chaoxing.com/examApi/intoexamorwork?...`），看跳转路径：
  - `/work/dowork` → 未完成
  - `/work/view` → 已提交；页面含「待批阅」→ 待批阅；否则看分数
- 分数只认 `<span class="resultNum"><i>NN.N</i>分</span>`。
  正文里的「共52题，100分」是题型分值，**不是**得分（之前误读成 100 分就是这个原因）

## 5. 反爬

连续快速请求会被导到 `https://mooc1-api.chaoxing.com/antispiderShowVerify.ac`（滑块页）。
脚本里加了 0.6s 间隔 + 命中 antispider 后退避重试；重试仍失败就标 `unknown`，不猜。

## 6. 已知限制（为什么有些作业"抓不到"）

- 收件箱只覆盖**老师发过通知**的作业。没发通知、或通知早就滚出范围的，这里看不到。
- 课程侧也补不齐：
  - 知识点卡片页（`/mooc-ans/knowledge/cards?...`）里 `mArg.attachments` 只包含**挂在知识点上的**作业；
    实测「人工智能通识I」291 个知识点全为空 —— 它的作业是课程级作业，不挂知识点（线代则正常，能拿到「第五章 章节测验」）
  - 作业列表路由不可用：`/mooc-ans/work/list` 404，`/mooc2/work/list` 只回「提示」错误页
  - 每个作业的 `enc` 都不相同，无法从别的 workId 推算

## 7. 用法

```bash
python3 fetch_assignments.py                 # 密码登录后拉全量并判定状态
python3 fetch_assignments.py --qr            # 扫码登录（终端里直接出二维码）
python3 fetch_assignments.py --no-status     # 只列作业，不请求状态
python3 scan_course.py --course <cid> --clazz <clid>   # 课程侧扫描（仅对"作业挂知识点"的课程有效）
```

输出：`output/assignments.json`（`未完成 / 待批阅 / 已完成 / 未知` 分组打印，JSON 里带 ddl、分数、链接）
