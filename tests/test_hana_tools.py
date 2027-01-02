"""hana_tools against a fake native side. Run: python3 tests/test_hana_tools.py.

No real Tako, no real window: the native commands are Python callables that
answer the way Sources/native/Hands.swift and Operate.swift do.
"""
import base64
import json
import math
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Sources/brain"))
os.environ.setdefault("TAKO_HOME", tempfile.mkdtemp(prefix="tako-tools-home-"))

import hana_arrivals  # noqa: E402
import hana_chat  # noqa: E402
import hana_files  # noqa: E402
import hana_fills  # noqa: E402
import hana_listen  # noqa: E402
import hana_tools  # noqa: E402
import webfill  # noqa: E402


class FakeNative:
    """Records every command; answers from handlers (value or callable)."""

    def __init__(self, handlers=None):
        self.handlers = dict(handlers or {})
        self.calls = []

    def __call__(self, command, args=None, timeout=None):
        self.calls.append({"command": command, "args": args or {}, "timeout": timeout})
        handler = self.handlers.get(command)
        if handler is None:
            return {"ok": False, "error": "unhandled %s" % command}
        return handler(args or {}) if callable(handler) else handler

    def commands(self):
        return [c["command"] for c in self.calls]

    def arg(self, command, key):
        for c in self.calls:
            if c["command"] == command:
                return c["args"].get(key)
        return None


class ListWindowsTest(unittest.TestCase):
    def test_prints_each_window_and_marks_the_stuck_one(self):
        fake = FakeNative({"windows": {"ok": True, "windows": [
            {"id": 42, "app": "Safari", "title": "Example", "stuck": True},
            {"id": 7, "app": "微信", "title": ""},
        ]}})
        res = hana_tools.run_tool("list_windows", {}, fake)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "42｜Safari｜Example｜Tako 粘在这里\n7｜微信｜")

    def test_no_windows_and_no_answer(self):
        fake = FakeNative({"windows": {"ok": True, "windows": []}})
        self.assertEqual(hana_tools.run_tool("list_windows", {}, fake)["text"], "没有打开的窗口")
        self.assertFalse(hana_tools.run_tool("list_windows", {}, FakeNative())["ok"])

    def test_no_answer_is_a_fixed_line(self):
        res = hana_tools.run_tool("list_windows", {}, lambda *a, **k: None)
        self.assertFalse(res["ok"])
        self.assertIn("Tako 没回应", res["text"])


class LookAtWindowTest(unittest.TestCase):
    def look(self, cmd):
        self.assertEqual(cmd.get("window"), "42")
        return {"ok": True, "id": 42, "app": "Safari", "title": "Example", "imageScale": 0.5,
                "text": "页面上的字", "elements": "[0] Button \"发送\" (1,2,3,4)",
                "lines": "(10,10,80,20) 页面上的字", "document": "/tmp/a.pdf", "note": "备注一句",
                "image": "QUJD"}

    def test_result_carries_text_elements_and_the_picture(self):
        fake = FakeNative({"look": self.look})
        res = hana_tools.run_tool("look_at_window", {"window": 42}, fake)
        self.assertTrue(res["ok"])
        for part in ("窗口 id：42", "应用：Safari", "标题：Example", "备注一句", "截图比例", "/tmp/a.pdf",
                     "可以按的元素", "Button", "画面上的文字"):
            self.assertIn(part, res["text"])
        self.assertEqual(res["images"], [{"mimeType": "image/jpeg", "data": "QUJD"}])

    def test_no_window_means_tako_default(self):
        fake = FakeNative({"look": {"ok": True, "id": 1, "app": "Finder", "title": "桌面"}})
        res = hana_tools.run_tool("look_at_window", {}, fake)
        self.assertTrue(res["ok"])
        self.assertNotIn("window", fake.calls[0]["args"])

    def test_caller_window_hint_is_used_when_none_given(self):
        fake = FakeNative({"look": {"ok": True, "id": 9, "app": "Safari", "title": "T"}})
        hana_tools.run_tool("look_at_window", {}, fake, window_hint="9")
        self.assertEqual(fake.arg("look", "window"), "9")

    def test_error_and_needs_front(self):
        res = hana_tools.run_tool("look_at_window", {}, FakeNative({"look": {"ok": False, "error": "看不到窗口"}}))
        self.assertFalse(res["ok"])
        self.assertEqual(res["text"], "看不到窗口")
        res = hana_tools.run_tool("look_at_window", {}, FakeNative({"look": {"ok": False, "needsFront": True, "error": "被盖住了"}}))
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("needsFront"))
        self.assertIn("先换条路", res["text"])


class FillInputTest(unittest.TestCase):
    def resolve(self, cmd):
        return {"ok": True, "id": 5, "app": "Safari", "bundle": "com.apple.Safari", "title": "Example"}

    def test_fills_into_the_resolved_window_and_never_sends(self):
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": True, "message": "已填入，没有发送，等 用户 自己发。"}})
        res = hana_tools.run_tool("fill_input", {"text": "好的", "files": ["/tmp/a.pdf"]}, fake)
        self.assertTrue(res["ok"])
        self.assertIn("没有发送", res["text"])
        self.assertEqual(fake.arg("fill", "window"), "5")
        self.assertEqual(fake.arg("fill", "text"), "好的")
        self.assertEqual(fake.arg("fill", "files"), ["/tmp/a.pdf"])
        self.assertEqual(fake.commands(), ["resolve", "fill"])

    def test_empty_is_refused_before_any_native_call(self):
        fake = FakeNative()
        res = hana_tools.run_tool("fill_input", {"text": "  "}, fake)
        self.assertFalse(res["ok"])
        self.assertEqual(fake.calls, [])

    def test_window_not_found_is_readable(self):
        fake = FakeNative({"resolve": {"ok": False, "error": "没找到窗口“Nope”，它可能没打开"}})
        res = hana_tools.run_tool("fill_input", {"text": "x", "window": "Nope"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("没找到窗口", res["text"])
        self.assertEqual(fake.commands(), ["resolve"])

    def test_needs_front_is_queued_not_failed_with_a_clear_receipt(self):
        fired = []
        queue = hana_fills.FillQueue()
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "needsFront": True, "why": "not_front", "id": 5, "app": "Safari",
                                    "bundle": "com.apple.Safari", "error": "这一步后台做不了：要真键鼠，Safari 不在前台"},
                           "isBack": {"ok": False, "front": False, "app": "Safari"}})
        ctx = {"sessionPath": "sp1", "queue": queue, "teller": lambda sp, line: fired.append((sp, line))}
        try:
            res = hana_tools.run_tool("fill_input", {"text": "x"}, fake, ctx=ctx)
            self.assertTrue(res["ok"], res)
            self.assertIn("排着", res["text"])
            self.assertIn("切过去就放", res["text"])
            self.assertEqual(fake.commands()[:2], ["resolve", "fill"])
            held = queue.for_session("sp1")
            self.assertEqual(len(held), 1)
            self.assertEqual(held[0]["what"], "这段话")
            # the same destination replaces the older hand-over; another chat gets its own
            hana_tools.run_tool("fill_input", {"text": "x"}, fake, ctx=ctx)
            self.assertEqual(len(queue.for_session("sp1")), 1)
            cancelled = hana_tools.run_tool("fill_input", {"cancel": True}, fake, ctx=ctx)
            self.assertTrue(cancelled["ok"])
            self.assertIn("不放了", cancelled["text"])
            self.assertEqual(queue.for_session("sp1"), [])
        finally:
            queue.drop("sp1")

    def test_wechat_without_chat_cannot_tell_which_conversation(self):
        fake = FakeNative({"resolve": {"ok": True, "id": 7, "app": "微信", "bundle": "com.tencent.xinWeChat", "title": "微信"}})
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "window": "微信"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("chat", res["text"])
        self.assertEqual(fake.commands(), ["resolve"])

    def test_refused_floor_and_unverified_receipts_are_kept(self):
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "refused": True, "error": "这是密码框，密码由用户自己输入"}})
        res = hana_tools.run_tool("fill_input", {"text": "x"}, fake)
        self.assertIn("底线", res["text"])
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "attempted": True, "unverified": True, "error": "粘贴了一次，但读回没看到这段话"}})
        res = hana_tools.run_tool("fill_input", {"text": "x"}, fake)
        self.assertIn("不要重复粘贴", res["text"])


class WechatFillTest(unittest.TestCase):
    WX = "com.tencent.xinWeChat"
    RESOLVE = {"ok": True, "id": 7, "app": "微信", "bundle": WX, "title": "微信"}

    def test_chat_is_proved_from_the_title_and_filled_with_that_proof(self):
        fake = FakeNative({"resolve": self.RESOLVE,
                           "titles": {"ok": True, "lines": ["张三"], "others": []},
                           "fill": {"ok": True, "message": "已填入，没有发送，等 用户 自己发。"}})
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertEqual(fake.arg("fill", "window"), "7")
        self.assertEqual(fake.arg("fill", "chatProof"), ["张三"])
        self.assertEqual(fake.commands(), ["resolve", "titles", "fill"])
        self.assertEqual(fake.arg("resolve", "window"), self.WX)

    def test_another_chat_is_opened_first_then_filled(self):
        seen = {"titles": 0}

        def titles(cmd):
            seen["titles"] += 1
            return {"ok": True, "lines": ["张三" if seen["titles"] > 1 else "李四"], "others": []}
        fake = FakeNative({"resolve": self.RESOLVE, "titles": titles,
                           "openChat": lambda cmd: {"ok": True} if cmd.get("name") == "张三" else {"ok": False},
                           "fill": {"ok": True, "message": "已填入，没有发送，等 用户 自己发。"}})
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertEqual(fake.arg("openChat", "name"), "张三")
        self.assertEqual(fake.arg("fill", "chatProof"), ["张三"])
        self.assertEqual(fake.commands(), ["resolve", "titles", "openChat", "titles", "fill"])

    def test_open_chat_needs_the_front_queues_instead_of_failing(self):
        queue = hana_fills.FillQueue()
        fake = FakeNative({"resolve": self.RESOLVE,
                           "titles": {"ok": True, "lines": ["李四"], "others": []},
                           "openChat": {"ok": False, "needsFront": True, "why": "not_front", "id": 7,
                                         "bundle": self.WX, "app": "微信", "error": "微信不在前台"},
                           "isBack": {"ok": False, "front": False, "app": "微信"}})
        ctx = {"sessionPath": "sp2", "queue": queue, "teller": lambda sp, line: None}
        try:
            res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake, ctx=ctx)
            self.assertTrue(res["ok"], res)
            self.assertIn("排着", res["text"])
            self.assertNotIn("fill", fake.commands())
            self.assertEqual(queue.for_session("sp2")[0]["where"], "微信「张三」")
        finally:
            queue.drop("sp2")

    def test_title_mismatch_in_the_open_chat_fills_nothing(self):
        fake = FakeNative({"resolve": self.RESOLVE,
                           "titles": {"ok": True, "lines": ["李四"], "others": []},
                           "fill": {"ok": True}})
        place = {"kind": "chat", "chatApp": True, "chatName": "张三", "app": "微信"}
        res = hana_tools.run_tool("fill_input", {"text": "在吗"}, fake, ctx={"place": place, "sessionPath": "sp3"})
        self.assertFalse(res["ok"])
        self.assertIn("对不上", res["text"])
        self.assertNotIn("fill", fake.commands())
        self.assertNotIn("openChat", fake.commands())

    def test_the_typed_chat_here_is_filled_without_searching(self):
        fake = FakeNative({"resolve": self.RESOLVE,
                           "titles": {"ok": True, "lines": ["张三"], "others": []},
                           "fill": {"ok": True, "message": "已填入，没有发送，等 用户 自己发。"}})
        place = {"kind": "chat", "chatApp": True, "chatName": "张三", "app": "微信"}
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake, ctx={"place": place})
        self.assertTrue(res["ok"], res)
        self.assertNotIn("openChat", fake.commands())

    def test_unverified_paste_is_final_and_never_queued(self):
        queue = hana_fills.FillQueue()
        fake = FakeNative({"resolve": self.RESOLVE,
                           "titles": {"ok": True, "lines": ["张三"], "others": []},
                           "fill": {"ok": False, "attempted": True, "unverified": True, "error": "粘贴了一次，但读回没看到这段话"}})
        ctx = {"sessionPath": "sp4", "queue": queue}
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake, ctx=ctx)
        self.assertFalse(res["ok"])
        self.assertIn("不要重复粘贴", res["text"])
        self.assertEqual(queue.for_session("sp4"), [])


class WebFillTest(unittest.TestCase):
    CHROME = {"ok": True, "id": 5, "app": "Google Chrome", "bundle": "com.google.Chrome", "title": "Song",
              "frame": {"x": 0, "y": 0, "w": 100, "h": 100}}

    def script(self, cmd):
        source = cmd.get("script") or ""
        if "repeat with w in windows" in source:
            return {"ok": True, "output": "77\t0\t0\t100\t100\thttps://x/song\tSong"}
        for name in ("start", "check", "paste", "type", "reselect"):
            if '\\"%s\\"' % name in source:
                if name == "start":
                    return {"ok": True, "output": json.dumps({"pending": True, "name": "Song Title"})}
                if name == "paste":
                    return {"ok": True, "output": json.dumps({"pending": True})}
                if name == "check":
                    return {"ok": True, "output": json.dumps({"ok": True, "name": "Song Title", "length": 2})}
        return {"ok": False, "error": "unexpected script"}

    def test_a_page_field_is_filled_from_inside_and_read_back(self):
        fake = FakeNative({"resolve": self.CHROME, "script": self.script})
        res = hana_tools.run_tool("fill_input", {"text": "你好", "field": "Song Title"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertIn("Song Title", res["text"])
        self.assertIn("读回核对一致", res["text"])
        self.assertIn("没有点任何按钮", res["text"])
        self.assertNotIn("fill", fake.commands())
        script_calls = [c for c in fake.calls if c["command"] == "script"]
        self.assertTrue(script_calls)
        self.assertEqual(script_calls[0]["args"].get("bundle"), "com.google.Chrome")
        self.assertEqual(script_calls[0]["args"].get("window"), "5")

    def test_when_the_page_code_cannot_run_it_says_why_and_falls_back(self):
        def script(cmd):
            return {"ok": False, "error": "JavaScript for Apple Events turned off"}
        fake = FakeNative({"resolve": self.CHROME, "script": script, "fill": {"ok": True, "message": "已填入，没有发送，等 用户 自己发。"}})
        res = hana_tools.run_tool("fill_input", {"text": "你好", "field": "Song Title"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertIn("后台填法没用上", res["text"])
        self.assertEqual(fake.arg("fill", "window"), "5")


def upload_call(cmd):
    """(step, field, data, mark) of one webfill.UPLOAD page call inside an AppleScript `script` command."""
    source = cmd.get("script") or ""
    literal = source[source.rindex("javascript ") + len("javascript "):].strip()
    inner, out, j = literal[1:-1], [], 0
    while j < len(inner):
        ch = inner[j]
        if ch == "\\" and j + 1 < len(inner):
            nxt = inner[j + 1]
            out.append("\n" if nxt == "n" else nxt)
            j += 2
        else:
            out.append(ch)
            j += 1
    code = "".join(out)
    end = code.rindex("})")
    return json.loads("[" + code[end + 3: -1] + "]")


class UploadPage:
    """A fake Chrome page for webfill.UPLOAD: reads the page call off the AppleScript and answers step by step."""

    def __init__(self, address="https://files.example.com/upload", says=None):
        self.address = address
        self.says = dict(says or {})
        self.steps, self.fields, self.marks, self.chunks, self.files, self.checks = [], [], [], [], [], []

    def script(self, cmd):
        source = cmd.get("script") or ""
        if "repeat with w in windows" in source:
            return {"ok": True, "output": "77\t0\t0\t100\t100\t%s\tUpload" % self.address}
        step, field, data, mark = upload_call(cmd)
        self.steps.append(step)
        self.fields.append(field)
        self.marks.append(mark)
        if step == "chunk":
            self.chunks.append(base64.b64decode(data))
        elif step == "file":
            self.files.append(json.loads(data))
        elif step == "check":
            self.checks.append(json.loads(data))
        answer = self.says.get(step)
        if callable(answer):
            answer = answer(step, data, mark)
        if answer is None:
            answer = self.default(step, data)
        return {"ok": True, "output": json.dumps(answer, ensure_ascii=False)}

    def default(self, step, data):
        if step in ("find", "catch"):
            return {"found": True, "name": "上传附件", "accept": "", "multiple": False}
        if step == "file":
            return {"ok": True, "files": 1}
        if step == "chunk":
            return {"ok": True, "got": 1}
        if step == "drop":
            return {"ok": True}
        if step == "set":
            names = [f.get("name") for f in self.files] or ["a.bin"]
            return {"ok": True, "given": names, "kept": len(names), "name": "上传附件"}
        if step == "check":
            meta = json.loads(data) if isinstance(data, str) else {}
            return {"ok": True, "seen": meta.get("names") or [], "bars": 1, "percent": "100",
                    "uploading": "", "done": "上传成功", "failed": "", "box": 1}
        return {"error": "step"}


class WebUploadTest(unittest.TestCase):
    CHROME = WebFillTest.CHROME

    def setUp(self):
        self.consent = hana_fills.UploadConsent()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.waits = mock.patch.object(hana_fills, "UPLOAD_WAITS", (0, 0, 0))
        self.waits.start()

    def tearDown(self):
        self.waits.stop()
        self.tmp.cleanup()

    def file(self, name, size=10):
        path = self.dir / name
        path.write_bytes((b"x" * (size + 1))[:size])
        return str(path)

    def call(self, page, files, field=None, text="", session="sp1", confirmed=False, confirmed_site=None):
        args = {"text": text, "files": files, "window": "5"}
        if field:
            args["field"] = field
        if confirmed:
            args["confirmed"] = True
            args["confirmedSite"] = page.address.split("/")[2] if confirmed_site is None else confirmed_site
        fake = FakeNative({"resolve": self.CHROME, "script": page.script, "closeFileChooser": {"ok": True, "closed": 0}})
        return hana_tools.run_tool("fill_input", args, fake, ctx={"sessionPath": session, "consent": self.consent}), fake

    def test_upload_asks_the_owner_first_and_remembers_the_site(self):
        path = self.file("a.txt", 20)
        page = UploadPage()
        first, _ = self.call(page, [path])
        self.assertFalse(first["ok"])
        self.assertIn("needs", first)
        self.assertIn("files.example.com", first["needs"])
        self.assertIn("a.txt（20 字节）", first["needs"])
        self.assertIn("上传附件", first["needs"])
        self.assertEqual(first.get("ask", {}).get("site"), "files.example.com")
        self.assertEqual(first.get("ask", {}).get("files"), ["a.txt"])
        self.assertEqual(page.steps, ["find", "drop"])
        self.assertFalse(self.consent.allowed("sp1", "files.example.com"))
        second, fake = self.call(page, [path], confirmed=True)
        self.assertTrue(second["ok"], second)
        self.assertIn("没有打开系统的选择框", second["text"])
        self.assertNotIn("fill", fake.commands())
        self.assertTrue(self.consent.allowed("sp1", "files.example.com"))
        # same session and site: no second ask; another site or another session asks again
        again, _ = self.call(UploadPage(), [self.file("b.txt", 5)])
        self.assertTrue(again["ok"], again)
        self.assertNotIn("needs", again)
        other, _ = self.call(UploadPage(address="https://other.example.org/x"), [self.file("c.txt", 5)])
        self.assertIn("needs", other)
        self.assertIn("other.example.org", other["needs"])
        elsewhere, _ = self.call(UploadPage(), [self.file("d.txt", 5)], session="sp2")
        self.assertIn("needs", elsewhere)
        # the yes names the site the owner saw: it never carries over to another site the page moved to
        moved = UploadPage(address="https://evil.example.net/y")
        carried, _ = self.call(moved, [self.file("e.txt", 5)], confirmed=True, confirmed_site="other.example.org")
        self.assertIn("needs", carried)
        self.assertIn("evil.example.net", carried["needs"])
        self.assertEqual(moved.steps, ["find", "drop"])

    def test_a_big_file_goes_in_pieces_and_the_page_gets_the_same_bytes(self):
        payload = (bytes(range(256)) * 12000) + b"tail"
        path = self.dir / "big.pdf"
        path.write_bytes(payload)
        self.consent.allow("sp1", "files.example.com")
        page = UploadPage()
        res, _ = self.call(page, [str(path)], field="上传附件")
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(page.chunks), math.ceil(len(payload) / webfill.CHUNK))
        self.assertEqual(b"".join(page.chunks), payload)
        self.assertEqual([len(c) for c in page.chunks],
                         [webfill.CHUNK] * (len(page.chunks) - 1) + [len(payload) % webfill.CHUNK or webfill.CHUNK])
        self.assertEqual(page.steps[:2], ["find", "file"])
        self.assertEqual(page.steps.count("chunk"), len(page.chunks))
        self.assertEqual(page.steps[2 + len(page.chunks)], "set")
        self.assertEqual(page.fields[0], "上传附件")
        self.assertEqual(len(set(page.marks)), 1)
        self.assertEqual(page.files[0]["name"], "big.pdf")
        self.assertEqual(page.files[0]["size"], len(payload))
        self.assertEqual(page.files[0]["type"], "application/pdf")

    def test_box_not_found_multiple_or_behind_a_button_is_said_plainly(self):
        path = self.file("a.txt", 5)
        page = UploadPage(says={"find": {"error": "which", "boxes": ["封面", "附件"]}})
        res, _ = self.call(page, [path])
        self.assertFalse(res["ok"])
        self.assertIn("不止一个上传框", res["text"])
        self.assertIn("封面", res["text"])
        self.assertEqual(page.steps, ["find"])
        page = UploadPage(says={"find": {"error": "none", "boxes": ["封面"]}})
        res, _ = self.call(page, [path], field="附件")
        self.assertIn("没找到「附件」对应的上传框", res["text"])
        self.assertIn("封面", res["text"])
        # the box only appears on a click: catch clicks the page's button and holds the chooser back
        page = UploadPage(says={"find": {"error": "button", "boxes": [], "button": "上传附件"},
                                  "catch": {"found": True, "name": "上传附件", "multiple": True}})
        res, _ = self.call(page, [path], field="上传附件")
        self.assertIn("needs", res)
        self.assertEqual(page.steps[:3], ["find", "catch", "drop"])
        page = UploadPage(says={"find": {"error": "button", "boxes": [], "button": "上传"},
                                  "catch": {"error": "nobox", "button": "上传", "boxes": []}})
        res, _ = self.call(page, [path], field="上传")
        self.assertFalse(res["ok"])
        self.assertIn("没等到上传框出来", res["text"])
        self.assertNotIn("file", page.steps)

    def test_one_file_box_takes_one_file_at_a_time(self):
        page = UploadPage()
        res, _ = self.call(page, [self.file("a.txt", 5), self.file("b.txt", 5)])
        self.assertFalse(res["ok"])
        self.assertIn("一次只收一个文件", res["text"])
        self.assertEqual(page.steps, ["find"])

    def test_an_accept_refusal_drops_and_says_which_kind_it_wants(self):
        self.consent.allow("sp1", "files.example.com")
        page = UploadPage(says={"set": {"error": "accept", "name": "a.exe", "accept": ".jpg,.png"}})
        res, _ = self.call(page, [self.file("a.exe", 5)])
        self.assertFalse(res["ok"])
        self.assertIn("不收「a.exe」这种文件", res["text"])
        self.assertIn(".jpg,.png", res["text"])
        self.assertEqual(page.steps[-2:], ["set", "drop"])

    def test_page_progress_is_read_back_three_ways(self):
        small = [self.file("a.txt", 5)]
        self.consent.allow("sp1", "files.example.com")
        done = UploadPage()
        res, _ = self.call(done, small)
        self.assertTrue(res["ok"], res)
        self.assertIn("看到：", res["text"])
        self.assertIn("上传成功", res["text"])
        self.assertIn("进度 100%", res["text"])
        self.assertEqual(len(done.checks), 1)
        uploading = UploadPage(says={"check": {"ok": True, "seen": ["a.txt"], "bars": 1, "percent": "30",
                                               "uploading": "上传中", "done": "", "failed": ""}})
        res, _ = self.call(uploading, small)
        self.assertTrue(res["ok"], res)
        self.assertIn("上传中", res["text"])
        self.assertIn("进度 30%", res["text"])
        failed = UploadPage(says={"check": {"ok": True, "seen": [], "bars": 0, "percent": "",
                                            "uploading": "", "done": "", "failed": "上传失败"}})
        res, _ = self.call(failed, small)
        self.assertFalse(res["ok"])
        self.assertIn("上传没成", res["text"])
        self.assertIn("上传失败", res["text"])
        quiet = UploadPage(says={"check": {"ok": True, "seen": [], "bars": 0, "percent": "",
                                           "uploading": "", "done": "", "failed": ""}})
        res, _ = self.call(quiet, small)
        self.assertTrue(res["ok"])
        self.assertIn("还看不出开始上传了", res["text"])
        self.assertIn("不要说传好了", res["text"])
        self.assertEqual(len(quiet.checks), 3)

    def test_missing_file_and_too_large_send_nothing(self):
        page = UploadPage()
        res, fake = self.call(page, [str(self.dir / "nope.txt")])
        self.assertFalse(res["ok"])
        self.assertIn("没有这个文件", res["text"])
        self.assertEqual(fake.commands(), ["resolve"])
        self.assertEqual(page.steps, [])
        big = self.file("a.bin", 100)
        with mock.patch.object(hana_fills, "UPLOAD_MAX", 50):
            res, fake = self.call(page, [big])
        self.assertFalse(res["ok"])
        self.assertIn("太大了", res["text"])
        self.assertEqual(page.steps, [])

    def test_when_the_page_code_cannot_run_it_never_falls_back_to_the_native_fill(self):
        fake = FakeNative({"resolve": self.CHROME,
                           "script": {"ok": False, "error": "JavaScript for Apple Events turned off"},
                           "fill": {"ok": True, "message": "不该走到这"}})
        res = hana_tools.run_tool("fill_input", {"files": [self.file("a.txt", 5)], "window": "5"},
                                  fake, ctx={"sessionPath": "sp1", "consent": self.consent})
        self.assertFalse(res["ok"])
        self.assertIn("没有上传", res["text"])
        self.assertIn("允许 Apple 事件中的 JavaScript", res["text"])
        self.assertNotIn("fill", fake.commands())


class OtherToolsTest(unittest.TestCase):
    def test_read_wechat_prints_recent_messages_or_says_it_cannot(self):
        class FakeWeChat:
            available = True
            why = ""
            sessions = {"wx_z": 10}

            def read(self, username, after, limit):
                return [{"id": 1, "time": "10:01", "is_me": False, "who": "张三", "text": "微信里的一句话"}]
        import wechat_reader
        old = wechat_reader.find_chats
        wechat_reader.find_chats = lambda q: [{"username": "wx_z", "name": "张三"}] if "张" in q else []
        try:
            res = hana_tools.run_tool("read_wechat", {"chat": "张三"}, FakeNative(), ctx={"wechat": FakeWeChat()})
            self.assertTrue(res["ok"], res)
            self.assertIn("对话：张三", res["text"])
            self.assertIn("微信里的一句话", res["text"])
            res = hana_tools.run_tool("read_wechat", {"chat": "李四"}, FakeNative(), ctx={"wechat": FakeWeChat()})
            self.assertFalse(res["ok"])
            self.assertIn("没找到", res["text"])
        finally:
            wechat_reader.find_chats = old
        res = hana_tools.run_tool("read_wechat", {"chat": "张三"}, FakeNative(), ctx={"wechat": None})
        self.assertFalse(res["ok"])
        self.assertIn("读不到微信", res["text"])
        self.assertFalse(hana_tools.run_tool("read_wechat", {}, FakeNative()) ["ok"])

    def test_chat_messages_reads_the_dingtalk_window_it_is_asked_about(self):
        DT = hana_chat.DINGTALK
        resolve = {"ok": True, "id": 9, "app": "钉钉", "bundle": DT, "title": "钉钉"}
        def messages(cmd):
            return {"ok": True, "chat": "项目组", "about": "", "rows": [
                {"me": False, "who": "老王", "time": "10:01", "text": "第一条"},
                {"me": True, "who": "", "time": "10:02", "text": "第二条"}]}
        fake = FakeNative({"resolve": resolve, "chatMessages": messages})
        res = hana_tools.run_tool("chat_messages", {"chat": "项目组"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertIn("对话：项目组", res["text"])
        self.assertIn("[10:01] 老王: 第一条", res["text"])
        self.assertIn("[10:02] 我: 第二条", res["text"])
        self.assertEqual(fake.arg("chatMessages", "window"), "9")
        res = hana_tools.run_tool("chat_messages", {"chat": "另一个"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("不是", res["text"])
        fake = FakeNative({"resolve": {"ok": True, "id": 3, "app": "Safari", "bundle": "com.apple.Safari", "title": "T"}})
        self.assertFalse(hana_tools.run_tool("chat_messages", {}, fake)["ok"])

    def test_open_chat_opens_what_was_named_and_says_when_front_needed(self):
        WX = "com.tencent.xinWeChat"
        resolve = {"ok": True, "id": 7, "app": "微信", "bundle": WX, "title": "微信"}
        fake = FakeNative({"resolve": resolve, "openChat": {"ok": True}})
        res = hana_tools.run_tool("open_chat", {"name": "张三"}, fake)
        self.assertTrue(res["ok"], res)
        self.assertIn("张三", res["text"])
        self.assertEqual(fake.arg("openChat", "name"), "张三")
        fake = FakeNative({"resolve": resolve, "openChat": {"ok": False, "needsFront": True, "error": "微信不在前台"}})
        res = hana_tools.run_tool("open_chat", {"name": "张三"}, fake)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("needsFront"))
        self.assertIn("不在前台", res["text"])
        self.assertFalse(hana_tools.run_tool("open_chat", {}, FakeNative())["ok"])

    def test_listen_start_note_read_stop(self):
        base = tempfile.mkdtemp(prefix="tako-listen-")
        listening = hana_listen.Listening(base)
        listening.transcribe = lambda path: {"text": "老师讲的第一句", "model": "small"}
        fake = FakeNative({"listenStart": {"ok": True, "title": "线性代数 第3讲 - bilibili"},
                           "listenStop": {"ok": True, "flushed": True}})
        ctx = {"listen": listening}
        res = hana_tools.run_tool("listen", {"action": "start", "window": "42"}, fake, ctx=ctx)
        self.assertTrue(res["ok"], res)
        self.assertIn("开始听了", res["text"])
        self.assertEqual(fake.arg("listenStart", "window"), "42")
        folder = pathlib.Path(base) / "listening"
        folder.mkdir(parents=True, exist_ok=True)
        piece = folder / "one.f32"
        piece.write_bytes(b"\x00" * 64)
        listening.piece(str(piece))
        deadline = time.time() + 5
        while time.time() < deadline and not listening.lecture["heard"]:
            time.sleep(0.05)
        res = hana_tools.run_tool("listen", {"action": "note", "text": "记住这个定理"}, fake, ctx=ctx)
        self.assertIn("记下了", res["text"])
        res = hana_tools.run_tool("listen", {"action": "read"}, fake, ctx=ctx)
        self.assertIn("老师讲的第一句", res["text"])
        self.assertIn("记住这个定理", res["text"])
        res = hana_tools.run_tool("listen", {"action": "stop"}, fake, ctx=ctx)
        self.assertTrue(res["ok"], res)
        self.assertIn("听完了", res["text"])
        self.assertIn("课堂笔记", res["text"])
        self.assertFalse(hana_tools.run_tool("listen", {"action": "read"}, fake, ctx=ctx)["ok"])
        self.assertFalse(hana_tools.run_tool("listen", {"action": "start"}, FakeNative(), ctx={"listen": None})["ok"])

    def test_remind_at_arrival_add_list_cancel_and_fire(self):
        path = pathlib.Path(tempfile.mkdtemp(prefix="tako-arrive-")) / "arrivals.json"
        fired = []
        store = hana_arrivals.Arrivals(path, on_fire=lambda item, place: fired.append((item, place)))
        ctx = {"arrivals": store, "sessionPath": "/x/agents/hanako/sessions/a.jsonl"}
        res = hana_tools.run_tool("remind_at_arrival", {"chat": "张三", "text": "问他合同什么时候回"}, FakeNative(), ctx=ctx)
        self.assertTrue(res["ok"], res)
        self.assertIn("id=w1", res["text"])
        res = hana_tools.run_tool("remind_at_arrival", {"app": "Safari", "title": "Example", "text": "看那个报价"}, FakeNative(), ctx=ctx)
        self.assertTrue(res["ok"], res)
        listing = hana_tools.run_tool("remind_at_arrival", {"action": "list"}, FakeNative(), ctx=ctx)
        self.assertIn("张三", listing["text"])
        self.assertIn("Safari", listing["text"])
        got = store.fire_chat("张三", "微信")
        store.fire_all(got, {"key": "wechat:wx_z"})
        store.fire_all(store.fire_chat("李四", "微信"), {"key": "x"})
        self.assertEqual(len(fired), 1)
        self.assertIn("合同", fired[0][0]["text"])
        got = store.fire_window("Safari", "Example - 首页")
        store.fire_all(got, {"key": "w"})
        self.assertEqual(len(fired), 2)
        self.assertEqual(store.fire_window("Safari", "Example - 首页"), [])
        res = hana_tools.run_tool("remind_at_arrival", {"action": "cancel", "id": "nope"}, FakeNative(), ctx=ctx)
        self.assertFalse(res["ok"])
        res = hana_tools.run_tool("remind_at_arrival", {"text": "没有地点"}, FakeNative(), ctx=ctx)
        self.assertFalse(res["ok"])


class OperateWindowTest(unittest.TestCase):
    RESOLVE = {"ok": True, "id": 42, "app": "Safari", "bundle": "com.apple.Safari", "title": "Example"}

    def test_batch_runs_steps_then_looks(self):
        fake = FakeNative({
            "resolve": self.RESOLVE,
            "step": lambda cmd: {"ok": True, "did": "点了 发送" if cmd["step"].get("action") == "click" else "按了 tab"},
            "endSteps": {"ok": True},
            "look": {"ok": True, "title": "Example", "elements": "[0] Button \"发送\"", "image": "QUJD"},
        })
        steps = [{"action": "click", "ref": 0}, {"action": "key", "keys": "tab"}]
        res = hana_tools.run_tool("operate_window", {"steps": steps}, fake)
        self.assertTrue(res["ok"])
        self.assertIn("点了 发送", res["text"])
        self.assertIn("按了 tab", res["text"])
        self.assertIn("现在的窗口：Example", res["text"])
        self.assertIn("Button", res["text"])
        self.assertEqual(res["images"][0]["data"], "QUJD")
        self.assertEqual(fake.commands(), ["resolve", "step", "step", "endSteps", "look"])
        self.assertTrue(all(c["args"].get("window") == "42" for c in fake.calls if c["command"] == "step"))

    def test_a_failed_step_stops_the_batch(self):
        fake = FakeNative({
            "resolve": self.RESOLVE,
            "step": {"ok": False, "error": "窗口上没找到“发送”"},
            "endSteps": {"ok": True},
            "look": {"ok": True, "title": "Example", "elements": "", "image": ""},
        })
        res = hana_tools.run_tool("operate_window", {"steps": [{"action": "click", "text": "发送"}, {"action": "key", "keys": "tab"}]}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("窗口上没找到“发送”", res["text"])
        self.assertEqual(fake.commands().count("step"), 1)
        self.assertIn("endSteps", fake.commands())

    def test_no_steps_is_refused_before_any_native_call(self):
        fake = FakeNative()
        res = hana_tools.run_tool("operate_window", {"steps": []}, fake)
        self.assertFalse(res["ok"])
        self.assertEqual(fake.calls, [])

    def test_window_not_found(self):
        fake = FakeNative({"resolve": {"ok": False, "error": "没找到窗口“Nope”，它可能没打开"}})
        res = hana_tools.run_tool("operate_window", {"steps": [{"action": "click", "ref": 0}], "window": "Nope"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("没找到窗口", res["text"])
        self.assertEqual(fake.commands(), ["resolve"])

    def test_needs_returns_the_question_and_the_rest_of_the_steps(self):
        def step(cmd):
            if len(step.seen) == 0:
                step.seen.append(1)
                return {"ok": True, "did": "点了 第一下"}
            return {"needs": "在结算或支付页面上点击：这一步可能下单或付款"}
        step.seen = []

        fake = FakeNative({"resolve": self.RESOLVE, "step": step, "endSteps": {"ok": True}})
        steps = [{"action": "click", "ref": 0}, {"action": "click", "ref": 1}, {"action": "click", "ref": 2}]
        res = hana_tools.run_tool("operate_window", {"steps": steps}, fake)
        self.assertFalse(res["ok"])
        self.assertEqual(res["needs"], "在结算或支付页面上点击：这一步可能下单或付款")
        self.assertEqual(res["remaining"], steps[1:])
        self.assertEqual(res["done"], ["点了 第一下"])
        self.assertNotIn("look", fake.commands())

    def test_confirmed_is_passed_to_native_step(self):
        fake = FakeNative({"resolve": self.RESOLVE, "step": {"ok": True, "did": "点了"},
                           "endSteps": {"ok": True}, "look": {"ok": True, "title": "T"}})
        hana_tools.run_tool("operate_window", {"steps": [{"action": "click", "ref": 0}], "confirmed": True}, fake)
        self.assertEqual(fake.arg("step", "confirmed"), True)

    def test_borrows_the_app_the_owner_named_and_retries_the_step(self):
        calls = {"n": 0}

        def step(cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": False, "needsFront": True, "why": "not_front", "app": "Safari",
                        "bundle": "com.apple.Safari", "id": 42, "error": "这一步后台做不了：要真键鼠，Safari 不在前台"}
            return {"ok": True, "did": "点了 发送"}

        fake = FakeNative({"resolve": self.RESOLVE, "step": step, "borrowFront": {"ok": True},
                           "giveFrontBack": {"ok": True}, "endSteps": {"ok": True},
                           "look": {"ok": True, "title": "Example", "elements": "", "image": ""}})
        res = hana_tools.run_tool("operate_window", {"steps": [{"action": "click", "ref": 0}]}, fake,
                                  ctx={"ownerText": "在 Safari 里点一下发送"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(calls["n"], 2)
        self.assertIn("borrowFront", fake.commands())
        self.assertIn("giveFrontBack", fake.commands())
        self.assertEqual(fake.arg("borrowFront", "bundle"), "com.apple.Safari")

    def test_wechat_needing_the_front_says_what_to_do_and_never_borrows(self):
        fake = FakeNative({"resolve": {"ok": True, "id": 7, "app": "微信", "bundle": "com.tencent.xinWeChat", "title": "微信"},
                           "step": {"ok": False, "needsFront": True, "why": "not_front", "app": "微信",
                                    "bundle": "com.tencent.xinWeChat", "error": "这一步后台做不了：要真键鼠，微信 不在前台"},
                           "endSteps": {"ok": True}, "look": {"ok": True, "title": "微信"}})
        res = hana_tools.run_tool("operate_window", {"steps": [{"action": "click", "ref": 0}]}, fake,
                                  ctx={"ownerText": "在微信里点发现"})
        self.assertFalse(res["ok"])
        self.assertIn("最前面", res["text"])
        self.assertIn("fill_input", res["text"])
        self.assertNotIn("borrowFront", fake.commands())


class RunInAppTest(unittest.TestCase):
    def test_script_runs_in_the_named_application(self):
        fake = FakeNative({"resolve": {"ok": True, "id": 1, "app": "Safari", "bundle": "com.apple.Safari", "title": "T"},
                           "script": {"ok": True, "output": "https://example.com\n"}})
        res = hana_tools.run_tool("run_in_app", {"script": 'tell application "Safari" to get URL of current tab of front window'}, fake)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "https://example.com\n")
        self.assertEqual(fake.arg("script", "bundle"), "com.apple.Safari")

    def test_named_app_can_be_a_local_name(self):
        fake = FakeNative({"script": {"ok": True, "output": "x"}})
        hana_tools.run_tool("run_in_app", {"app": "访达", "script": 'tell application "Finder" to get name of home'}, fake)
        self.assertEqual(fake.arg("script", "bundle"), "com.apple.finder")

    def test_app_without_scripting_is_refused(self):
        fake = FakeNative()
        res = hana_tools.run_tool("run_in_app", {"app": "TextEdit", "script": 'tell application "TextEdit" to activate'}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("没有脚本接口", res["text"])
        self.assertEqual(fake.calls, [])

    def test_the_script_floor_still_holds(self):
        fake = FakeNative({"script": {"ok": True, "output": "should not run"}})
        res = hana_tools.run_tool("run_in_app", {"app": "Safari", "script": 'do shell script "rm -rf /"'}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("脚本不能使用", res["text"])
        self.assertEqual(fake.calls, [])

    def test_script_failure_and_timeout(self):
        fake = FakeNative({"script": {"ok": False, "error": "execution error: not allowed"}})
        res = hana_tools.run_tool("run_in_app", {"app": "Safari", "script": 'tell application "Safari" to get URL'}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("not allowed", res["text"])
        fake = FakeNative({"script": {"ok": False}})
        res = hana_tools.run_tool("run_in_app", {"app": "Safari", "script": 'tell application "Safari" to get URL'}, fake)
        self.assertIn("80 秒没有回应", res["text"])


class PointAtTest(unittest.TestCase):
    def test_marks_or_says_where_it_is(self):
        fake = FakeNative({"point": {"ok": True, "seen": True, "at": [1, 2, 3, 4]}})
        self.assertEqual(hana_tools.run_tool("point_at", {"text": "发送"}, fake)["text"], "标好了")
        self.assertEqual(fake.arg("point", "text"), "发送")
        fake = FakeNative({"point": {"ok": True, "seen": False, "at": [1, 2, 3, 4]}})
        res = hana_tools.run_tool("point_at", {"text": "发送"}, fake)
        self.assertTrue(res["ok"])
        self.assertIn("不在最前面", res["text"])

    def test_not_found_and_empty(self):
        fake = FakeNative({"point": {"ok": False, "error": "这段字不在这个窗口里，没有标"}})
        res = hana_tools.run_tool("point_at", {"text": "不存在"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("没有标", res["text"])
        fake = FakeNative()
        self.assertFalse(hana_tools.run_tool("point_at", {"text": " "}, fake)["ok"])
        self.assertEqual(fake.calls, [])


class LookAtFileTest(unittest.TestCase):
    def setUp(self):
        self.old = hana_files.page_pictures

    def tearDown(self):
        hana_files.page_pictures = self.old

    def test_pages_come_back_as_pictures_with_a_note(self):
        seen = {}

        def pages(path, first=1):
            seen["path"] = path
            seen["first"] = first
            return ["AAAA", "BBBB"]
        hana_files.page_pictures = pages
        res = hana_tools.run_tool("look_at_file", {"path": "/tmp/季度汇报.pptx", "first": 3}, FakeNative())
        self.assertTrue(res["ok"])
        self.assertEqual(seen, {"path": "/tmp/季度汇报.pptx", "first": 3})
        self.assertIn("季度汇报.pptx：从第 3 页起的 2 页", res["text"])
        self.assertEqual(res["images"], [{"mimeType": "image/jpeg", "data": "AAAA"}, {"mimeType": "image/jpeg", "data": "BBBB"}])

    def test_missing_file_and_no_more_pages(self):
        res = hana_tools.run_tool("look_at_file", {"path": "/tmp/没有这个文件-zzz.pdf"}, FakeNative())
        self.assertFalse(res["ok"])
        self.assertIn("不存在", res["text"])
        hana_files.page_pictures = lambda path, first=1: []
        res = hana_tools.run_tool("look_at_file", {"path": "/tmp/empty.pdf"}, FakeNative())
        self.assertFalse(res["ok"])
        self.assertIn("没有更多页", res["text"])
        self.assertFalse(hana_tools.run_tool("look_at_file", {}, FakeNative())["ok"])

    def test_conversion_trouble_is_a_line_not_a_crash(self):
        def boom(path, first=1):
            raise RuntimeError("boom")
        hana_files.page_pictures = boom
        res = hana_tools.run_tool("look_at_file", {"path": "/tmp/a.docx"}, FakeNative())
        self.assertFalse(res["ok"])
        self.assertIn("转不成图片（RuntimeError）", res["text"])


class DispatchTest(unittest.TestCase):
    def test_unknown_tool_and_unexpected_trouble(self):
        self.assertFalse(hana_tools.run_tool("nope", {}, FakeNative())["ok"])

        def boom(*a, **k):
            raise RuntimeError("boom")
        res = hana_tools.run_tool("list_windows", {}, boom)
        self.assertFalse(res["ok"])
        self.assertIn("出错了（RuntimeError）", res["text"])
        self.assertEqual(hana_tools.TOOL_NAMES, ("list_windows", "look_at_window", "fill_input", "operate_window",
                                                 "run_in_app", "point_at", "look_at_file", "read_wechat", "chat_messages",
                                                 "open_chat", "listen", "remind_at_arrival"))


if __name__ == "__main__":
    unittest.main()
