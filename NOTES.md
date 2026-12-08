# 学习通作业抓取：已知事实

入口：https://i.chaoxing.com
本项目解决一件事：**把课程里的作业列出来，并标出未完成**。

## 1. 登录

- 密码登录：`GET https://passport2.chaoxing.com/login?fid=200&refer=https%3A%2F%2Fi.chaoxing.com%2Fbase`
  → `POST https://passport2.chaoxing.com/fanyalogin`
  （`uname`/`password` 用 AES-128-CBC 加密，key=iv=`u2oh6Vu^HWe4_AES`，PKCS7，输出 base64）
- 扫码登录：`POST /refreshQRCode` 取 uuid/enc → `GET /createqr?uuid=…` 出图
  → 轮询 `POST /getauthstatus/v2`，`status:true` 即成功；`type:"2"` 表示码过期要换码
- 成功后 cookie 落在同一 Session，`https://i.chaoxing.com/base/getNoticeCount` 可验证登录态

## 2. 收件箱（旧路径，已不参与主流程）

- 页面：`https://i.chaoxing.com` → 收件箱 → 实为 iframe
  `https://notice.chaoxing.com/pc/notice/myNotice?s=<token>`，最终渲染
  `https://notice.chaoxing.com/res/pc/mobileHtml/html/inbox.html`
- 接口：
  - `GET https://notice.chaoxing.com/mobile/notice/getNoticeList?type=2&tag=[&lastValue=<游标>]`
  - 返回 `{"notices":{"lastPage":0,"lastGetId":"<下一个游标>","list":[…]}}`，每页 20 条
- **坑（关键）**：分页参数叫 `lastValue`，取值是上一页返回的 `lastGetId`。
  用 `lastGetId=` 当参数名时服务端不翻页，永远返回同一页 20 条 —— 这就是"只能看到最近 20 条"的原因。
  页面本身是滚动到底部触发下一页。

## 3. 通知 → 作业（旧路径）

- 只处理 `content` 里含「作业名称：」的通知（纯签到/公告卡跳过），关键词：
  `课程名称：` / `作业名称：` / `开始时间：` / `结束时间：`
- 时间可能不带秒：正则用 `\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?`
- `attachment` 是**字符串**，要再 `json.loads` 一次；取 `attachmentType == "25"` 的元素
- 有用字段：`att_web.examOrWorkId`（去重键，即 workId）、`title`、`url`、`courseId`、`clazzId`
- 同一 workId 会有多条通知（发布 + 结束提醒），保留 ddl 最晚的一条

## 4. 课程级作业列表（主路径，2026-12 在「吉梓睿」账号实测）

### 4.1 课程列表

1. `GET https://i.chaoxing.com/base`，原始 HTML 的 JS 里有
   `https://mooc2-ans.chaoxing.com/visit/interaction?s=<32位hex>`。
2. 先 `GET` 该 interaction URL（建立 mooc2-ans 会话，并作为 Referer），再
   `POST https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata`，form-data：
   `courseType=1&courseFolderId=&query=&pageHeader=0&single=&superstarClass=&isFirefly=0&courseLevelLabelId=0&fid=200&from=`
3. 返回 text/html（约 39KB），每张课程卡：

```html
<div class="course clearfix  learnCourse stu_<clazzId>" id="c_<courseId>">
  <input type="hidden" class="courseId"   value="265819908">
  <input type="hidden" class="clazzId"    value="154434405">
  <input type="hidden" class="curPersonId" value="562459172">
  <span class="course-name overHidden2" title="人工智能通识I">人工智能通识I</span>
</div>
```

注意：`i.chaoxing.com/base` 页面本身是 JS 渲染，**原始 HTML 里没有课程卡**，所以必须走 courselistdata 接口。

### 4.2 课程页拿 workEnc

`GET https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=<cid>&clazzid=<clid>&cpi=<cpi>&ismooc2=1&v=2&pageHeader=8`
（跟随后 302 到 `https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?…&pageHeader=8`，pageHeader 会被保留）

返回约 121KB HTML。**iframe 是 JS 后注入的**，原始 HTML 里没有 `frame_content-zy`，但有 hidden 字段：

| 字段 | 例 | 用途 |
|---|---|---|
| `id="courseid"` | 265819908 | 作业列表 courseId |
| `id="clazzid"` | 154434405 | 作业列表 classId |
| `id="cpi"` | 562459172 | cpi |
| `id="enc"` | c98b4bbd… | 课程页 enc（= stuenc） |
| `id="workEnc"` | b38302f8… | **作业列表 enc（关键）** |
| `id="t"` | 1778577607399 | 时间戳 |
| `id="moocDomainName"` | https://mooc1.chaoxing.com | 域名 |
| `id="userId"` / `id="examEnc"` | 462940763 | 其他 |

### 4.3 作业列表

`GET {domain}/mooc2/work/list?courseId=<cid>&classId=<clid>&cpi=<cpi>&ut=s&t=<t>&stuenc=<enc>&enc=<workEnc>`

- 服务端渲染，**无分页**，一次给全部作业。
- `enc`（= workEnc）**必填**：缺了 / 用错成 stuenc → 返回 title 为「提示」的错误页。
- `ut/t/stuenc` 可省；`enc` 按课程稳定，同一门课多次请求不变（例：线性代数 `7da298f1ee6671249301e11d211ed4de`）。
- `pageHeader=8` 是「作业」tab（站点固定枚举，实测四门课都是 8；不是导航里的第 8 项）。

行结构（列表页）：

```html
<li onclick="goTask(this);" data="https://mooc1.chaoxing.com/mooc-ans/mooc2/work/task?courseId=…&amp;classId=…&amp;cpi=…&amp;workId=59067715&amp;answerId=…&amp;enc=…"
    aria-label="作业8（第六章 机器学习 作业） ; 已完成" role="link">
  <p class="overHidden2 fl">作业8（第六章 机器学习 作业）</p>
  <p class="status fl">已完成</p>
  <div class="time notOver"><img …/>剩余53小时25分钟</div>
</li>
```

- 状态文案（已见）：`已完成`、`未交`、`待批阅`、`未开始`（另有 `已过期`/`已结束`）；映射：已完成→done、待批阅→pending、已过期/已结束→expired、其余→todo。
- 已过截止时间的作业：页面**不渲染倒计时**（无 `.time` 节点）→ 解析时按「`未交`+无倒计时 ⇒ `status=expired` 且 `expired: true`」推断，终端单独归入「已逾期」分组并显示「❗已逾期」；`未开始` 无倒计时不算逾期。
- `div.time` 过期时 class 可能含 `over`，文本变「已过期」之类。
- 空课程显示「暂无作业」，页头计数 0/0。

### 4.4 修正旧结论

- 旧 NOTES 说「`/mooc2/work/list` 只回提示页、课程侧补不到作业」——**错**。缺的只是 `enc=workEnc` 参数。
- 旧 NOTES 说「每个作业的 enc 都不同，无法推算」——对单个作业成立，但**课程级 workEnc 是稳定的**，已足够。

## 5. 反爬

连续快速请求会被导到 `https://mooc1-api.chaoxing.com/antispiderShowVerify.ac`（滑块页）。
脚本里加了请求间隔 + 命中 antispider 后退避重试；重试仍失败就标 `unknown`，不猜。

## 6. 知识点卡片路径（旧原型 scan_course.py，为什么不够用）

- 知识点卡片页（`/mooc-ans/knowledge/cards?...`）里 `mArg.attachments` 只包含**挂在知识点上的**作业；
  实测「人工智能通识I」291 个知识点全为空 —— 它的作业是课程级作业，不挂知识点（线代则正常，能拿到「第五章 章节测验」）。
- `/mooc-ans/work/list` 404。
- 因此旧原型只能用于「作业挂知识点」的课程，主力路径改为 §4 的课程列表页。

## 7. 提交状态与分数

- 主路径：作业列表页每行的 `已完成 / 未交 / 待批阅 / 未开始` 即权威状态，不需要额外请求。
- 兜底（旧 `resolve_status()`，已不在主流程）：请求作业入口 URL 看跳转路径
  - `/work/dowork` → 未完成
  - `/work/view` → 已提交；页面含「待批阅」→ 待批阅；否则看分数
  - 注意：该方法曾把「人工智能通识I 的作业4」误判成 done（旧 JSON 即因此出错），只作兜底不可全信。
- 分数只认 `<span class="resultNum"><i>NN.N</i>分</span>`。
  正文里的「共52题，100分」是题型分值，**不是**得分（之前误读成 100 分就是这个原因）。

## 8. 用法

```bash
python3 fetch_assignments.py --qr                              # 按 .config（首次运行自动生成，填入全部课程）
python3 fetch_assignments.py --qr --courses "人工智能通识I,线性代数"
python3 fetch_assignments.py --qr --courses all                # 本次抓全部课程（忽略 .config）
python3 fetch_assignments.py -u 手机号 -p 密码 --courses "高等数学Ⅰ（1）,思想道德与法治,形势与政策（1）"
python3 scan_course.py --course <cid> --clazz <clid>           # 旧原型（仅对"作业挂知识点"的课程有效）
```

输出：`output/assignments.json`（按 `未交 / 已逾期 / 待批阅 / 已完成 / 未知` 分组打印；JSON 里含每门课的作业、状态、倒计时、入口链接）。

`.config`（默认在脚本目录）：每行一门课程名，行首 `#` = 不需要；空行忽略。
文件不存在时，脚本获取完课程列表后自动创建，并写入账号下全部课程名（全部启用），随后按它匹配抓取。
`--courses` 传了值则本次忽略 `.config`；`--courses all` 抓全部课程。


## 9. 登录缓存（2026-12-08）

- 登录成功（扫码或密码）后，`save_session_cache()` 把 Session 的 cookie 连同 `{user, fid, method}` 写入
  `.user_cache.json`（默认脚本目录；`--cache` 可指定；`os.open(..., 0o600)`，已加入 `.gitignore`）。
- 下次运行 `ensure_login()` 先 `load_session_cache()` → `check_login()` 校验：
  - 通过：复用，不扫码；打印「复用缓存登录态（<savedAt> 保存）」。
  - 失败：打印「缓存登录态已失效，重新登录」，重新走登录流程，成功后覆盖缓存。
  - `--no-cache`：跳过缓存强制重登。
- cookie 序列化保留 `domain/path/secure/expires`（`requests.cookies.create_cookie` + `set_cookie`），
  不能只存 `{name: value}`——同名 cookie 跨域会串。
- 每次启动仍有 1 次 `check_login()` 请求（notice.chaoxing.com），用来判断缓存是否还有效。
- 缓存里是登录凭证：别提交、别外传；「退出登录」= 删文件。
