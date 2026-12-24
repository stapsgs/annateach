"""python3 -m unittest  - no network, no AI, no Telegram account needed."""
import io, json, sqlite3, tempfile, threading, unittest, urllib.error
from pathlib import Path
from unittest.mock import Mock, patch
from bot import ApiError, Bot, telegram
from engine import Engine, generate, problem_with, score_one, self_check

TEACHER, GROUP, GROUP_B = 1, -1001234567890, -1009876543210


def q(n, kind="single"):
    correct = [f"right{n}"] if kind == "single" else [f"right{n}a", f"right{n}b"]
    return {"kind": kind, "question": f"Q{n}?", "correct": correct, "wrong": [f"w{n}x", f"w{n}y"],
            "explanation": "because", "flag": None}


POOL = [q(i) for i in range(12)] + [q(i, "multi") for i in range(12, 20)]


class FakeTelegram:
    """Records calls and remembers the private message each student is looking at."""
    def __init__(self):
        self.calls, self.screens, self.owner, self.fail_edit = [], {}, {}, False

    def __call__(self, method, **p):
        self.calls.append((method, p))
        if method == "editEphemeralMessageText":
            if self.fail_edit:
                raise ApiError("message not found")
            self.screens[p["receiver_user_id"]] = p
        elif "ephemeral_message_parameters" in p:
            self.screens[self.owner[p["ephemeral_message_parameters"]["callback_query_id"]]] = p
        for row in p.get("reply_markup", {}).get("inline_keyboard", []):
            for b in row:
                assert len(b["callback_data"].encode()) <= 64
        assert len(p.get("text", "")) <= 4096
        return {}


class BotFlow(unittest.TestCase):
    def setUp(self):
        self.tg, self.engine = FakeTelegram(), Engine()
        self.bot = Bot(self.tg, self.engine, TEACHER)
        self.qid = self.engine.create("Biology", POOL, 5)
        self.n = 0
        self.addCleanup(self.engine.db.close)
        for chat, title in ((GROUP, "7A"), (GROUP_B, "7B")):
            self.membership(chat, title, "member", TEACHER)
        self.tg.calls.clear()

    def membership(self, chat, title, status, by):
        self.bot.handle({"my_chat_member": {"chat": {"id": chat, "type": "supergroup", "title": title},
                                            "from": {"id": by}, "new_chat_member": {"status": status}}})

    def teacher_tap(self, action, chat=GROUP, uid=TEACHER):
        self.bot.handle({"callback_query": {"id": "t", "from": {"id": uid, "first_name": "T"},
                         "message": {"chat": {"id": TEACHER}}, "data": f"t:{action}:{self.qid}:{chat}"}})

    def tap(self, uid, data, ephemeral=True, chat=GROUP):
        self.n += 1
        self.tg.owner[str(self.n)] = uid
        msg = {"chat": {"id": chat}, **({"ephemeral_message_id": uid} if ephemeral else {"message_id": 7})}
        self.bot.handle({"callback_query": {"id": str(self.n), "from": {"id": uid, "first_name": f"S{uid}"},
                                            "message": msg, "data": data}})

    def command(self, text, uid=TEACHER, chat="supergroup"):
        self.bot.handle({"message": {"from": {"id": uid}, "chat": {"id": GROUP, "type": chat, "title": "7A"}, "text": text}})

    def answer(self, uid, right):
        for i, it in enumerate(self.engine.attempt(self.qid, uid)["items"]):
            for o in it["correct"] if right else [next(x for x in range(9) if x not in it["correct"])]:
                self.tap(uid, f"p:{self.qid}:{i}:{o}")

    def test_one_post_thirty_students(self):
        self.teacher_tap("publish")
        students = range(10, 40)
        for s in students:
            self.tap(s, f"s:{self.qid}", ephemeral=False)
        public = [p for m, p in self.tg.calls if m == "sendMessage" and p["chat_id"] != TEACHER and "ephemeral_message_parameters" not in p]
        self.assertEqual(len(public), 1)
        attempts = [self.engine.attempt(self.qid, s) for s in students]
        self.assertEqual(len({str([i["question"] for i in a["items"]]) for a in attempts}), 30)
        for a in attempts:
            self.assertEqual(sum(i["kind"] == "multi" for i in a["items"]), 2)
            self.assertEqual(len({i["question"] for i in a["items"]}), 5)
        for s in students:
            self.answer(s, right=s % 2 == 0)
            self.tap(s, f"f:{self.qid}")
        self.assertIn("Result: 5 / 5", self.tg.screens[10]["text"])
        self.assertIn("Result: 0 / 5", self.tg.screens[11]["text"])
        self.command(f"/results {self.qid}", chat="private")
        self.assertEqual(self.tg.calls[-1][1]["chat_id"], TEACHER)
        self.assertIn("S10: 5/5 (100%)", self.tg.calls[-1][1]["text"])

    def test_key_is_not_shown_before_submit_and_answers_lock_after(self):
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.assertNotIn("because", str(self.tg.screens[10]))
        self.tap(10, f"f:{self.qid}")                       # incomplete: must not submit
        self.assertFalse(self.engine.attempt(self.qid, 10)["done"])
        self.answer(10, right=False)
        self.tap(10, f"f:{self.qid}")
        self.answer(10, right=True)                         # too late
        self.assertEqual(self.engine.attempt(self.qid, 10)["score"], 0)

    def test_restart_resumes_and_lost_message_is_resent(self):
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.answer(10, right=True)
        before = self.engine.attempt(self.qid, 10)
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.assertEqual(before, self.engine.attempt(self.qid, 10))
        self.tg.fail_edit = True
        self.tap(10, f"g:{self.qid}:0")
        self.assertIn("ephemeral_message_parameters", self.tg.calls[-1][1])

    def test_close_scores_unfinished_and_blocks_newcomers(self):
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.tap(10, f"p:{self.qid}:0:{self.engine.attempt(self.qid, 10)['items'][0]['correct'][0]}")
        self.teacher_tap("close")
        self.assertEqual(self.engine.attempt(self.qid, 10)["score"], 1)
        self.tap(11, f"s:{self.qid}", ephemeral=False)
        self.assertIsNone(self.engine.attempt(self.qid, 11))

    def test_teacher_chooses_a_group_and_groups_are_independent(self):
        self.command(f"/publish {self.qid}", chat="private")
        rows = self.tg.calls[-1][1]["reply_markup"]["inline_keyboard"]
        self.assertEqual([r[0]["text"] for r in rows], ["7A", "7B"])
        self.teacher_tap("publish", GROUP)
        self.tap(20, f"s:{self.qid}", ephemeral=False, chat=GROUP_B)      # not sent to 7B yet
        self.assertIsNone(self.engine.attempt(self.qid, 20))
        self.teacher_tap("publish", GROUP_B)
        self.teacher_tap("publish", GROUP_B)                             # double tap: no second post
        posts = [p["chat_id"] for m, p in self.tg.calls if "Start" in str(p.get("reply_markup"))]
        self.assertEqual(posts, [GROUP, GROUP_B])
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.tap(20, f"s:{self.qid}", ephemeral=False, chat=GROUP_B)
        self.teacher_tap("close", GROUP)
        self.assertTrue(self.engine.attempt(self.qid, 10)["done"])
        self.assertFalse(self.engine.attempt(self.qid, 20)["done"])
        self.answer(20, right=True)
        self.tap(20, f"f:{self.qid}", chat=GROUP_B)
        self.assertEqual(self.engine.results(self.qid, GROUP_B)[0], [("S20", 5.0, 5)])
        self.assertEqual([r[0] for r in self.engine.results(self.qid, GROUP)[0]], ["S10"])

    def test_group_list_follows_membership(self):
        self.membership(-5, "Stranger's", "member", by=99)
        self.membership(GROUP_B, "7B", "kicked", by=99)
        self.assertEqual(self.engine.groups(), [(GROUP, "7A")])
        self.teacher_tap("publish")
        self.bot.handle({"message": {"chat": {"id": GROUP}, "migrate_to_chat_id": -777}})
        self.assertEqual(self.engine.groups(), [(-777, "7A")])
        self.assertTrue(self.engine.is_open(self.qid, -777))

    def test_new_accepts_a_question_count(self):
        made = []
        self.bot.make_draft = lambda *a: made.append(a)
        with patch("bot.threading.Thread", lambda target, args, daemon: Mock(start=lambda: target(*args))):
            for text in ("3 Present Perfect, B1", "Photosynthesis, grade 7", "0 Verbs", "11 Verbs"):
                self.command("/new " + text, chat="private")
        self.assertEqual([m[:2] for m in made], [("Present Perfect, B1", 3), ("Photosynthesis, grade 7", None)])

    def test_counted_draft_gives_that_many_single_questions(self):
        with patch("bot.generate", lambda topic, s, m, **k: ([q(i) for i in range(s)] + [q(i, "multi") for i in range(m)], [])), \
                patch("bot.self_check", lambda pool, ask: pool):
            self.bot.make_draft("Present Perfect", 3)
        quiz = self.engine.quiz(self.qid + 1)
        self.assertEqual((len(quiz["pool"]), quiz["per_student"]), (9, 3))
        self.assertEqual({x["kind"] for x in quiz["pool"]}, {"single"})

    def test_own_questions(self):
        text = (Path(__file__).resolve().parent.parent / "present_perfect.txt").read_text("utf-8")
        self.assertLess(len(text), 4096)                    # must fit in one Telegram message
        self.command(text, chat="private")
        self.qid += 1
        quiz = self.engine.quiz(self.qid)
        self.assertEqual((quiz["topic"], len(quiz["pool"]), quiz["per_student"]), ("Present Perfect", 9, 3))
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.answer(10, right=True)
        self.tap(10, f"f:{self.qid}")
        self.assertIn("Result: 3 / 3", self.tg.screens[10]["text"])

    def test_own_questions_with_a_mistake_are_not_saved(self):
        self.command("/own Verbs\nGood?\n+ a\n— b\n- c\n\nBad?\n- a\n- b\n- c", chat="private")
        self.assertIn("question 2: single needs exactly 1 correct", self.tg.calls[-1][1]["text"])
        self.assertIsNone(self.engine.quiz(self.qid + 1))

    def test_late_tap_still_updates_the_screen(self):
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        real = self.tg.__call__
        def late(method, **p):
            if method == "answerCallbackQuery":
                raise ApiError("query is too old")
            return real(method, **p)
        self.bot.api = late
        self.tap(10, f"g:{self.qid}:1")
        self.assertIn("Question 2 of 5", self.tg.screens[10]["text"])

    def test_a_set_is_never_repeated_for_latecomers(self):
        self.qid = self.engine.create("Small", POOL[:3], 2)                    # 3 different sets
        self.teacher_tap("publish")
        for s in range(10, 15):
            self.tap(s, f"s:{self.qid}", ephemeral=False)
        sets = [frozenset(i["question"] for i in a["items"]) for s in range(10, 15) if (a := self.engine.attempt(self.qid, s))]
        self.assertEqual((len(sets), len(set(sets))), (3, 3))
        self.assertEqual(sum("all question sets are taken" in str(p.get("text")) for _, p in self.tg.calls), 1)   # teacher told once

    def test_repeated_update_counts_once(self):
        self.qid = self.engine.create("M", [q(1, "multi")], 1)
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.tg.owner["x"] = 10
        update = {"update_id": 77, "callback_query": {"id": "x", "from": {"id": 10, "first_name": "S"}, "data": f"p:{self.qid}:0:1",
                                                      "message": {"chat": {"id": GROUP}, "ephemeral_message_id": 10}}}
        for _ in range(3):
            self.bot.process(update)
        self.assertEqual(self.engine.attempt(self.qid, 10)["items"][0]["chosen"], [1])
        on = self.tg.screens[10]["reply_markup"]["inline_keyboard"][0][2]["callback_data"]       # a real double tap: two updates
        for n in (80, 81):
            self.bot.process({"update_id": n, "callback_query": {**update["callback_query"], "data": on}})
        self.assertEqual(self.engine.attempt(self.qid, 10)["items"][0]["chosen"], [1, 2])
        off = self.tg.screens[10]["reply_markup"]["inline_keyboard"][0][2]["callback_data"]
        self.bot.process({"update_id": 82, "callback_query": {**update["callback_query"], "data": off}})
        self.assertEqual(self.engine.attempt(self.qid, 10)["items"][0]["chosen"], [1])

    def test_long_disk_failure_keeps_the_answer(self):
        self.qid = self.engine.create("M", [q(1)], 1)
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.tg.owner["x"] = 10
        update = {"update_id": 90, "callback_query": {"id": "x", "from": {"id": 10, "first_name": "S"}, "data": f"p:{self.qid}:0:1:1",
                                                      "message": {"chat": {"id": GROUP}, "ephemeral_message_id": 10}}}
        save, fails = self.engine._save, [sqlite3.OperationalError("full")] * 30

        def flaky(*a):
            if fails:
                raise fails.pop()
            save(*a)
        with patch.object(self.engine, "_save", flaky), patch("bot.time.sleep"):
            self.assertTrue(self.bot.process(update))
        self.assertEqual(self.engine.attempt(self.qid, 10)["items"][0]["chosen"], [1])
        self.bot.running = False
        with patch.object(self.engine, "_save", side_effect=sqlite3.OperationalError("full")), patch("bot.time.sleep"):
            self.assertFalse(self.bot.process({**update, "update_id": 91}))     # stopped: Telegram will deliver it again

    def test_refused_repeat_keeps_the_first_message_working(self):
        answers = [ConnectionError("Telegram error 502"), ApiError("Too Many Requests")]

        def failing(method, **p):
            if method == "sendMessage" and p["chat_id"] == GROUP and answers:
                raise answers.pop(0)
            return self.tg(method, **p)
        self.bot.api = failing
        self.teacher_tap("publish")
        self.teacher_tap("publish")
        self.assertEqual(answers, [])
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.assertTrue(self.engine.is_open(self.qid, GROUP) and self.engine.attempt(self.qid, 10))

    def test_server_error_is_not_a_refusal(self):
        for code, kind in ((502, OSError), (400, ApiError)):
            error = urllib.error.HTTPError("u", code, "", {}, io.BytesIO(b"{}"))
            with patch("bot.urllib.request.urlopen", side_effect=error), self.assertRaises(kind):
                telegram("t")("sendMessage")

    def test_answer_survives_database_and_network_errors(self):
        self.qid = self.engine.create("M", [q(1)], 1)
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.tg.owner["x"] = 10
        update = {"update_id": 78, "callback_query": {"id": "x", "from": {"id": 10, "first_name": "S"}, "data": f"p:{self.qid}:0:2",
                                                      "message": {"chat": {"id": GROUP}, "ephemeral_message_id": 10}}}
        save, api, fails = self.engine._save, self.bot.api, [sqlite3.OperationalError("disk"), ConnectionError("net")]

        def flaky_save(*a):
            if len(fails) == 2:
                raise fails.pop(0)
            save(*a)

        def flaky_api(method, **p):
            if method == "editEphemeralMessageText" and fails:
                raise fails.pop(0)
            return api(method, **p)
        self.bot.api = flaky_api
        with patch.object(self.engine, "_save", flaky_save), patch("bot.time.sleep"):
            self.bot.process(update)
        self.assertEqual(self.engine.attempt(self.qid, 10)["items"][0]["chosen"], [2])
        self.assertIn("🔘 C", str(self.tg.screens[10]))

    def test_unconfirmed_send_keeps_students_working_and_can_be_repeated(self):
        def silent(method, **p):
            if method == "sendMessage" and p["chat_id"] == GROUP:
                raise TimeoutError
            return self.tg(method, **p)
        self.bot.api = silent
        self.teacher_tap("publish")
        self.assertTrue(self.engine.can_repeat(self.qid, GROUP))
        self.bot.api = self.tg
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.assertFalse(self.engine.attempt(self.qid, 10)["done"])
        self.assertFalse(self.engine.can_repeat(self.qid, GROUP))

    def test_bot_survives_a_broken_reply(self):
        class Cut(io.BytesIO):
            pass
        with patch("bot.urllib.request.urlopen", lambda *a, **k: Cut(b'{"ok": tr')), self.assertRaises(OSError):
            telegram("t")("getUpdates")
        replies = [KeyError("result"), ValueError("json")]

        def api(method, **p):
            if replies:
                raise replies.pop()
            self.bot.running = False
            return []
        self.bot.api = api
        with patch("bot.time.sleep"):
            self.bot.run()
        self.assertEqual(self.bot.status, "online")

    def test_two_programs_cannot_undo_a_finished_result(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            a, b = Engine(d + "/x.db"), Engine(d + "/x.db")
            qid = a.create("t", [q(1)], 1)
            a.publish(qid, 1)
            a.start(qid, 1, "s", 1)
            tapping = threading.Thread(target=lambda: [a.act(qid, 1, "pick", 0, i % 3) for i in range(60)])
            tapping.start()
            b.close(qid, 1)
            tapping.join()
            self.assertTrue(b.attempt(qid, 1)["done"])
            a.db.close()
            b.db.close()

    def test_long_result_is_shown_in_pages(self):
        pool = [{**q(i), "explanation": "because " * 12} for i in range(60)]
        self.qid = self.engine.create("Long", pool, 60 - 1)
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        for i, it in enumerate(self.engine.attempt(self.qid, 10)["items"]):
            self.engine.act(self.qid, 10, "pick", i, (it["correct"][0] + 1) % 3)
        self.tap(10, f"f:{self.qid}")
        seen = ""
        while True:
            screen = self.tg.screens[10]
            self.assertLessEqual(len(screen["text"]), 4096)
            seen += screen["text"]
            more = [b["callback_data"] for r in screen["reply_markup"]["inline_keyboard"] for b in r if "More" in b["text"]]
            if not more:
                break
            self.tap(10, more[0])
        self.assertEqual(seen.count("❌"), 59)

    def test_teacher_action_survives_network_and_disk_errors(self):
        self.teacher_tap("publish")
        close, fails = self.engine.close, [sqlite3.OperationalError("locked")]

        def flaky(*a):
            if fails:
                raise fails.pop()
            close(*a)

        def api(method, **p):
            if method == "answerCallbackQuery":
                raise ConnectionError("net")
            return self.tg(method, **p)
        self.bot.api = api
        with patch.object(self.engine, "close", flaky), patch("bot.time.sleep"):
            self.bot.process({"update_id": 500, "callback_query": {"id": "x", "from": {"id": self.bot.teacher},
                              "data": f"t:close:{self.qid}:{GROUP}", "message": {"chat": {"id": self.bot.teacher}}}})
        self.assertFalse(self.engine.is_open(self.qid, GROUP))

    def test_database_of_the_first_version_opens_with_all_results(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            db = sqlite3.connect(d + "/x.db")
            db.executescript("""CREATE TABLE quiz(id INTEGER PRIMARY KEY, topic TEXT, per_student INT, pool TEXT, status TEXT DEFAULT 'draft');
                CREATE TABLE grp(chat_id INTEGER PRIMARY KEY, title TEXT, active INT DEFAULT 1);
                CREATE TABLE post(quiz_id INT, chat_id INT, is_open INT DEFAULT 1, PRIMARY KEY(quiz_id, chat_id));
                CREATE TABLE attempt(quiz_id INT, user_id INT, chat_id INT, name TEXT, items TEXT, pos INT DEFAULT 0,
                    done INT DEFAULT 0, score REAL, PRIMARY KEY(quiz_id, user_id));""")
            item = {"kind": "single", "question": "Q1?", "options": ["a", "b", "c"], "correct": [0], "explanation": "", "chosen": [0]}
            db.execute("INSERT INTO quiz VALUES(4,'T',1,?,'published')", (json.dumps([q(1), q(2)]),))
            db.execute("INSERT INTO grp VALUES(-1,'7A',1)")
            db.execute("INSERT INTO post VALUES(4,-1,1)")
            db.executemany("INSERT INTO attempt VALUES(4,?,-1,?,?,0,?,?)", [(1, "A", json.dumps([item]), 1, 1.0), (2, "B", json.dumps([item]), 0, None)])
            db.commit()
            db.close()
            for _ in range(2):          # the second opening must change nothing
                e = Engine(d + "/x.db")
                self.assertEqual([(r["student"], r["score"], r["done"]) for r in e.details(4, -1)], [("A", 1.0, 1), ("B", None, 0)])
                self.assertEqual((len(e.bank()), e.is_open(4, -1)), (2, True))
                self.assertTrue(e.act(4, 2, "pick", 0, 1))
                e.db.close()

    def test_details_and_database_views(self):
        self.teacher_tap("publish")
        self.tap(10, f"s:{self.qid}", ephemeral=False)
        self.answer(10, right=True)
        self.tap(10, f"f:{self.qid}")
        row, = self.engine.details(self.qid, GROUP)
        self.assertEqual((row["student"], row["score"], row["questions"], len(row["answers"])), ("S10", 5, 5, 5))
        for x in row["answers"]:
            self.assertEqual((x["score"], sorted(x["chosen"].split("; "))), (1, sorted(x["correct"].split("; "))))
        self.assertTrue(row["finished"])

    def test_sent_quiz_cannot_be_edited_or_deleted(self):
        self.assertTrue(self.engine.edit(self.qid, "New", POOL[:3], 5))
        self.assertEqual(self.engine.quiz(self.qid)["per_student"], 3)
        self.teacher_tap("publish")
        self.assertFalse(self.engine.edit(self.qid, "X", POOL, 5))
        self.assertFalse(self.engine.delete_draft(self.qid))

    def test_students_cannot_use_teacher_commands(self):
        for c in ("publish", "show", "results", "close"):
            self.command(f"/{c} {self.qid}", uid=10)
        self.assertEqual(self.tg.calls, [])
        self.teacher_tap("publish", uid=10)
        self.assertEqual(self.engine.posts(self.qid), [])


class Rules(unittest.TestCase):
    def test_scoring(self):
        self.assertEqual(score_one("single", [1], [1], 4), 1)
        self.assertEqual(score_one("single", [1], [0], 4), 0)
        self.assertEqual(score_one("multi", [0, 1], [0], 4), .5)
        self.assertEqual(score_one("multi", [0, 1], [0, 1, 2], 4), .5)
        self.assertEqual(score_one("multi", [0, 1], [0, 1, 2, 3], 4), 0)
        self.assertEqual(score_one("multi", [*range(7)], [*range(8)], 8), 0)
        self.assertEqual(score_one("multi", [0, 1, 2], [0, 1, 2], 4), 1)

    def test_bad_ai_output_is_rejected(self):
        self.assertIsNone(problem_with(q(1)))
        self.assertTrue(problem_with({**q(1), "correct": ["a", "b"]}))
        self.assertTrue(problem_with({**q(1, "multi"), "correct": ["a"]}))
        self.assertTrue(problem_with({**q(1), "wrong": ["Right1.", "z"]}))
        self.assertTrue(problem_with(q(1), seen={"q1?"}))
        self.assertTrue(problem_with({**q(1), "wrong": "saw"}))

    def test_generation_stops_when_model_only_repeats_itself(self):
        pool, rejected = generate("t", 3, 0, ask=lambda *a: {"questions": [q(1)]}, max_calls=5)
        self.assertEqual((len(pool), len(rejected)), (1, 4))

    def test_model_notes_are_not_answer_options(self):
        raw = {**q(1), "wrong": ["saw", "--past simple; wrong tense", "see"]}
        pool, _ = generate("t", 1, 0, ask=lambda *a: {"questions": [raw]})
        self.assertEqual(pool[0]["wrong"], ["saw", "see"])

    def test_self_check_flags_disagreement(self):
        pool = self_check([q(1)], ask=lambda *a: {"true_letters": ["A", "B"]})
        self.assertTrue(pool[0]["flag"])


if __name__ == "__main__":
    unittest.main()
