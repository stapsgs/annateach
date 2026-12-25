"""The desktop app without a window, network or real token."""
import io, json, stat, sys, tempfile, time, unittest, urllib.error
from pathlib import Path
import openpyxl
from unittest.mock import Mock, patch
import engine, models
from engine import norm, problem_with
from app import Api, only_one, percent, report_html
from bot import ApiError


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sent, self.broken, self.members, self.calls, self.admin = [], set(), {}, [], True

        def connect(token):
            def call(method, **p):
                if token == "bad":
                    raise ApiError("Unauthorized")
                if method == "getMe":
                    return {"username": "testbot", "id": 99}
                if method == "sendMessage":
                    if p["chat_id"] in self.broken:
                        raise ApiError("Forbidden: bot was kicked from the group chat")
                    self.sent.append((p["chat_id"], p["text"]))
                if method == "getChatMemberCount":
                    return self.members.get(p["chat_id"], 3)
                self.calls.append((method, p))
                if method == "getChatAdministrators":
                    return [{"user": {"id": 1, "first_name": "Anna"}, "status": "creator"},
                            {"user": {"id": 99, "first_name": "Bot", "is_bot": True}, "status": "administrator", "can_restrict_members": self.admin}]
                if method in ("banChatMember", "leaveChat") and not self.admin:
                    raise ApiError("not enough rights")
                return []
            return call
        with patch("app.Bot.run", lambda self: None):
            self.api = Api(self.tmp.name, connect)
            self.api.save_settings("good", "1", "English")
        self.engine = self.api._engine
        self.addCleanup(self.engine.db.close)
        for c, t in ((-1, "7A"), (-2, "7B"), (-3, "7C")):
            self.engine.save_group(c, t)
        self.q = [{"question": f"Q{i}?", "correct": ["yes"], "wrong": ["no", "maybe"], "explanation": "e"} for i in range(6)]

    def test_send_to_many_groups_and_report(self):
        qid = self.api.save_quiz(None, "Verbs", 2, self.q)
        self.broken = {-2}
        res = self.api.publish(qid, ["-1", "-2", "-3", "-1"])
        self.assertEqual([(r["group"], bool(r["error"])) for r in res], [("7A", False), ("7B", True), ("7C", False)])
        self.assertTrue(self.api.publish(qid, ["-1"])[0]["error"])            # already open
        self.assertEqual([c for c, _ in self.sent], [-1, -3])
        for uid, chat, name in ((10, -1, "<b>Ann</b>"), (11, -3, "=cmd()")):
            a = self.engine.start(qid, uid, name, chat)
            for i, it in enumerate(a["items"]):
                right = it["correct"][0]
                self.engine.act(qid, uid, "pick", i, right if uid == 10 else (right + 1) % 3)
            self.engine.act(qid, uid, "submit")
        blocks = [b for b in self.api.results(qid) if b["students"]]
        self.assertEqual([(b["group"], b["average"]) for b in blocks], [("7A", 1), ("7C", 0)])
        self.assertEqual(len(self.api.results(qid, "-3")), 1)
        page = report_html(blocks)
        self.assertIn("&lt;b&gt;Ann", page)
        self.assertNotIn("<b>Ann", page)
        with patch("app.webbrowser.open"):
            self.assertTrue(Path(self.api.report()).exists())
            t = self.api.table(qid)
            self.assertEqual(t["columns"][3:8], ["Балл", "Из", "%", "В1", "В2"])
            self.assertEqual([r[3:8] for r in t["rows"]], [[2, 2, 1, 1, 1], [0, 2, 0, 0, 0]])
            printed = Path(self.api.export("print", t["columns"], t["rows"])).read_text("utf-8")
            self.assertIn("&lt;b&gt;Ann", printed)
            text = Path(self.api.export("txt", t["columns"], t["rows"])).read_text("utf-8-sig")
            self.assertIn("100%", text.splitlines()[2])
            sheet = openpyxl.load_workbook(self.api.export("xlsx", t["columns"], t["rows"])).active
        self.assertEqual((sheet["A3"].value, sheet["A3"].data_type), ("=cmd()", "s"))
        self.assertEqual((sheet["F2"].value, sheet["F2"].number_format), (1, "0%"))
        self.assertEqual(len(self.api.table(qid, None, True)["rows"]), 4)
        self.assertEqual(self.api.table(qid, "-1", True)["rows"][0][4:], ["yes", "yes", 1])
        self.assertRaises(ValueError, self.api.export, "txt", t["columns"], [])

    def test_teacher_is_found_only_by_the_code(self):
        def message(uid, text):
            return {"message": {"chat": {"type": "private"}, "from": {"id": uid, "first_name": "Same Name"}, "text": text}}
        code = self.api.state()["code"]
        updates = [message(5, code), message(6, "/start"), message(6, "000")]
        self.api._connect = lambda token: lambda method, **p: updates
        self.assertEqual(self.api.find_teacher("t")["id"], 5)
        updates.pop(0)
        self.assertRaises(ValueError, self.api.find_teacher, "t")

    def test_damaged_settings_do_not_stop_the_app(self):
        path = Path(self.tmp.name) / "settings.json"
        path.write_text('{"token": "ab')
        again = Api(self.tmp.name)
        self.addCleanup(again._engine.db.close)
        self.assertEqual(again.state()["status"], "not set")
        self.assertTrue(path.with_name("settings.damaged.json").exists())

    def test_second_copy_of_the_app_is_noticed(self):
        first = only_one(Path(self.tmp.name))
        self.assertIsNone(only_one(Path(self.tmp.name)))
        first.close()
        third = only_one(Path(self.tmp.name))
        self.assertTrue(third)
        third.close()

    def test_corrected_answer_reaches_the_library(self):
        qid = self.api.save_quiz(None, "Verbs", 1, self.q)
        fixed = [{**self.q[0], "correct": ["no"], "wrong": ["yes", "maybe"]}, *self.q[1:]]
        self.api.save_quiz(qid, "Verbs", 1, fixed)
        self.assertEqual(self.api.questions()[0]["correct"], ["no"])
        newer = {**fixed[0], "correct": ["maybe"], "wrong": ["yes", "no"]}          # then corrected in the library itself
        self.api.save_questions(self.api.questions()[0]["id"], "Verbs", [newer])
        self.api.save_quiz(qid, "Verbs", 1, [{**fixed[0], "explanation": "changed"}, *self.q[1:]])
        self.assertEqual(self.api.questions()[0]["correct"], ["maybe"])

    def test_refused_send_leaves_an_editable_draft(self):
        qid = self.api.save_quiz(None, "Verbs", 1, self.q)
        self.broken = {-1}
        self.assertTrue(self.api.publish(qid, ["-1"])[0]["error"])
        self.api.delete_quiz(qid)

    def test_standard_library_is_complete_and_can_be_sent_by_kind(self):
        tasks = self.api.standard()
        count = {}
        for x in tasks:
            self.assertIsNone(problem_with(x))
            count[x["topic"], x["kind"]] = count.get((x["topic"], x["kind"]), 0) + 1
        self.assertEqual((len(tasks), len({norm(x["question"]) for x in tasks}), len(count), set(count.values())), (11600, 11600, 154, {50, 80, 100}))
        topic, own = tasks[0]["topic"], len(self.api.questions())
        for kind, kinds in (("single", {"single"}), ("multi", {"multi"}), ("", {"single", "multi"})):
            self.assertIsNone(self.api.send_unique(topic, 4, ["-1"], True, kind)[0]["error"])
            pool = self.api.library()[0]["pool"]
            self.assertEqual({x["kind"] for x in pool}, kinds)
        self.assertEqual(len(self.api.questions()), own)                    # not copied to the teacher's own library
        self.assertRaises(ValueError, self.api.send_unique, topic, 4, ["-1"])       # the own library has no such topic
        self.api.save_quiz(None, topic, 2, tasks[:4])
        self.assertEqual(len(self.api.questions()), own)

    def test_harder_questions_are_sent_only_when_the_teacher_asks(self):
        size = lambda level: self.api.find_topics("present perfect", 5, "", level)["hits"][0]
        self.assertEqual([size(x)["size"] for x in ("", "B2", "C1", "C2", "all")], [100, 20, 20, 20, 160])
        self.assertEqual((size("")["level"], size("")["harder"]), ("B1", ["B2", "C1", "C2"]))
        hard = {q["question"] for q in self.api.standard() if q["topic"] == "Present Perfect" and q["level"] != "B1"}
        for level, some, every in (("", False, False), ("C1", True, True), ("all", True, False)):
            self.assertIsNone(self.api.send_unique("Present Perfect", 10, ["-1"], True, "", level)[0]["error"])
            got = [x["question"] in hard for x in self.api.library()[0]["pool"]]
            self.assertEqual((any(got), all(got)), (some, every), level)
        self.assertEqual(self.api.state()["send"]["level"], "all")
        self.assertRaises(ValueError, self.api.send_unique, "Present Simple", 1, ["-1"], True, "", "C2")      # this topic has no harder questions
        hits = self.api.find_topics("present", 5, "", "C2")["hits"]                  # a chosen level hides the topics without such questions
        self.assertTrue(hits and all(h["size"] and h["level"] == "C2" and not h["harder"] for h in hits if h["standard"]))
        self.assertEqual(len(self.api.find_topics("", 5, "", "C2")["hits"]), 20)      # nothing typed: all twenty topics with C2 questions

    def test_groups_page_lists_people_removes_a_student_and_disconnects_a_group(self):
        bot, chat = self.api._bot, {"id": -1, "type": "supergroup", "title": "7A"}
        qid = self.api.save_quiz(None, "Verbs", 2, self.q)
        self.api.publish(qid, ["-1"])
        self.engine.start(qid, 10, "Ann", -1)                                                   # known from a test only
        bot.handle({"chat_member": {"chat": chat, "new_chat_member": {"status": "member", "user": {"id": 11, "first_name": "Bo", "username": "bo"}}}})
        bot.handle({"message": {"chat": chat, "from": {"id": 12, "first_name": "Cy"}, "text": "hi"}})
        bot.handle({"message": {"chat": chat, "from": {"id": 12, "first_name": "Cy"}, "left_chat_member": {"id": 12, "first_name": "Cy"}}})
        bot.handle({"message": {"chat": {"id": -9, "type": "group", "title": "other"}, "from": {"id": 13, "first_name": "Di"}, "text": "x"}})   # not our group
        g = self.api.group("-1")
        self.assertEqual((g["count"], g["can_remove"], g["error"]), (3, True, None))
        self.assertEqual([(m["name"], m["status"], m["teacher"], m["started"]) for m in g["members"]],
                         [("Ann", "test", False, 1), ("Anna", "admin", True, 0), ("Bo", "member", False, 0), ("Cy", "left", False, 0)])
        bot.handle({"message": {"chat": chat, "from": {"id": 1, "first_name": "Anna"}, "text": "hello"}})
        self.assertEqual(self.engine.members(-1)[1]["status"], "admin")                         # speaking does not make an admin a member
        self.assertRaises(ValueError, self.api.remove_student, "-1", "1")                       # never the teacher or an admin
        self.assertRaises(ValueError, self.api.remove_student, "-1", "777")
        self.api.remove_student("-1", "11")
        self.assertEqual([c[0] for c in self.calls[-2:]], ["banChatMember", "unbanChatMember"])
        self.assertEqual(self.calls[-1][1], {"chat_id": -1, "user_id": 11, "only_if_banned": True})
        self.assertEqual([(m["name"], m["status"]) for m in self.engine.members(-1)][-2:], [("Bo", "left"), ("Cy", "left")])
        self.admin = False
        self.assertRaises(ValueError, self.api.remove_student, "-1", "10")
        self.assertFalse(self.api.group("-1")["can_remove"])
        self.assertEqual(self.api.drop_group("-1")["left"], False)                              # disconnected even if the bot could not leave
        self.assertEqual(([t for _, t in self.engine.groups()], self.engine.is_open(qid, -1)), (["7B", "7C"], False))
        self.assertEqual(len(self.api.results(None, None)[0]["students"]), 1)                   # results stay
        self.assertRaises(ValueError, self.api.group, "-1")
        self.assertRaises(ValueError, self.api.drop_group, "-1")
        self.engine.move_group(-2, -20)
        self.engine.note_member(-20, 5, "Ed")
        self.assertEqual([m["name"] for m in self.engine.members(-20)], ["Ed"])

    def test_topic_search(self):
        def first(text):
            return next((h["topic"] for h in self.api.find_topics(text)["hits"]), None)
        for text, topic in (("present perfect", "Present Perfect"), ("prezent perfct", "Present Perfect"), ("зкуыуте зукаусе", "Present Perfect"),
                            ("артиклям", "Articles: a, an, the"), ("пассив", "Passive voice: present and past"), ("gfccbd", "Passive voice: present and past"),
                            ("past simple", "Past Simple"), ("despite", "Linking words"), ("b1 passive", "Passive voice: present and past"), ("qqqq", None)):
            self.assertEqual(first(text), topic, text)
        self.assertEqual(self.api.find_topics("Present Perfect 7")["count"], 7)
        self.assertEqual(self.api.find_topics("present perfect", 5, "multi")["hits"][0]["size"], 50)
        for topic in {q["topic"] for q in self.api.standard()}:
            self.assertEqual(first(topic), topic)
        self.api.save_questions(None, "Мои глаголы", self.q)
        self.assertEqual([(h["topic"], h["standard"]) for h in self.api.find_topics("мои глаголы")["hits"]], [("Мои глаголы", False)])

    def test_send_is_remembered_and_can_be_undone(self):
        call, deleted = self.api._bot.api, []

        def api(method, **p):
            if method == "deleteMessage":
                deleted.append((p["chat_id"], p["message_id"]))
            return {"message_id": 77} if call(method, **p) == [] and method == "sendMessage" else call(method, **p) if method != "sendMessage" else {}
        self.api._bot.api = api
        send = lambda: self.api.send_unique("Present Perfect", 5, ["-1"], True)[0]["undo"]
        undo = send()
        self.api.undo_send(*undo)
        self.assertEqual((deleted, self.api.library()), ([(-1, 77)], []))
        self.assertRaises(ValueError, self.api.undo_send, *undo)                    # only once
        undo = send()
        self.assertGreater(undo[0], 1)
        self.engine.start(undo[0], 10, "Ann", -1)
        self.assertRaises(ValueError, self.api.undo_send, *undo)                    # a student has started
        self.assertTrue(self.engine.is_open(undo[0], -1))
        self.assertEqual(self.api.state()["send"], {"count": 5, "kind": "", "level": "", "chat": "-1", "recent": [{"topic": "Present Perfect", "standard": True}]})
        self.assertEqual([h["topic"] for h in self.api.find_topics("")["hits"]], ["Present Perfect"])

    def test_no_question_repeats_while_the_pool_lasts(self):
        seen = {uid: [] for uid in range(20)}
        for _ in range(2):                  # two tests on the same topic
            self.members = {-1: 21}
            self.api.send_unique("Present Perfect", 5, ["-1"], True, "")
            qid = self.api.library()[0]["id"]
            free = self.api.find_topics("Present Perfect", 5)["hits"][0]["free"]
            sets = [[i["question"] for i in self.engine.start(qid, uid, "x", -1)["items"]] for uid in seen]
            self.assertEqual(len({q for s in sets[:free] for q in s}), 5 * free)
            self.assertEqual(len({frozenset(s) for s in sets}), 20)
            for uid, s in enumerate(sets):
                seen[uid] += s
        self.assertGreaterEqual(sum(len(set(s)) == 10 for s in seen.values()), 18)

    def test_copy_of_a_standard_task(self):
        task = self.api.standard()[0]
        changed = {**task, "explanation": "mine"}
        self.assertEqual(self.api.save_questions(None, "T", [task]), 1)
        self.assertRaises(ValueError, self.api.save_questions, None, "T", [changed])        # not dropped silently
        self.assertEqual(self.api.save_questions(None, "T", [task]), 0)

    def test_own_library_filters_by_kind(self):
        both = {"question": "Which?", "correct": ["a", "b"], "wrong": ["c", "d"], "explanation": "e"}
        self.api.save_questions(None, "Mixed", [*self.q, both, {**both, "question": "And which?"}])
        for kind, size in (("single", 6), ("multi", 2), ("", 8)):
            self.members = {-1: 2}
            self.assertIsNone(self.api.send_unique("Mixed", 1, ["-1"], False, kind)[0]["error"])
            self.assertEqual(len(self.api.library()[0]["pool"]), size)

    def test_quiz_numbers_are_never_reused_and_failed_save_changes_nothing(self):
        qid = self.api.save_quiz(None, "Verbs", 1, self.q[:2])
        self.api.delete_quiz(qid)
        new = self.api.save_quiz(None, "Verbs", 1, self.q[:2])
        self.assertGreater(new, qid)
        self.api.publish(new, ["-1"])
        self.assertRaises(ValueError, self.api.save_quiz, new, "Verbs", 1, self.q)
        self.assertEqual(len(self.api.questions()), 2)

    def test_percent_and_key_in_errors(self):
        self.assertEqual((percent(.125), percent(2 / 3), percent(1)), ("13%", "67%", "100%"))
        error = urllib.error.HTTPError("u", 401, "", {}, io.BytesIO(b'{"error": {"message": "bad key secret-key-12345"}}'))
        with patch("models.urllib.request.urlopen", side_effect=error), self.assertRaises(models.AIError) as c:
            models.check_key("openai", "secret-key-12345")
        self.assertNotIn("secret-key", str(c.exception))

    def test_save_dialog_can_be_cancelled(self):
        self.api._window = Mock(create_file_dialog=lambda *a, **k: None)
        with patch.dict(sys.modules, webview=Mock()):
            self.assertEqual(self.api.export("txt", ["A"], [["x"]]), "")
            self.api._window = Mock(create_file_dialog=lambda *a, **k: (self.tmp.name + "/mine",))
            self.assertEqual(Path(self.api.export("txt", ["A"], [["x"]])), Path(self.tmp.name) / "mine.txt")

    def test_message_is_logged_only_where_it_was_delivered(self):
        self.broken = {-2}
        self.api.send_message("Hello", ["-1", "-2", "-99"])
        self.assertEqual([m["group"] for m in self.api.messages()], ["7A"])

    def test_one_action_gives_every_student_a_different_set(self):
        self.api.save_questions(None, "Verbs", self.api.parse("\n\n".join(f"Q{i}?\n+ a\n- b\n- c" for i in range(6))))
        self.assertEqual(self.api.save_questions(None, "Verbs", self.api.parse("Q1?\n+ a\n- b\n- c")), 0)     # no duplicates
        self.members = {-1: 11, -2: 11}                                     # 10 people each; C(6,3) = 20 sets
        self.assertEqual([r["error"] for r in self.api.send_unique("Verbs", 3, ["-1", "-2"])], [None, None])
        qid = self.engine.library()[0]["id"]
        sets = [frozenset(i["question"] for i in self.engine.start(qid, u, f"S{u}", -1 if u < 10 else -2)["items"]) for u in range(20)]
        self.assertEqual(len(set(sets)), 20)

    def test_refuses_when_sets_cannot_be_unique(self):
        self.api.save_questions(None, "Verbs", self.api.parse("\n\n".join(f"Q{i}?\n+ a\n- b\n- c" for i in range(4))))
        self.members = {-1: 11}
        self.assertIn("Разных наборов: 4", self.api.send_unique("Verbs", 3, ["-1"])[0]["error"])
        self.assertEqual((self.sent, self.engine.library()), ([], []))

    def test_ai_draft_is_reviewed_before_it_is_saved(self):
        def ask(prompt, schema, *a):
            if "true_letters" in str(schema):
                return {"true_letters": []}
            self.n += 1
            return {"questions": [self.q[0], {**self.q[0], "question": f"New {self.n}?"}]}      # Q0 is already in the library
        self.n = 0
        self.api.save_questions(None, "Old", self.q[:1])
        with patch("app.models.make_ask", lambda **cfg: ask):
            pool = self.api.generate("Verbs, B1", 3, False)["pool"]
        self.assertEqual([q["question"] for q in pool], ["New 1?", "New 2?", "New 3?"])
        self.assertTrue(pool[0]["flag"])
        self.assertEqual(len(self.api.questions()), 1)
        self.assertEqual(self.api.save_questions(None, "Verbs", pool[1:]), 2)                   # one dropped
        saved = self.api.questions()[-1]
        self.api.save_questions(saved["id"], "Tenses", [{**saved, "correct": ["edited"]}])
        self.assertIn(("Tenses", ["edited"]), [(q["topic"], q["correct"]) for q in self.api.questions()])

    def test_model_comes_from_the_config_file(self):
        path = Path(self.tmp.name) / "config.json"
        path.write_text('{"model": "other:1b", "ollama_url": "http://127.0.0.1:9"}')
        state = self.api.ai()
        self.assertEqual((state["provider"], state["model"], engine.CURRENT["model"]), ("ollama", "other:1b", "other:1b"))
        self.assertIn("Ollama", state["error"])
        path.write_text("{broken")
        self.assertIn("config.json", self.api.ai()["error"])
        self.api.choose_model("anthropic", "claude-sonnet-5-6")
        self.assertIn("ключ", self.api.ai()["error"])
        self.assertRaisesRegex(ValueError, "ключ", self.api.generate, "Verbs", 1, False)

    def test_key_survives_other_settings_and_never_reaches_the_page(self):
        with patch("app.models.check_key"):
            self.api.save_key("anthropic", "secret-key")
        with patch("app.Bot.run", lambda s: None):
            self.api.save_settings("", "2", "English")
        self.assertEqual(self.api._cfg["keys"], {"anthropic": "secret-key"})
        self.assertNotIn("secret-key", str((self.api.ai(), self.api.state())))
        self.assertNotIn("secret-key", (Path(self.tmp.name) / "config.json").read_text())

    def test_paid_providers_request_and_reply(self):
        schema, seen = engine.GEN_SCHEMA, []

        def fake(reply):
            def http(url, body=None, head=None, **k):
                seen.append((url, body, head))
                return io.BytesIO(json.dumps(reply).encode())
            return patch("models.http", http)
        with fake({"stop_reason": "end_turn", "content": [{"type": "thinking"}, {"type": "text", "text": '{"a": 1}'}]}):
            self.assertEqual(models.make_ask("anthropic", "m", key="k")("p", schema), {"a": 1})
        self.assertEqual((seen[-1][2]["x-api-key"], seen[-1][1]["output_config"]["format"]["schema"]), ("k", schema))
        with fake({"stop_reason": "max_tokens", "content": []}), self.assertRaises(models.AIError):
            models.make_ask("anthropic", "m", key="k")("p", schema)
        with fake({"status": "completed", "output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": '{"a": 2}'}]}]}):
            self.assertEqual(models.make_ask("openai", "m", key="k")("p", schema), {"a": 2})
        self.assertTrue(seen[-1][1]["text"]["format"]["strict"])

    def test_download_reports_progress_and_errors(self):
        lines = [{"status": "pulling", "digest": "a", "total": 10, "completed": 4}, {"status": "success"}]
        for extra, error in ((None, ""), ({"error": "no such model"}, "no such model")):
            data = "\n".join(json.dumps(x) for x in ([extra] if extra else lines)).encode()
            with patch("models.http", lambda *a, **k: io.BytesIO(data)):
                self.api.pull("tiny:1b")
                for _ in range(200):
                    if not self.api.pulling()["active"]:
                        break
                    time.sleep(.01)
            self.assertEqual(self.api.pulling()["error"], error)
        self.assertRaises(ValueError, self.api.pull, "bad name; rm")

    def test_library_rules(self):
        with self.assertRaisesRegex(ValueError, "Вопрос 1"):
            self.api.save_quiz(None, "X", 1, [{"question": "Q", "correct": [], "wrong": ["a", "b", "c"]}])
        qid = self.api.save_quiz(None, "X", 1, self.q)
        self.api.publish(qid, ["-1"])
        for f in (lambda: self.api.save_quiz(qid, "Y", 1, self.q), lambda: self.api.delete_quiz(qid)):
            self.assertRaises(ValueError, f)
        text = (Path(__file__).resolve().parent.parent / "present_perfect.txt").read_text("utf-8")
        self.assertEqual(len(self.api.parse(text)), 9)

    def test_token_is_checked_and_kept_private(self):
        self.assertRaises(ValueError, self.api.save_settings, "bad", "1", "English")
        self.assertNotIn("good", str(self.api.state()))
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE((Path(self.tmp.name) / "settings.json").stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
