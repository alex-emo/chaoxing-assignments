#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_assignments.py —— 学习通作业抓取器（单文件 / 纯接口 / 无浏览器）

流程：
  账号密码 ──AES──> passport2.chaoxing.com/fanyalogin ──cookie──>
  notice.chaoxing.com/mobile/notice/getNoticeList（分页）──>
  过滤 attachmentType=25 且含「作业名称：」──> 去重合并 ──> 落盘 JSON

用法：
  python3 fetch_assignments.py                      # 交互式输入账号密码
  python3 fetch_assignments.py -u 手机号 -p 密码 -f 200 -o assignments.json
  python3 fetch_assignments.py --with-status        # 额外标注 未完成/已完成/待审核（会多发 N 个请求）

依赖：requests、cryptography
  pip install requests cryptography
"""

import argparse
import base64
import getpass
import json
import os
import re
import sys
from datetime import datetime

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
def fetch_notices(s: requests.Session, max_pages: int = 100) -> list:
    """收件箱全量分页（每页 20 条）"""
    out, last_id, page = [], "", 0
    while page < max_pages:
        params = {"type": 2, "tag": ""}
        if last_id:
            params["lastGetId"] = last_id
        r = s.get(NOTICE_BASE + NOTICE_LIST, params=params, timeout=20)
        r.raise_for_status()
        data = r.json().get("notices") or {}
        out.extend(data.get("list") or [])
        last_id = data.get("lastGetId") or ""
        if not data.get("lastPage") or not last_id:
            break
        page += 1
    return out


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


def resolve_status(s: requests.Session, work_url: str) -> dict:
    """请求作业页，按跳转路径判定：dowork=未完成，view=已提交。

    分数只认页面里 `<span class="resultNum"><i>NN.N</i>分</span>` —— 这是作业总分；
    正文里的「共52题，100分」是题型分值，不能用。没有 resultNum 说明尚未出分（待批阅）。
    """
    try:
        r = s.get(work_url, allow_redirects=True, timeout=30)
    except Exception as e:
        return {"status": "unknown", "score": None, "viewUrl": None, "error": str(e)[:120]}

    path = urlparse(r.url).path
    text = r.text
    score_m = SCORE_RE.search(text)
    score = score_m.group(1) if score_m else None

    if "/work/dowork" in path:
        return {"status": "todo", "score": None, "viewUrl": r.url}
    if "/work/view" in path:
        if score is not None:
            return {"status": "done", "score": score, "viewUrl": r.url}
        if "待批阅" in text:
            return {"status": "pending", "score": None, "viewUrl": r.url}
        return {"status": "done", "score": None, "viewUrl": r.url}
    return {"status": "unknown", "score": score, "viewUrl": r.url, "path": path}


def main():
    ap = argparse.ArgumentParser(description="学习通收件箱作业抓取 → JSON")
    ap.add_argument("-u", "--user", help="手机号/超星号（不填则交互输入）")
    ap.add_argument("-p", "--passwd", help="密码（不填则交互输入）")
    ap.add_argument("-f", "--fid", default="200", help="学校 fid，默认 200（南信大）")
    ap.add_argument("-o", "--out", default="output/assignments.json", help="输出 JSON 路径（默认 output/assignments.json）")
    ap.add_argument("--with-status", dest="status", action="store_true", default=True,
                    help="请求每条作业页标注 todo/done/pending（默认开启）")
    ap.add_argument("--no-status", dest="status", action="store_false",
                    help="只列作业，不判定提交状态（不发额外请求）")
    ap.add_argument("--keep-notices", action="store_true", help="在 JSON 里保留原始通知条数统计")
    args = ap.parse_args()

    user = args.user or input("学习通手机号/超星号: ").strip()
    pwd = args.passwd or getpass.getpass("学习通密码: ")

    print("[1/3] 登录中 …")
    s = login(user, pwd, args.fid)
    if not check_login(s):
        sys.exit("登录态校验失败（账号或密码错误）")
    print("      登录成功")

    print("[2/3] 拉取收件箱通知 …")
    notices = fetch_notices(s)
    items = parse_assignments(notices)
    print(f"      通知 {len(notices)} 条 → 作业 {len(items)} 个")

    if args.status:
        print("[3/3] 判定提交状态 …")
        for it in items:
            it.update(resolve_status(s, it["url"]))
    else:
        print("[3/3] 跳过状态判定（默认会判定，--no-status 可关闭）")
        for it in items:
            it.update({"status": "unknown", "score": "", "viewUrl": ""})

    payload = {
        "meta": {
            "fetchedAt": datetime.now().isoformat(timespec="seconds"),
            "account": user[:3] + "****" + user[-2:] if len(user) > 5 else "****",
            "fid": args.fid,
            "noticeCount": len(notices),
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
