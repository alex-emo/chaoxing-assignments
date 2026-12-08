# -*- coding: utf-8 -*-
"""fetch_assignments.py 纯解析/工具函数单测（不联网）。运行：python3 -m unittest discover -s tests"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fetch_assignments as f  # noqa: E402

COURSES_HTML = """
<div class="course clearfix  learnCourse stu_154434405" info="154434405_562459172" roleid="stu_154434405" id="c_265819908">
  <input type="hidden" class="clazzId" name="clazzId" value="154434405">
  <input type="hidden" class="courseId" name="courseId" value="265819908">
  <input type="hidden" class="curPersonId" name="curPersonId" value="562459172">
  <span class="course-name overHidden2" title="人工智能通识I">人工智能通识I</span>
</div>
<div class="course clearfix  learnCourse stu_154434405" id="c_265819908">
  <input type="hidden" class="clazzId" name="clazzId" value="154434405">
  <input type="hidden" class="courseId" name="courseId" value="265819908">
  <input type="hidden" class="curPersonId" name="curPersonId" value="562459172">
  <span class="course-name overHidden2" title="人工智能通识I">人工智能通识I</span>
</div>
<div class="course clearfix  learnCourse stu_153449564" id="c_266628541">
  <input type="hidden" class="clazzId" name="clazzId" value="153449564">
  <input type="hidden" class="courseId" name="courseId" value="266628541">
  <input type="hidden" class="curPersonId" name="curPersonId" value="562459172">
  <span class="course-name overHidden2" title="线性代数">线性代数</span>
</div>
"""

COURSE_PAGE_HTML = """
<input id="courseid" type="hidden" value="265819908">
<input id="clazzid" type="hidden" value="154434405">
<input id="cpi" type="hidden" value="562459172">
<input id="enc" type="hidden" value="aa444c4210acf987fd13d043662a4c60">
<input id="workEnc" type="hidden" value="b38302f8bae5f2e7d1ad81244efc17b1">
<input id="t" type="hidden" value="1796554449073">
<input id="moocDomainName" type="hidden" value="https://mooc1.chaoxing.com">
<dd class="textHidden colorDeep" title="人工智能通识I">人工智能通识I</dd>
"""

def li(title: str, status: str, remain: str = "", wid: str = "1") -> str:
    time_html = f'<div class="time notOver"><img src="x"/>{remain}</div>' if remain else ""
    return f'''<li onclick="goTask(this);" data="https://mooc1.chaoxing.com/mooc-ans/mooc2/work/task?courseId=1&amp;classId=2&amp;cpi=3&amp;workId={wid}&amp;answerId=9&amp;enc=x">
  <div class="right-content"><p class="overHidden2 fl">{title}</p>
  <p class="status fl">{status}</p>{time_html}</div>
</li>'''

WORK_HTML = "".join([
    li("作业8", "已完成", "剩余53小时25分钟", "8"),
    li("作业10", "未交", "剩余94小时11分钟", "10"),
    li("作业4", "未交", "", "4"),
    li("实验报告2", "待批阅", "剩余2天", "5"),
    li("报告8", "未开始", "", "6"),
    li("老作业", "未交", "已过期", "7"),
])


class ParseTests(unittest.TestCase):
    def test_parse_courses_dedup(self):
        courses = f.parse_courses(COURSES_HTML)
        self.assertEqual(len(courses), 2)
        self.assertEqual(courses[0]["courseId"], "265819908")
        self.assertEqual(courses[0]["clazzId"], "154434405")
        self.assertEqual(courses[0]["cpi"], "562459172")
        self.assertEqual(courses[0]["name"], "人工智能通识I")

    def test_parse_course_context(self):
        ctx = f.parse_course_context(COURSE_PAGE_HTML)
        self.assertEqual(ctx["courseId"], "265819908")
        self.assertEqual(ctx["stuEnc"], "aa444c4210acf987fd13d043662a4c60")
        self.assertEqual(ctx["workEnc"], "b38302f8bae5f2e7d1ad81244efc17b1")
        self.assertEqual(ctx["t"], "1796554449073")
        self.assertEqual(ctx["domain"], "https://mooc1.chaoxing.com")
        self.assertEqual(ctx["name"], "人工智能通识I")

    def test_parse_work_list(self):
        works = {w["workId"]: w for w in f.parse_work_list(WORK_HTML)}
        self.assertEqual(len(works), 6)
        self.assertEqual(works["8"]["status"], "done")
        self.assertEqual(works["10"]["status"], "todo")
        self.assertEqual(works["10"]["remaining"], "剩余94小时11分钟")
        self.assertEqual(works["4"]["status"], "expired")
        self.assertTrue(works["4"]["expired"])
        self.assertEqual(works["5"]["status"], "pending")
        self.assertEqual(works["6"]["status"], "todo")           # 未开始且无倒计时 ≠ 逾期
        self.assertFalse(works["6"]["expired"])
        self.assertEqual(works["7"]["status"], "expired")        # 页面直接写「已过期」
        self.assertIn("workId=8", works["8"]["url"])

    def test_remaining_to_deadline(self):
        now = datetime(2026, 12, 6, 18, 0)
        self.assertEqual(f.remaining_to_deadline("剩余53小时25分钟", now), "2026-12-08 23:25")
        self.assertEqual(f.remaining_to_deadline("剩余3天4小时5分钟", now), "2026-12-09 22:05")
        self.assertEqual(f.remaining_to_deadline("剩余125小时28分钟", now), "2026-12-11 23:28")
        self.assertEqual(f.remaining_to_deadline("剩余", now), "")
        self.assertEqual(f.remaining_to_deadline("", now), "")

    def test_match_courses(self):
        courses = f.parse_courses(COURSES_HTML)
        picked, missing = f.match_courses(courses, [])
        self.assertEqual(len(picked), 2)
        self.assertEqual(missing, [])
        picked, missing = f.match_courses(courses, ["人工智能通识I", "线性代数"])
        self.assertEqual({c["name"] for c in picked}, {"人工智能通识I", "线性代数"})
        picked, missing = f.match_courses(courses, ["线性"])
        self.assertEqual([c["name"] for c in picked], ["线性代数"])
        picked, missing = f.match_courses(courses, ["不存在的课"])
        self.assertEqual(picked, [])
        self.assertEqual(missing, ["不存在的课"])


class ConfigTests(unittest.TestCase):
    def test_load_missing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(f.load_config(os.path.join(d, ".config")))

    def test_write_then_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", ".config")
            f.write_config(path, [{"name": "人工智能通识I"}, {"name": "线性代数"}])
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("人工智能通识I", text)
            self.assertTrue(text.startswith("#"))
            self.assertEqual(f.load_config(path), ["人工智能通识I", "线性代数"])

    def test_comment_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".config")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# 注释\n人工智能通识I\n\n#线性代数\n")
            self.assertEqual(f.load_config(path), ["人工智能通识I"])

    def test_resolve_wanted_sources(self):
        class A:
            courses = ""
            config = os.path.join(tempfile.gettempdir(), "no-such-config-xyz")
        courses = f.parse_courses(COURSES_HTML)
        A.courses = "all"
        self.assertEqual(f.resolve_wanted(A, courses), ([], "all"))
        A.courses = "线性代数"
        self.assertEqual(f.resolve_wanted(A, courses), (["线性代数"], "cli"))


class CacheTests(unittest.TestCase):
    def test_cookie_roundtrip_and_perms(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".user_cache.json")
            s = f.new_session()
            s.cookies.set("_uid", "462940763", domain=".chaoxing.com", path="/")
            s.cookies.set("uf", "abc", domain="chaoxing.com", path="/", secure=True)
            f.save_session_cache(path, s, {"user": "扫码登录", "fid": "200", "method": "qr"})
            self.assertTrue(os.path.exists(path))
            self.assertFalse(os.path.exists(path + ".tmp"))
            if os.name != "nt":
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            s2, meta = f.load_session_cache(path)
            self.assertEqual(meta["user"], "扫码登录")
            self.assertEqual(meta["method"], "qr")
            self.assertTrue(meta["savedAt"])
            got = {c.name: (c.value, c.domain, c.secure) for c in s2.cookies}
            self.assertEqual(got["_uid"], ("462940763", ".chaoxing.com", False))
            self.assertEqual(got["uf"], ("abc", "chaoxing.com", True))

    def test_corrupt_and_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".user_cache.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{bad json")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(f.load_session_cache(path), (None, {}))
            self.assertIn("读缓存失败", out.getvalue())
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"cookies": []}, fh)
            self.assertEqual(f.load_session_cache(path)[0], None)


class OutputTests(unittest.TestCase):
    def test_mask_account(self):
        self.assertEqual(f.mask_account("扫码登录"), "qr")
        self.assertEqual(f.mask_account("13812345678"), "138****78")
        self.assertEqual(f.mask_account(""), "****")

    def test_collect_assignments(self):
        results = [{"course": "A", "courseId": "1", "clazzId": "2",
                    "works": [{"workId": "9", "status": "todo"}]}]
        items = f.collect_assignments(results)
        self.assertEqual(items[0]["course"], "A")
        self.assertEqual(items[0]["courseId"], "1")

    def test_write_json_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "out.json")
            f.write_json(path, {"a": 1})
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"a": 1})
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_print_summary_buckets(self):
        def item(status, expired=False):
            return {"course": "C", "title": "T", "status": status, "expired": expired,
                    "remaining": "", "deadlineEstimate": ""}
        items = [item("todo"), item("expired", True), item("pending"), item("done"), item("weird")]
        out = io.StringIO()
        with redirect_stdout(out):
            f.print_summary(items)
        text = out.getvalue()
        self.assertIn("未交 1 | 已逾期 1 | 待批阅 1 | 已完成 1 | 其他 1", text)
        self.assertIn("状态未知", text)


if __name__ == "__main__":
    unittest.main()
