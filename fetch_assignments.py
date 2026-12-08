#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_assignments.py —— 学习通作业抓取器（单文件 / 纯接口 / 无浏览器）

流程：
  登录（二选一，登录态会缓存到 .user_cache.json；下次直接复用，--no-cache 强制重登）：
    A. 账号密码 ──AES──> passport2.chaoxing.com/fanyalogin
    B. 扫码     ──/refreshQRCode → /createqr → 轮询 /getauthstatus/v2
  拿到 cookie ──>
  i.chaoxing.com/base → 课程列表接口（/mooc2-ans/visit/courselistdata）取全部课程名 ──>
  按 .config / --courses 给的名字匹配课程（不硬编码课程 id）──>
  逐课程：stucoursemiddle?...&pageHeader=8（作业 tab）拿到 workEnc ──>
  mooc2/work/list 解析作业行（标题 / 状态 / 剩余时间）──> 落盘 JSON

用法：
  python3 fetch_assignments.py -u 手机号 -p 密码 --courses "人工智能通识I,线性代数,程序设计基础"
  python3 fetch_assignments.py --qr --courses "高等数学Ⅰ（1）,思想道德与法治,形势与政策（1）"
  python3 fetch_assignments.py --qr                 # 不传 --courses = 按 .config；--courses all = 全部课程

依赖：requests、cryptography
  pip install requests cryptography
"""

import argparse
import base64
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path

import requests
from urllib.parse import urlparse
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# ─────────────────────────── 常量 ───────────────────────────
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
LOGIN_PAGE = "https://passport2.chaoxing.com/login"
LOGIN_API = "https://passport2.chaoxing.com/fanyalogin"
AES_KEY = b"u2oh6Vu^HWe4_AES"          # login.js 里的 transferKey（t=true 时启用）
QR_REFRESH = "https://passport2.chaoxing.com/refreshQRCode"
QR_IMAGE = "https://passport2.chaoxing.com/createqr"
QR_STATUS = "https://passport2.chaoxing.com/getauthstatus/v2"
NOTICE_BASE = "https://notice.chaoxing.com"
NOTICE_LIST = "/mobile/notice/getNoticeList"
CHECK_LOGIN = "/mobile/notice/checkLogin"
WORK_ATT_TYPE = "25"                    # 25 = 作业/签到/通知卡，靠 content 区分
TIME_RE = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?"
# 作业总分：只认 resultNum 元素，不能用正文「共N题，M分」
SCORE_RE = re.compile(r'<span class="resultNum"[^>]*>\s*<i[^>]*>\s*([0-9.]+)\s*</i>')


# ─────────────────────────── 登录 ───────────────────────────
def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    return s


def aes_encrypt(msg: str) -> str:
    """AES-128-CBC, key=iv=transferKey, PKCS7, 输出 base64 —— 与 login.js 的 encryptByAES 等价"""
    padder = padding.PKCS7(128).padder()
    data = padder.update(msg.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_KEY)).encryptor()
    return base64.b64encode(enc.update(data) + enc.finalize()).decode()


# ───────────────────── 二维码显示 / 轮换 ─────────────────────
QR_DIR_DEFAULT = "output/qr"


def _kitty_escape(png: Path) -> None:
    """用 kitty graphics protocol 直接把 PNG 贴进终端（a=T：传输并显示）。"""
    data = base64.standard_b64encode(png.read_bytes()).decode()
    chunk = 4096
    parts = [data[i:i + chunk] for i in range(0, len(data), chunk)] or [""]
    out = []
    for idx, part in enumerate(parts):
        more = 1 if idx < len(parts) - 1 else 0
        head = "\033_Ga=T,f=100," + (f"m={more};" if idx < len(parts) - 1 else "m=0;")
        out.append(head + part + "\033\\")
    sys.stdout.write("".join(out))
    sys.stdout.write("\n")
    sys.stdout.flush()


def show_qr(png: Path) -> None:
    """尽量把二维码画在终端里：kitty → kitten icat → xdg-open → 只给路径。"""
    try:
        if os.environ.get("KITTY_WINDOW_ID"):
            _kitty_escape(png)
            return
    except Exception:
        pass
    try:
        if shutil.which("kitten"):
            subprocess.run(["kitten", "icat", "--clear", str(png)], check=False,
                           stdout=sys.stdout, stderr=subprocess.DEVNULL)
            return
        if os.name == "nt":
            os.startfile(str(png))  # type: ignore[attr-defined]
            return
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(png)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    print(f"[扫码登录] 终端不支持贴图，请手动打开: {png}")


def qr_path_for(qr_dir: str | Path = QR_DIR_DEFAULT) -> Path:
    """生成带时间戳的二维码路径，并清掉目录里此前的二维码（只留最新一张）。"""
    d = Path(qr_dir)
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("qr_*.png"):
        try:
            old.unlink()
        except OSError:
            pass
    return d / f"qr_{datetime.now():%Y%m%d-%H%M%S}.png"


def login_qr(fid: str = "200", refer: str = "https://i.chaoxing.com/base",
             qr_dir: str | Path = QR_DIR_DEFAULT, timeout_s: int = 180,
             poll_s: float = 3.0) -> requests.Session:
    """扫码登录：把二维码存成图片并自动弹出，用学习通 App 扫码确认。

    与网页 JS 完全同源的 4 步：
      1. GET  /login               建立会话 cookie（同时页面里有 uuid/enc，但这里直接换新码）
      2. POST /refreshQRCode       -> {uuid, enc}
      3. GET  /createqr?uuid=&fid= 二维码图片（约 270x270 JPEG）
      4. POST /getauthstatus/v2    轮询：未扫 type=3 / 失效 type=2 / 成功 status=true

    成功后 cookie 落在同一个 Session 上，后续请求直接复用，不需要任何密码。
    """
    s = new_session()
    s.get(LOGIN_PAGE, params={"fid": fid, "refer": refer}, timeout=30)

    def new_qr():
        d = s.post(QR_REFRESH, timeout=30).json()
        return d.get("uuid"), d.get("enc")

    uuid, enc = new_qr()
    if not uuid:
        raise SystemExit("二维码创建失败：/refreshQRCode 未返回 uuid")

    qp = qr_path_for(qr_dir)
    qp.write_bytes(s.get(QR_IMAGE, params={"uuid": uuid, "fid": fid}, timeout=30).content)
    print(f"[扫码登录] 二维码: {qp}（{timeout_s}s 内有效，失效会自动换码）")
    show_qr(qp)
    print("[扫码登录] 用学习通 App 扫一扫，并在手机上确认")

    deadline = time.time() + timeout_s
    refreshes = 0
    while time.time() < deadline:
        time.sleep(poll_s)
        try:
            d = s.post(QR_STATUS, data={"enc": enc, "uuid": uuid,
                                        "doubleFactorLogin": 0,
                                        "forbidotherlogin": "false"}, timeout=15).json()
        except Exception as exc:
            print(f"[扫码登录] 轮询异常，忽略: {exc}")
            continue
        if d.get("status"):
            if d.get("containTwoFactorLogin"):
                raise SystemExit("[扫码登录] 该账号需要双因子验证，请先在浏览器手动登录，再用 --cookie 方式")
            print("[扫码登录] 登录成功")
            return s
        if str(d.get("type")) == "2":  # 二维码失效
            if refreshes >= 3:
                raise SystemExit("[扫码登录] 二维码多次失效，放弃")
            refreshes += 1
            uuid, enc = new_qr()
            qp = qr_path_for(qr_dir)          # 换码同时清掉旧图
            qp.write_bytes(s.get(QR_IMAGE, params={"uuid": uuid, "fid": fid}, timeout=30).content)
            print(f"[扫码登录] 二维码已刷新（第 {refreshes} 次）: {qp}")
            show_qr(qp)
        else:
            print(f"[扫码登录] 等待扫码… ({d.get('mes', '')})", end="\r", flush=True)
    raise SystemExit("[扫码登录] 等待超时，请重试")


def login(uname: str, pwd: str, fid: str = "200", refer: str = "https://i.chaoxing.com/base") -> requests.Session:
    s = new_session()
    page = s.get(LOGIN_PAGE, params={"fid": fid, "refer": refer}, timeout=20)
    page.raise_for_status()

    m = re.search(r'id="t"[^>]*value="([^"]*)"', page.text)
    t_flag = m.group(1) if m else "true"
    if re.search(r"needVcode\s*=\s*1|id=\"needVcode\"[^>]*value=\"1\"", page.text):
        raise RuntimeError("该账号/环境需要图形验证码，请先在浏览器登录一次，或改用 --cookie 模式")

    payload = {
        "fid": fid,
        "uname": aes_encrypt(uname) if t_flag == "true" else uname,
        "password": aes_encrypt(pwd) if t_flag == "true" else pwd,
        "refer": refer,
        "t": t_flag,
        "forbidotherlogin": "false",
        "validate": "",
        "doubleFactorLogin": "0",
        "independentId": "0",
    }
    r = s.post(LOGIN_API, data=payload, timeout=20,
               headers={"X-Requested-With": "XMLHttpRequest", "Referer": page.url})
    try:
        j = r.json()
    except Exception:
        raise RuntimeError("登录接口返回非 JSON：" + r.text[:200])

    if j.get("containTwoFactorLogin"):
        raise RuntimeError("该账号开启双因子验证，需人工登录")
    if j.get("weakpwd"):
        raise RuntimeError("密码过弱，需先在网页端改密")
    if not j.get("status"):
        raise RuntimeError("登录失败：" + str(j.get("msg") or j.get("msg2") or j))

    s.headers.update({"X-Requested-With": "XMLHttpRequest",
                      "Referer": NOTICE_BASE + "/res/pc/mobileHtml/html/inbox.html"})
    return s


def check_login(s: requests.Session) -> bool:
    try:
        return s.post(NOTICE_BASE + CHECK_LOGIN, json={}, timeout=15).json().get("result") == 1
    except Exception:
        return False


# ─────────────────────── 登录态缓存 ───────────────────────
def _cookies_to_list(jar) -> list:
    return [{"name": c.name, "value": c.value, "domain": c.domain,
             "path": c.path, "secure": bool(c.secure), "expires": c.expires}
            for c in jar]


def _cookies_from_list(items: list) -> requests.cookies.RequestsCookieJar:
    jar = requests.cookies.RequestsCookieJar()
    for it in items or []:
        if not it.get("name"):
            continue
        jar.set_cookie(requests.cookies.create_cookie(
            name=it["name"], value=it.get("value", ""),
            domain=it.get("domain") or None,
            path=it.get("path") or "/",
            secure=bool(it.get("secure")),
            expires=it.get("expires"),
        ))
    return jar


def load_session_cache(path: str):
    """从缓存文件恢复 Session；返回 (session | None, meta)。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, {}
    except (OSError, ValueError) as e:
        print(f"      ! 读缓存失败（{path}），忽略：{e}")
        return None, {}
    if not (data.get("cookies") or []):
        return None, {}
    s = new_session()
    s.cookies = _cookies_from_list(data["cookies"])
    meta = data.get("meta") or {}
    meta.setdefault("savedAt", data.get("savedAt"))
    return s, meta


def save_session_cache(path: str, s: requests.Session, meta: dict) -> None:
    """登录成功后保存 cookie；权限 600（含登录凭证，勿外传）。"""
    data = {"version": 1,
            "savedAt": datetime.now().isoformat(timespec="seconds"),
            "meta": meta,
            "cookies": _cookies_to_list(s.cookies)}
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)          # 原子替换，避免写一半损坏缓存
        try:
            os.chmod(path, 0o600)      # 已有文件的权限不会被 O_CREAT 改
        except OSError:
            pass
    except OSError as e:
        print(f"      ! 写缓存失败（{e}），本次不保存")


def ensure_login(args):
    """优先复用缓存登录态；失效或 --no-cache 时重新登录并写回缓存。

    返回 (session, user, method)。
    """
    method = "qr" if args.qr else "password"
    user = ""
    s = None
    if not args.no_cache:
        s, meta = load_session_cache(args.cache)
        if s is not None and check_login(s):
            user = meta.get("user") or ""
            method = meta.get("method") or method
            print(f"      复用缓存登录态（{meta.get('savedAt', '?')} 保存；--no-cache 强制重登）")
        else:
            if s is not None:
                print("      缓存登录态已失效，重新登录")
            s = None
    if s is None:
        if args.qr:
            s = login_qr(args.fid, qr_dir=args.qr_dir, timeout_s=args.qr_timeout)
            user = "扫码登录"
        else:
            user = args.user or input("学习通手机号/超星号: ").strip()
            pwd = args.passwd or getpass.getpass("学习通密码: ")
            s = login(user, pwd, args.fid)
        if not check_login(s):
            sys.exit("登录态校验失败（账号或密码错误 / 二维码未确认）")
        save_session_cache(args.cache, s, {"user": user, "fid": args.fid, "method": method})
    return s, user, method

# ─────────────────────────── 抓取 ───────────────────────────
def fetch_notices(s: requests.Session, max_pages: int = 50) -> tuple[list, dict]:
    """拉收件箱通知，返回 (notices, stats)。

    分页参数是 **lastValue**（服务端在 lastGetId 字段里返回的游标），不是 lastGetId。
    用错参数时服务端会一直返回同一页 20 条（lastPage 恒 0），这是之前"只拿到 20 条"的原因。
    这里仍用 uuid 去重兜底：某页没有新条目就停，避免死循环。
    """
    out, seen, cursor, page, capped = [], set(), "", 0, False
    while page < max_pages:
        params = {"type": 2, "tag": ""}
        if cursor:
            params["lastValue"] = cursor
        r = s.get(NOTICE_BASE + NOTICE_LIST, params=params, timeout=20)
        r.raise_for_status()
        data = r.json().get("notices") or {}
        lst = data.get("list") or []
        new = 0
        for n in lst:
            key = n.get("uuid") or n.get("idCode")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            out.append(n)
            new += 1
        nxt = data.get("lastGetId") or ""
        page += 1
        if not lst or new == 0 or not nxt or nxt == cursor:
            capped = bool(lst) and new == 0
            break
        cursor = nxt
        if data.get("lastPage"):
            break
    return out, {"pages": page, "unique": len(seen), "capped": capped}


def parse_assignments(notices: list) -> list:
    """通知 → 唯一作业列表（同一 workId 保留截止最晚的一条，附带原始通知 id）"""
    today = datetime.now().strftime("%Y-%m-%d")
    works = {}
    for n in notices:
        try:
            atts = json.loads(n.get("attachment") or "[]")
        except Exception:
            atts = []
        text = (n.get("content") or "").replace("\r", "\n")
        if "作业名称：" not in text:          # 纯签到/公告卡直接跳过
            continue
        m_title = re.search(r"作业名称：\s*([^\n]*)", text)
        m_course = re.search(r"课程名称：\s*([^\n]*)", text)
        m_end = re.search(r"结束时间：\s*(" + TIME_RE + r")", text)
        m_start = re.search(r"开始时间：\s*(" + TIME_RE + r")", text)
        for a in atts:
            if str(a.get("attachmentType")) != WORK_ATT_TYPE:
                continue
            w = a.get("att_web") or {}
            wid = str(a.get("examOrTextId") or w.get("examOrWorkId") or "")
            if not wid:
                continue
            recv = (n.get("receiverArray") or [{}])[0]
            m_tag = re.search(r"courseId(\d+)", n.get("tag") or "")
            rec = {
                "workId": wid,
                "course": (m_course.group(1) if m_course else "").strip(),
                "title": (w.get("title") or (m_title.group(1) if m_title else "")).strip(),
                "startAt": m_start.group(1) if m_start else "",
                "deadline": m_end.group(1) if m_end else "",
                "url": w.get("url", ""),
                "courseId": str(w.get("courseId") or recv.get("courseId") or (m_tag.group(1) if m_tag else "")),
                "clazzId": str(w.get("clazzId") or recv.get("clazzId") or ""),
                "publishAt": n.get("completeTime", ""),
                "sender": n.get("createrName", ""),
                "noticeId": n.get("uuid") or n.get("idCode") or "",
            }
            prev = works.get(wid)
            if not prev or (rec["deadline"] and (not prev["deadline"] or rec["deadline"] > prev["deadline"])):
                works[wid] = rec
    items = list(works.values())
    for it in items:
        it["expired"] = bool(it["deadline"]) and it["deadline"][:10] < today
    items.sort(key=lambda x: (x["deadline"] or "9999-99-99", x["title"]))
    return items


def resolve_status(s: requests.Session, work_url: str, retries: int = 3) -> dict:
    """请求作业页，按跳转路径判定：dowork=未完成，view=已提交。

    分数只认 `<span class="resultNum"><i>NN.N</i>分</span>`；正文「共52题，100分」是题型分值，不能用。
    注意：连续请求太快会被导到 `/antispiderShowVerify.ac`（滑块验证），所以这里带退避重试。
    """
    last_err = ""
    for attempt in range(retries):
        try:
            r = s.get(work_url, allow_redirects=True, timeout=30)
        except Exception as e:
            last_err = str(e)[:120]
            time.sleep(1.5)
            continue

        hit_antispider = "antispider" in r.url.lower()
        path = urlparse(r.url).path
        text = r.text
        score_m = SCORE_RE.search(text)
        score = score_m.group(1) if score_m else None

        if hit_antispider:
            last_err = "antispider"
            time.sleep(3 + attempt * 3)
            continue
        if "/work/dowork" in path:
            return {"status": "todo", "score": None, "viewUrl": r.url}
        if "/work/view" in path:
            if score is not None:
                return {"status": "done", "score": score, "viewUrl": r.url}
            if "待批阅" in text:
                return {"status": "pending", "score": None, "viewUrl": r.url}
            return {"status": "done", "score": None, "viewUrl": r.url}
        return {"status": "unknown", "score": score, "viewUrl": r.url, "path": path}
    return {"status": "unknown", "score": None, "viewUrl": None, "error": last_err or "unknown"}


# ─────────────────── 课程列表页路径（作业列表页直出） ───────────────────
STU_BASE = "https://i.chaoxing.com/base"
COURSE_LIST_API = "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata"
COURSE_MIDDLE = "https://mooc1.chaoxing.com/visit/stucoursemiddle"
COURSE_PAGE_HEADER = "8"           # 课程页的「作业」tab（站点固定枚举，实测四门课一致）

# 列表页「状态」文案 → 内部状态
STATUS_MAP = {
    "已完成": "done",
    "待批阅": "pending",
    "未交": "todo",
    "未开始": "todo",
    "已过期": "expired",   # 逾期是独立状态，不混在「未交」里
    "已结束": "expired",
}

# 课程配置文件：每行一门要抓的课程名，行首加 # = 不需要；空行忽略。
# 文件不存在时会自动创建，并填入账号下的全部课程（默认全部启用）。
CONFIG_HEADER = """# 学习通课程清单：需要抓取的课程保留一行，不需要的在行首加 #。
# 首次运行自动创建，已填入账号下的全部课程（默认全部启用）。
# 按行精确匹配课程名；空行忽略。
"""
CONFIG_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".config")

# 登录态缓存：登录成功后把 cookie 存盘，下次直接复用，免重复扫码。
# 缓存含登录凭证，文件权限 600，已加入 .gitignore。
CACHE_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".user_cache.json")

# 作业行：<li onclick="goTask(this);" data="...任务页..."> ... </li>
WORK_LI_RE = re.compile(r'(<li\b[^>]*\bonclick="goTask\(this\);"[^>]*>)(.*?)</li>', re.S)
WORK_DATA_RE = re.compile(r'\bdata="([^"]+)"')
HTML_TAG_RE = re.compile(r"<[^>]+>")


def _text(fragment: str) -> str:
    return unescape(HTML_TAG_RE.sub("", fragment)).strip()


def parse_courses(html: str) -> list:
    """解析 courseListData 返回的课程卡：courseId / clazzId / cpi / name。"""
    out, seen = [], set()
    for chunk in re.split(r'(?=<div class="course clearfix)', html):
        cid = re.search(r'id="c_(\d+)"', chunk)
        if not cid:
            continue
        clz = re.search(r'class="clazzId"[^>]*value="(\d+)"', chunk)
        cpi = re.search(r'class="curPersonId"[^>]*value="(\d+)"', chunk)
        name = re.search(r'class="course-name[^"]*"[^>]*title="([^"]*)"', chunk)
        key = (cid.group(1), clz.group(1) if clz else "")
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "courseId": key[0],
            "clazzId": key[1],
            "cpi": cpi.group(1) if cpi else "",
            "name": unescape(name.group(1)).strip() if name else "",
        })
    return out


def fetch_courses(s: requests.Session, fid: str) -> list:
    """个人空间 → 交互页 → 课程列表接口，返回全部课程（按页面顺序）。"""
    base = s.get(STU_BASE, timeout=30)
    base.raise_for_status()
    m = re.search(r"https://mooc2-ans\.chaoxing\.com/visit/interaction\?s=[0-9a-zA-Z]+", base.text)
    interaction = m.group(0) if m else ""
    if interaction:
        s.get(interaction, timeout=30)      # 先访问一次，确保会话状态与 Referer
    headers = {"X-Requested-With": "XMLHttpRequest", "Referer": interaction or STU_BASE}
    data = {
        "courseType": "1", "courseFolderId": "", "query": "", "pageHeader": "0",
        "single": "", "superstarClass": "", "isFirefly": "0",
        "courseLevelLabelId": "0", "fid": str(fid), "from": "",
    }
    r = s.post(COURSE_LIST_API, data=data, headers=headers, timeout=30)
    r.raise_for_status()
    return parse_courses(r.text)


def match_courses(courses: list, wanted: list):
    """按课程名匹配：精确优先，找不到再按包含匹配。返回 (命中课程, 未找到的名字)。

    wanted 为空 = 全部课程。
    """
    if not wanted:
        return list(courses), []
    picked, seen, missing = [], set(), []
    for w in wanted:
        w = w.strip()
        if not w:
            continue
        hits = [c for c in courses if c["name"] == w]
        if not hits:
            hits = [c for c in courses if w in c["name"] or c["name"] in w]
        if not hits:
            missing.append(w)
            continue
        for c in hits:
            key = (c["courseId"], c["clazzId"])
            if key not in seen:
                seen.add(key)
                picked.append(c)
    return picked, missing


def load_config(path: str):
    """读 .config 里启用的课程名；文件不存在返回 None。"""
    if not os.path.exists(path):
        return None
    names = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                names.append(line)
    return names


def write_config(path: str, courses: list) -> None:
    """自动创建 .config：写入账号下的全部课程（默认全部启用）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(CONFIG_HEADER)
        for c in courses:
            f.write(c["name"] + "\n")


def resolve_wanted(args, courses: list):
    """决定抓哪些课程：--courses 优先；否则读 .config；没有 .config 就创建并全选。

    返回 (wanted, source)：wanted 为空 = 全部课程；
    source ∈ {"all", "cli", "config", "created"}。
    """
    raw = args.courses.strip()
    if raw.lower() == "all":
        return [], "all"
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()], "cli"
    names = load_config(args.config)
    if names is None:
        write_config(args.config, courses)
        return [c["name"] for c in courses], "created"
    return names, "config"


def fetch_course_page(s: requests.Session, course: dict) -> str:
    """进入课程页（作业 tab），返回 302 之后的最终 HTML。"""
    url = (f"{COURSE_MIDDLE}?courseid={course['courseId']}&clazzid={course['clazzId']}"
           f"&cpi={course['cpi']}&ismooc2=1&v=2&pageHeader={COURSE_PAGE_HEADER}")
    r = s.get(url, timeout=30)
    r.raise_for_status()
    return r.text


def parse_course_context(html: str) -> dict:
    """课程页 hidden 字段：courseid/clazzid/cpi/enc/workEnc/t/domain + 课程名。"""
    def field(key: str) -> str:
        m = re.search(r'id="%s"[^>]*value="([^"]*)"' % re.escape(key), html)
        return m.group(1) if m else ""

    name = re.search(r'<dd[^>]*class="[^"]*textHidden[^"]*"[^>]*title="([^"]+)"', html)
    return {
        "courseId": field("courseid"),
        "clazzId": field("clazzid"),
        "cpi": field("cpi"),
        "stuEnc": field("enc"),
        "workEnc": field("workEnc"),
        "t": field("t"),
        "domain": field("moocDomainName") or "https://mooc1.chaoxing.com",
        "name": unescape(name.group(1)).strip() if name else "",
    }


def remaining_to_deadline(text: str, now: datetime = None) -> str:
    """「剩余3天4小时5分钟」→ 绝对时间（精确到分钟）；解析不出返回空串。"""
    m = re.search(r"剩余\s*(?:(\d+)\s*天)?\s*(?:(\d+)\s*小时)?\s*(?:(\d+)\s*分钟)?", text)
    if not m or not any(m.groups()):
        return ""
    days, hours, minutes = (int(x) if x else 0 for x in m.groups())
    now = now or datetime.now()
    return (now + timedelta(days=days, hours=hours, minutes=minutes)).strftime("%Y-%m-%d %H:%M")


def parse_work_list(html: str) -> list:
    """解析作业列表页：workId / 标题 / 状态 / 剩余时间 / 任务链接。"""
    out = []
    for tag, body in WORK_LI_RE.findall(html):
        data = WORK_DATA_RE.search(tag)
        if not data:
            continue
        task_url = unescape(data.group(1))
        wid = re.search(r"[?&]workId=(\d+)", task_url)
        title = re.search(r'<p class="overHidden2[^"]*"[^>]*>(.*?)</p>', body, re.S)
        st = re.search(r'<p class="status[^"]*"[^>]*>(.*?)</p>', body, re.S)
        remain = re.search(r'<div class="time[^"]*"[^>]*>(.*?)</div>', body, re.S)
        status_raw = _text(st.group(1)) if st else ""
        remaining = _text(remain.group(1)) if remain else ""
        # 平台对已截止的作业不再渲染倒计时（.time 节点直接没有）：
        # 「未交」+ 无倒计时 ⇒ 已过截止时间；另外兼容页面直接写「已过期」的情况
        expired = (status_raw == "未交" and not remaining) or ("过期" in remaining)
        status = STATUS_MAP.get(status_raw, "unknown")
        if expired:
            status = "expired"          # 逾期单独成一个状态，不再算作 todo
        out.append({
            "workId": wid.group(1) if wid else "",
            "title": _text(title.group(1)) if title else "",
            "statusRaw": status_raw,
            "status": status,
            "remaining": remaining,
            "deadlineEstimate": remaining_to_deadline(remaining) if remaining else "",
            "expired": expired,
            "url": task_url,
        })
    return out


def fetch_course_works(s: requests.Session, course: dict) -> dict:
    """课程页取 workEnc，再请求作业列表页，返回该课程的结构化结果。"""
    ctx = parse_course_context(fetch_course_page(s, course))
    out = {
        "course": course["name"] or ctx["name"],
        "courseId": course["courseId"],
        "clazzId": course["clazzId"],
        "works": [],
    }
    if not ctx["workEnc"]:
        out["error"] = "课程页未找到 workEnc（可能没有作业 tab，或页面结构变了）"
        return out
    url = (f"{ctx['domain']}/mooc2/work/list?courseId={ctx['courseId']}"
           f"&classId={ctx['clazzId']}&cpi={ctx['cpi']}&ut=s&t={ctx['t']}"
           f"&stuenc={ctx['stuEnc']}&enc={ctx['workEnc']}")
    r = s.get(url, timeout=30)
    r.raise_for_status()
    out["works"] = parse_work_list(r.text)
    return out


def mask_account(user: str) -> str:
    """账号脱敏：扫码 → qr；有手机号 → 前3后2。"""
    if user == "扫码登录":
        return "qr"
    return user[:3] + "****" + user[-2:] if len(user) > 5 else "****"


def collect_assignments(results: list) -> list:
    """各课程的 works 拍平成 assignments（附课程名 / courseId / clazzId）。"""
    items = []
    for res in results:
        for w in res["works"]:
            items.append(dict(w, course=res["course"],
                              courseId=res["courseId"], clazzId=res["clazzId"]))
    return items


def write_json(path: str, payload: dict) -> None:
    """原子写 JSON：先写 .tmp 再 os.replace，避免中途失败留下半截文件。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def print_summary(items: list) -> None:
    """终端汇总：按 未交 / 已逾期 / 待批阅 / 已完成 分组，其余归「状态未知」。"""
    def line(it):
        remain = f"  [{it['remaining']}]" if it["remaining"] else ""
        ddl = f"  ddl≈{it['deadlineEstimate']}" if it["deadlineEstimate"] else ""
        flag = "  ❗已逾期" if it.get("expired") else ""
        return f"  - [{it['course']}] {it['title']}{remain}{ddl}{flag}"

    groups = [("todo", "未交"), ("expired", "已逾期"),
              ("pending", "已交待批阅"), ("done", "已完成")]
    known = {k for k, _ in groups}
    buckets = {k: [i for i in items if i["status"] == k] for k in known}
    other = [i for i in items if i["status"] not in known]
    head = (f"\n未交 {len(buckets['todo'])} | 已逾期 {len(buckets['expired'])} | "
            f"待批阅 {len(buckets['pending'])} | 已完成 {len(buckets['done'])}")
    print(head + (f" | 其他 {len(other)}" if other else ""))
    for key, label in groups:
        if buckets[key]:
            print(f"\n{label}：")
            for i in buckets[key]:
                print(line(i))
    if other:
        print("\n状态未知：")
        for i in other:
            print(line(i))


def parse_args():
    ap = argparse.ArgumentParser(description="学习通作业抓取（课程列表页版）→ JSON")
    ap.add_argument("-u", "--user", help="手机号/超星号（不填则交互输入）")
    ap.add_argument("-p", "--passwd", help="密码（不填则交互输入）")
    ap.add_argument("-f", "--fid", default="200", help="学校 fid，默认 200（南信大）")
    ap.add_argument("--qr", action="store_true", help="扫码登录：弹二维码，用学习通 App 扫码确认（不需要密码）")
    ap.add_argument("--qr-timeout", type=int, default=180, help="扫码等待秒数，默认 180")
    ap.add_argument("--qr-dir", default=QR_DIR_DEFAULT, help="二维码存放目录（每次运行只保留最新一张），默认 output/qr")
    ap.add_argument("--courses", default="",
                    help="逗号分隔的课程名（精确优先，找不到再按包含匹配）；不填=读 .config，all=全部课程")
    ap.add_argument("--config", default=CONFIG_DEFAULT,
                    help="课程配置文件（默认脚本目录下 .config；不存在会自动创建并填入全部课程）")
    ap.add_argument("--cache", default=CACHE_DEFAULT,
                    help="登录态缓存文件（默认脚本目录下 .user_cache.json；不存在则登录后写入）")
    ap.add_argument("--no-cache", action="store_true",
                    help="不使用缓存，强制重新扫码/输密码登录")
    ap.add_argument("-o", "--out", default="output/assignments.json", help="输出 JSON 路径（默认 output/assignments.json）")
    # 兼容旧参数：本路径的状态直接来自作业列表页，--no-status 已无意义
    ap.add_argument("--with-status", dest="status", action="store_true", default=True, help=argparse.SUPPRESS)
    ap.add_argument("--no-status", dest="status", action="store_false",
                    help="兼容旧参数：本路径状态直接来自列表页，开关无效")
    return ap.parse_args()


def main():
    args = parse_args()

    print("[1/4] 登录中 …")
    try:
        s, user, method = ensure_login(args)
    except RuntimeError as e:                     # 登录接口的业务错误（验证码/双因子/密码错误）
        sys.exit(f"登录失败：{e}")
    print("      登录成功")

    print("[2/4] 获取课程列表 …")
    try:
        courses = fetch_courses(s, args.fid)
    except requests.RequestException as e:
        sys.exit(f"获取课程列表失败：{e}")
    print(f"      共 {len(courses)} 门课程：")
    for idx, c in enumerate(courses, 1):
        print(f"        {idx:2d}. {c['name']}  ({c['courseId']}/{c['clazzId']})")

    wanted, source = resolve_wanted(args, courses)
    if source == "all":
        print("      抓取全部课程")
    elif source == "created":
        print(f"      已创建配置 {args.config}"
              f"（{len(wanted)} 门课程，默认全部启用；不需要的课程在行首加 #）")
    else:
        print(f"      课程来自 {args.config}：启用 {len(wanted)} 门")
    if source == "config" and not wanted:
        sys.exit(f"{args.config} 里没有启用的课程（行首 # 表示不需要）")

    picked, missing = match_courses(courses, wanted)
    if wanted:
        print(f"      按名字匹配到 {len(picked)} 门")
        for w in missing:
            print(f"      ! 没找到课程：{w}")
    if not picked:
        sys.exit("没有匹配到任何课程，已退出")

    print("[3/4] 抓取课程作业列表 …")
    results = []
    for c in picked:
        try:
            res = fetch_course_works(s, c)
        except Exception as e:                     # 单门课失败不影响整体
            res = {"course": c["name"], "courseId": c["courseId"],
                   "clazzId": c["clazzId"], "works": [], "error": str(e)[:150]}
        results.append(res)
        note = f"  ! {res['error']}" if res.get("error") else ""
        print(f"        {c['name']}: {len(res['works'])} 条{note}")
        time.sleep(0.5)

    items = collect_assignments(results)

    print("[4/4] 落盘 …")
    payload = {
        "meta": {
            "fetchedAt": datetime.now().isoformat(timespec="seconds"),
            "account": mask_account(user),
            "loginMethod": method,
            "fid": args.fid,
            "courseCount": len(courses),
            "scannedCourses": [
                dict({"name": r["course"], "workCount": len(r["works"])},
                     **({"error": r["error"]} if r.get("error") else {}))
                for r in results
            ],
            "workCount": len(items),
            "expiredCount": sum(1 for it in items if it["status"] == "expired"),
        },
        "courses": results,
        "assignments": items,
    }
    write_json(args.out, payload)
    print(f"      写入 {args.out}")
    print_summary(items)


if __name__ == "__main__":
    main()
