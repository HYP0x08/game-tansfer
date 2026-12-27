"""Every text that people read has a Chinese translation."""
import ast
import errno
import os
import re
import time
import unittest
from pathlib import Path
from unittest import mock

from gametransfer import language, preflight, report as reports

PACKAGE = Path(language.__file__).parent
# texts for developers and logs: calls to these, or arguments with these names, aren't shown in the app
SILENT_CALLS = {"log", "_log", "add_argument", "ArgumentParser", "error", "compile", "search", "match", "sub", "findall",
                "split", "startswith", "endswith", "ValueError", "KeyError", "PEError", "fullmatch", "join_script"}
SENTENCE = re.compile(r"[A-Z(“{][^\n]*[ ][^\n]*")


def template(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def texts(path):
    """(line, text) of the string literals in a module that look like something for people."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip, titles, names = set(), set(), set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and template(body[0].value):
            skip.add(body[0].value)  # a docstring
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in SILENT_CALLS:
                skip.update(ast.walk(node))
                skip.discard(node)
            if name == "Need":  # the second argument is the title of the entry, often a single word
                titles.update(node.args[1:2])
    for node in ast.walk(tree):  # what is said in a log is for people when it gets translated
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "translate":
            skip.difference_update(ast.walk(node))
    inside = {part for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) in (2, 3) and all(map(template, node.elts)):
            names.update(node.elts[-1:])  # (key, pattern, "what it proves") and (pattern, "what went wrong"), boot.py
        for target in getattr(node, "targets", None) or [getattr(node, "target", None), getattr(node, "func", None)]:
            if "evidence" in (getattr(node, "arg", ""), getattr(target, "id", ""),  # a list of what a game was
                              getattr(getattr(target, "value", None), "attr", "")):  # recognised by, or more for it
                names.update(ast.walk(node))
    for node in ast.walk(tree):
        text = None if node in skip or node in inside else template(node)
        if text and "\n" not in text and (node in names and " " in text or SENTENCE.fullmatch(text.strip())
                                          or node in titles):
            yield node.lineno, text.strip()


def missing(path, chosen="zh-Hans"):
    not_shown = set((language.FOLDER / "not-shown.txt").read_text(encoding="utf-8").splitlines())
    for line, text in texts(path):
        if text in not_shown:
            continue
        example = text.replace("{}", "§")
        if language.translate(example, chosen) == example:
            yield f"{path.relative_to(PACKAGE)}:{line}: {text}"


class LanguageTests(unittest.TestCase):
    def test_every_text_is_translated(self):
        found = [entry for path in sorted(PACKAGE.rglob("*.py")) for entry in missing(path)]
        self.assertEqual(found, [], f"\n{len(found)} texts without a translation in languages/zh-Hans.json (or, when "
                                    "people never see them, a line in languages/not-shown.txt):\n" + "\n".join(found))

    def test_placeholders(self):
        plain = {"The game started": "游戏已启动", "It can't be used: {}": "不能使用：{}", "{} of {}": "{2} 中的 {1}",
                 "One. Two.": "一。二。", "Three {}.": "三 {}。"}
        entries = {k: v for k, v in plain.items() if "{}" not in k}, \
            [(language._pattern(k), language._pattern(k, loose=True), len(k), v) for k, v in plain.items() if "{}" in k]
        with mock.patch("gametransfer.language._entries", lambda chosen: entries):
            def zh(text):
                return language.translate(text, "zh-Hans")
            self.assertEqual(zh("The game started"), "游戏已启动")
            self.assertEqual(zh("It can't be used: The game started"), "不能使用：游戏已启动")
            self.assertEqual(zh("1 of 2"), "2 中的 1")
            self.assertEqual(zh("One. Two. Three 3. Unknown."), "一。二。三 3。Unknown.")
            self.assertEqual(zh("Three The game started, It can't be used."), "三 The game started, It can't be used。")
            self.assertEqual(zh("It can't be used: The game started, The game started"), "不能使用：游戏已启动、游戏已启动")
            self.assertEqual(zh("Nothing known here."), "Nothing known here.")
            self.assertEqual(zh("Nothing is known. It is 1 of 2"), "Nothing is known. 2 中的 It is 1")
            self.assertEqual(language.translate("The game started", "en"), "The game started")

    def test_what_was_filled_in(self):
        def zh(text):
            return language.translate(text, "zh-Hans")
        self.assertEqual(zh("Next was built as a Mac app, not tested yet."), "《Next》已经做成 Mac App，还没有试运行过。")
        self.assertNotEqual(zh("Next"), "Next")  # as a heading
        # about what didn't work, not about the address that can't be reached
        self.assertRegex(zh("Turning it off didn't work: https://x.y/z can't be reached: timed out"),
                         r"^Turning it off失败了：无法访问 https://x\.y/z")

    def test_downloads_that_didnt_work(self):
        """Every "Downloading X" is also the beginning of the message that says why it didn't work."""
        found = {text.replace("{}", "Engine 4.2") for path in PACKAGE.rglob("*.py") for _line, text in texts(path)
                 if text.startswith("Downloading ") and "work" not in text}
        self.assertGreater(len(found), 3)
        for text in found:
            now = language.translate(text, "zh-Hans")
            self.assertRegex(now, "^正在下载", text)
            self.assertEqual(language.translate(f"{text} (1,030 MB)", "zh-Hans"), now + "（1,030 MB）")
            for why, chinese in (
                    ("x.y can't be found. Is this Mac connected to the internet?", "找不到 x.y。这台 Mac 连上网络了吗？"),
                    ("x.y can't be reached: Connection refused", "无法访问 x.y：对方拒绝连接"),
                    ("No space left on device", "磁盘空间不足")):
                self.assertIn(language.translate(f"{text} didn't work: {why}", "zh-Hans"),
                              [f"{now[2:]}{space}没有成功：{chinese}" for space in ("", " ")])

    def test_errors_of_macos(self):
        """The ones that a user can meet, alone and inside of a message."""
        for number in (errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.EEXIST, errno.ENOSPC,
                       errno.EROFS, errno.EIO, errno.ENAMETOOLONG, errno.ENXIO, errno.ENOTSUP, errno.EBUSY,
                       errno.ETIMEDOUT, errno.ECONNREFUSED, errno.ECONNRESET):
            for text in ("{}", "/x/A Game can't be used: {}.", "The saves couldn't be copied: {} (/x/A Game).",
                         "The save folder couldn't be set up: {}"):
                self.assertNotIn(os.strerror(number), language.translate(text.format(os.strerror(number)), "zh-Hans"))

    def test_engines(self):
        for name in ("an unknown engine", "an installer (Inno Setup)", "a packed program (Enigma Virtual Box)"):
            self.assertNotRegex(language.translate(name, "zh-Hans"), "^an? ")
        report = {"summary": {"headline": "Conversion failed.", "what_we_did": [], "whats_missing": [], "next_steps": []},
                  "profile": {"engine_name": "an unknown engine", "evidence": ["it has a.dll", "x.exe is made with Godot"],
                              "input": "/The game started"}}
        with mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": "zh-Hans"}):
            self.assertRegex(reports.text(report), "引擎: 未知引擎\n.*里面有 a.dll；x.exe 是用 Godot 做的\n"
                                                   ".*: /The game started\n")
            game = {"product": "X", "engine_name": "an unknown engine", "engine_version": None, "saves": None}
            self.assertEqual(preflight.readable({"game": game, "requirements": [], "ok": False, "can_override": False}),
                             "X: 未知引擎\n不能转换。")

    def test_names_with_the_end_of_a_sentence_in_them(self):
        def zh(text):
            return language.translate(text, "zh-Hans")
        text = "The game now keeps its saves in {}. 2 save files moved there; the old copy is still in {}."
        names = "/3. Saves/Dr. X", "/Help! The game started/x"
        whole = "游戏以后把存档放在 {}。已移过去 2 个存档文件；原来的副本还在 {}。"
        with mock.patch.object(language, "_names", set()):
            self.assertNotEqual(zh(text.format(*names)), whole.format(*names))
            language.remember(*names)
            self.assertEqual(zh(text.format(*names)), whole.format(*names))
            language.remember("X. Y", "X. Y. Z")
            self.assertEqual(zh(text.format("/X. Y. Z", "/X. Y")), whole.format("/X. Y. Z", "/X. Y"))
            language.remember(".", "../x", "a/./b", None, "?")  # these are no names: every text has them
            self.assertEqual(zh(text.format("/a", "/b")), whole.format("/a", "/b"))

    def test_names_with_parentheses(self):
        """As every kept copy of saves has them. The sentence around the name has some, too."""
        for text, whole in (("The game's save folder is {} (1 save file, last saved 2026-01-02 03:04).",
                             "游戏的存档文件夹是 {}（1 个存档文件，最后一次存档是 2026-01-02 03:04）。"),
                            ("Kept: {} (2 save files, last saved -).", "保留的副本：{}（2 个存档文件，最后一次存档是 -）。")):
            for name in ("/x/Quest (Demo)", "/x/Quest (Demo) (kept 2026-01-02 03.04.05)", "/x (1)/星空（体验版） (2)/y"):
                with mock.patch.object(language, "_names", set()):
                    language.remember(name)
                    self.assertEqual(language.translate(text.format(name), "zh-Hans"), whole.format(name))

    def test_what_a_game_wrote_is_no_message(self):
        """Many lines take long to compare with every text."""
        started = time.monotonic()
        lines = "Error: can't be reached: x. " * 2000
        self.assertEqual(language.translate(lines, "zh-Hans"), lines)
        self.assertLess(time.monotonic() - started, 1)

    def test_which_language(self):
        for env, chosen in (({"GAMETRANSFER_LANG": "zh-Hans"}, "zh-Hans"), ({"LANG": "zh_CN.UTF-8"}, "zh-Hans"),
                            ({"LANG": "de_DE.UTF-8"}, "en"), ({}, "en"),
                            ({"GAMETRANSFER_LANG": "en", "LANG": "zh_CN.UTF-8"}, "en")):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(language.current(), chosen, env)

    def test_only_texts_for_people_are_touched(self):
        event = {"event": "done", "message": "Conversion cancelled.", "app": "Conversion cancelled.", "n": 1,
                 "warnings": ["Conversion cancelled."],
                 "game": {"product": "Conversion cancelled.", "engine_name": "an unknown engine"},
                 "requirements": [{"name": "Conversion cancelled.", "kind": "plugin"}],
                 "summary": {"next_steps": ["Conversion cancelled."]},
                 "check": {"name": "Conversion cancelled.", "state": "passed"}}
        with mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": "zh-Hans"}):
            out = language.localized(event)
        self.assertNotEqual(out["message"], event["message"])
        self.assertEqual(out["warnings"], [out["message"]])
        self.assertEqual((out["requirements"][0]["name"], out["summary"]["next_steps"]), (out["message"], out["warnings"]))
        self.assertEqual([out[k] for k in ("app", "n", "check")], [event[k] for k in ("app", "n", "check")])
        self.assertEqual(out["game"], {"product": "Conversion cancelled.", "engine_name": "未知引擎"})


if __name__ == "__main__":
    unittest.main()
