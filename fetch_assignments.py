#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_assignments.py —— 学习通作业抓取器（单文件 / 纯接口 / 无浏览器）

流程：
  登录（二选一）：
    A. 账号密码 ──AES──> passport2.chaoxing.com/fanyalogin
    B. 扫码     ──/refreshQRCode → /createqr → 轮询 /getauthstatus/v2
  拿到 cookie ──>
  notice.chaoxing.com/mobile/notice/getNoticeList（分页）──>
  过滤 attachmentType=25 且含「作业名称：」──> 去重合并 ──> 落盘 JSON

用法：
  python3 fetch_assignments.py                      # 交互式输入账号密码
  python3 fetch_assignments.py -u 手机号 -p 密码 -f 200 -o assignments.json
  python3 fetch_assignments.py --qr                 # 扫码登录（不需要密码，学习通 App 扫二维码）
  python3 fetch_assignments.py --qr --qr-timeout 300
  python3 fetch_assignments.py --no-status          # 只列作业，不判定提交状态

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
import sys
import time
from datetime import datetime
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
        import subprocess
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
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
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
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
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


def main():
    ap = argparse.ArgumentParser(description="学习通收件箱作业抓取 → JSON")
    ap.add_argument("-u", "--user", help="手机号/超星号（不填则交互输入）")
    ap.add_argument("-p", "--passwd", help="密码（不填则交互输入）")
    ap.add_argument("-f", "--fid", default="200", help="学校 fid，默认 200（南信大）")
    ap.add_argument("--qr", action="store_true", help="扫码登录：弹二维码，用学习通 App 扫码确认（不需要密码）")
    ap.add_argument("--qr-timeout", type=int, default=180, help="扫码等待秒数，默认 180")
    ap.add_argument("--qr-dir", default=QR_DIR_DEFAULT, help="二维码存放目录（每次运行只保留最新一张），默认 output/qr")
    ap.add_argument("-o", "--out", default="output/assignments.json", help="输出 JSON 路径（默认 output/assignments.json）")
    ap.add_argument("--with-status", dest="status", action="store_true", default=True,
                    help="请求每条作业页标注 todo/done/pending（默认开启）")
    ap.add_argument("--no-status", dest="status", action="store_false",
                    help="只列作业，不判定提交状态（不发额外请求）")
    ap.add_argument("--keep-notices", action="store_true", help="在 JSON 里保留原始通知条数统计")
    args = ap.parse_args()

    print("[1/3] 登录中 …")
    if args.qr:
        s = login_qr(args.fid, qr_dir=args.qr_dir, timeout_s=args.qr_timeout)
        user = "扫码登录"
    else:
        user = args.user or input("学习通手机号/超星号: ").strip()
        pwd = args.passwd or getpass.getpass("学习通密码: ")
        s = login(user, pwd, args.fid)
    if not check_login(s):
        sys.exit("登录态校验失败（账号或密码错误 / 二维码未确认）")
    print("      登录成功")

    print("[2/3] 拉取收件箱通知 …")
    notices, nstats = fetch_notices(s)
    items = parse_assignments(notices)
    print(f"      通知 {len(notices)} 条（翻了 {nstats['pages']} 页）→ 作业 {len(items)} 个")
    if nstats["capped"]:
        print("      ! 收件箱接口不返回更早的通知：只拿到最近一页，"
              "更早发布的作业不会出现在结果里（课程侧作业列表可补，见 README「已知限制」）")

    if args.status:
        print("[3/3] 判定提交状态 …")
        for it in items:
            it.update(resolve_status(s, it["url"]))
            time.sleep(0.6)
    else:
        print("[3/3] 跳过状态判定（默认会判定，--no-status 可关闭）")
        for it in items:
            it.update({"status": "unknown", "score": "", "viewUrl": ""})

    payload = {
        "meta": {
            "fetchedAt": datetime.now().isoformat(timespec="seconds"),
            "account": ("qr" if user == "扫码登录"
                        else (user[:3] + "****" + user[-2:] if len(user) > 5 else "****")),
            "loginMethod": "qr" if args.qr else "password",
            "fid": args.fid,
            "noticeCount": len(notices),
            "noticePages": nstats["pages"],
            "noticeCapped": nstats["capped"],
            "assignmentCount": len(items),
            "withStatus": bool(args.status),
        },
        "assignments": items,
    }
    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"      写入 {args.out}")

    def line(i):
        flag = "已逾期" if (i["status"] == "todo" and i["expired"]) else i["status"]
        sc = f"  {i['score']}分" if i["score"] else ""
        return f"  - [{i['course']}] {i['title']}  ddl={i['deadline'] or '-'}  <{flag}>{sc}"

    if not args.status:
        print("\n全部作业（未判定状态）：")
        for i in items:
            print(line(i))
    else:
        todo = [i for i in items if i["status"] == "todo"]
        pend = [i for i in items if i["status"] == "pending"]
        done = [i for i in items if i["status"] == "done"]
        other = [i for i in items if i["status"] not in ("todo", "pending", "done")]
        print(f"\n未完成 {len(todo)} | 待批阅 {len(pend)} | 已完成 {len(done)}" +
              (f" | 其他 {len(other)}" if other else ""))
        if todo:
            print("\n未完成：")
            for i in todo:
                print(line(i))
        if pend:
            print("\n已交待批阅：")
            for i in pend:
                print(line(i))
        if done:
            print("\n已完成：")
            for i in done:
                print(line(i))
        if other:
            print("\n状态未知：")
            for i in other:
                print(line(i))


if __name__ == "__main__":
    main()
