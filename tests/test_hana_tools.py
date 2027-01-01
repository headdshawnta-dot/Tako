"""hana_tools against a fake native side. Run: python3 tests/test_hana_tools.py.

No real Tako, no real window: the native commands are Python callables that
answer the way Sources/native/Hands.swift and Operate.swift do.
"""
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Sources/brain"))
os.environ.setdefault("TAKO_HOME", tempfile.mkdtemp(prefix="tako-tools-home-"))

import hana_files  # noqa: E402
import hana_tools  # noqa: E402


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

    def test_needs_front_is_not_done_and_does_not_retry(self):
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "needsFront": True, "error": "这一步后台做不了：要真键鼠，Safari 不在前台"}})
        res = hana_tools.run_tool("fill_input", {"text": "x"}, fake)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("needsFront"))
        self.assertTrue(res["text"].startswith("还没做："))
        self.assertEqual(fake.commands(), ["resolve", "fill"])

    def test_wechat_is_refused_with_reason(self):
        fake = FakeNative({"resolve": {"ok": True, "id": 7, "app": "微信", "bundle": "com.tencent.xinWeChat", "title": "微信"}})
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "window": "微信"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("微信", res["text"])
        self.assertEqual(fake.commands(), ["resolve"])

    def test_chat_parameter_is_refused_with_reason(self):
        fake = FakeNative()
        res = hana_tools.run_tool("fill_input", {"text": "在吗", "chat": "张三"}, fake)
        self.assertFalse(res["ok"])
        self.assertIn("还没接上", res["text"])
        self.assertEqual(fake.calls, [])

    def test_refused_floor_and_unverified_receipts_are_kept(self):
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "refused": True, "error": "这是密码框，密码由用户自己输入"}})
        res = hana_tools.run_tool("fill_input", {"text": "x"}, fake)
        self.assertIn("底线", res["text"])
        fake = FakeNative({"resolve": self.resolve,
                           "fill": {"ok": False, "attempted": True, "unverified": True, "error": "粘贴了一次，但读回没看到这段话"}})
        res = hana_tools.run_tool("fill_input", {"text": "x"}, fake)
        self.assertIn("不要重复粘贴", res["text"])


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
                                                 "run_in_app", "point_at", "look_at_file"))


if __name__ == "__main__":
    unittest.main()
