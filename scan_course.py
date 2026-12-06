#!/usr/bin/env python3
"""课程侧作业扫描（补收件箱只能看最近 20 条通知的缺口）。

思路：课程目录页 `studentcourse` 能拿到全部知识点 id → 逐知识点请求 `cards` 页
（num=0/1/2 三张卡）→ 页面内联的 `mArg.attachments` 里有每个作业的
workid / title / enc → 拼 `intoexamorwork` 链接判定状态。

用法：
  python3 scan_course.py -u <账号> -p <密码> --course 265819908 --clazz 154434405 \
      [--filter '实验|Raptor'] [--max-kp 50]
"""
import argparse
import json
import re
import sys

import requests

import fetch_assignments as fa

CARD_NUMS = ("0", "1", "2")


def get_kps(s: requests.Session, course_id: str, clazz_id: str, cpi: str = "562459172") -> list:
    """课程目录页 → [(kp_id, title)]"""
    url = (
        "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
        f"?courseid={course_id}&clazzid={clazz_id}&cpi={cpi}&ut=s"
        "&t=1796287768428&userId=462940763"
        "&enc2=a8fc6ed07a655641b4f601ca866c2c03"
        "&stuenc=6360089faa23e6c233020401374213a5"
    )
    html = s.get(url, timeout=30).text
    out, seen = [], set()
    for m in re.finditer(r'id="cur(\d+)"', html):
        kp = m.group(1)
        if kp in seen:
            continue
        seen.add(kp)
        # 标题：往后找最近的 title="..." 或 >名字<
        seg = html[m.end(): m.end() + 600]
        t = re.search(r'title="([^"]{2,60})"', seg)
        out.append((kp, (t.group(1) if t else "").strip()))
    return out


def parse_attachments(html: str) -> list:
    """从 cards 页内联的 `mArg = {...}` 里取 attachments（只保留 module=work）。"""
    idx = html.rfind("mArg = {")
    if idx < 0:
        return []
    raw = html[idx + len("mArg = "):]
    try:
        data, _ = json.JSONDecoder().raw_decode(raw)
    except Exception:
        return []
    res = []
    for a in data.get("attachments") or []:
        prop = a.get("property") or {}
        if prop.get("module") != "work":
            continue
        res.append({
            "jobid": prop.get("jobid") or a.get("jobid") or "",
            "workid": prop.get("workid") or "",
            "title": prop.get("title") or "",
            "enc": a.get("enc") or "",
        })
    return res


def find_works(s, course_id, clazz_id, kps, kp_filter=None, max_kp=0):
    works, checked = {}, 0
    for kp, title in kps:
        if kp_filter and not re.search(kp_filter, title):
            continue
        checked += 1
        if max_kp and checked > max_kp:
            break
        for num in CARD_NUMS:
            url = (
                "https://mooc1.chaoxing.com/mooc-ans/knowledge/cards"
                f"?clazzid={clazz_id}&courseid={course_id}&knowledgeid={kp}"
                f"&num={num}&ut=s&cpi=562459172&v=2025-0424-1038-3&mooc2=1"
            )
            try:
                html = s.get(url, timeout=25).text
            except Exception:
                continue
            for a in parse_attachments(html):
                wid = a.get("workid") or ""
                if not wid or wid in works:
                    continue
                a["kp"], a["kpTitle"], a["num"] = kp, title, num
                works[wid] = a
            print(f"  kp {kp} num={num}: 累计 {len(works)} 个作业", flush=True)
    return works


def work_url(course_id, clazz_id, workid, enc):
    return (f"https://mooc1-api.chaoxing.com/examApi/intoexamorwork"
            f"?taskrefId={workid}&courseId={course_id}&classId={clazz_id}"
            f"&workOrExam=work&enc={enc}")


def main():
    ap = argparse.ArgumentParser(description="按课程扫描全部作业（补通知缺失）")
    ap.add_argument("-u", "--user")
    ap.add_argument("-p", "--passwd")
    ap.add_argument("--course", required=True, help="courseId")
    ap.add_argument("--clazz", required=True, help="clazzId / classId")
    ap.add_argument("--filter", default="", help="只扫标题匹配该正则的知识点，如 '实验|Raptor'")
    ap.add_argument("--max-kp", type=int, default=0, help="最多扫多少个知识点（0=全部）")
    ap.add_argument("-o", "--out", default="output/course_works.json")
    ap.add_argument("--no-status", dest="status", action="store_false", default=True)
    args = ap.parse_args()

    user = args.user or input("学习通手机号/超星号: ").strip()
    pwd = args.passwd or fa.getpass.getpass("学习通密码: ")
    s = fa.login(user, pwd, "200")
    if not fa.check_login(s):
        sys.exit("登录失败")

    kps = get_kps(s, args.course, args.clazz)
    print(f"知识点 {len(kps)} 个" + (f"，按 /{args.filter}/ 过滤" if args.filter else ""))
    works = find_works(s, args.course, args.clazz, kps, args.filter or None, args.max_kp)
    print(f"作业 {len(works)} 个")

    for w in works.values():
        w["url"] = work_url(args.course, args.clazz, w["workid"], w["enc"])
        if args.status:
            w.update(fa.resolve_status(s, w["url"]))

    payload = {"meta": {"course": args.course, "clazz": args.clazz,
                        "kpCount": len(kps), "workCount": len(works)},
               "works": list(works.values())}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"写入 {args.out}")

    todo = [w for w in works.values() if w.get("status") == "todo"]
    print(f"\n未完成 {len(todo)}")
    for w in todo:
        print(f"  - [{w.get('kpTitle') or w['kp']}] {w['title']} <todo>")


if __name__ == "__main__":
    main()
