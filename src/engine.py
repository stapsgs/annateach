"""Quiz engine: AI generation, validation, per-student variants, scoring. Standard library only."""
from collections import Counter
import contextlib, itertools, json, math, os, random, sqlite3, threading, time

from models import DEFAULT, make_ask

LETTERS = "ABCDEFGH"


# ---------- AI ----------
CURRENT = dict(DEFAULT)         # the desktop app replaces this with the teacher's choice


def ask_model(prompt, schema, temperature=0.7):
    return make_ask(**CURRENT)(prompt, schema, temperature)


STRINGS = {"type": "array", "items": {"type": "string"}}
GEN_SCHEMA = {"type": "object", "required": ["questions"], "properties": {"questions": {
    "type": "array", "items": {"type": "object",
        "required": ["question", "correct", "explanation", "wrong"], "additionalProperties": False,
        "properties": {"question": {"type": "string"}, "correct": STRINGS, "explanation": {"type": "string"},
                       "wrong": STRINGS}}}}, "additionalProperties": False}


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def norm(s):
    return " ".join(str(s).lower().split()).strip(" .")


def problem_with(q, seen=()):
    """Return why a question is unusable, or None. The model is never trusted on structure."""
    if not isinstance(q.get("question"), str) or not all(
            isinstance(q.get(k), list) and all(isinstance(o, str) for o in q[k]) for k in ("correct", "wrong")):
        return "wrong structure"
    if q["kind"] not in ("single", "multi"):
        return "unknown kind"
    if not q["question"].strip() or len(q["question"]) > 500:
        return "question empty or too long"
    if norm(q["question"]) in seen:
        return "duplicate question"
    options = q["correct"] + q["wrong"]
    if not 3 <= len(options) <= len(LETTERS):
        return "needs 3-8 options"
    if any(not o.strip() or len(o) > 200 for o in options):
        return "option empty or too long"
    if len({norm(o) for o in options}) != len(options):
        return "duplicate options"
    if q["kind"] == "single" and len(q["correct"]) != 1:
        return "single needs exactly 1 correct"
    if q["kind"] == "multi" and len(q["correct"]) < 2:
        return "multi needs 2+ correct"
    if not q["wrong"]:
        return "no wrong options"
    return None


def parse_own(text):
    """Teacher's own questions, separated by blank lines: question, '+ right', '- wrong', optional '= explanation'.
    Return (pool, problems)."""
    pool, problems, seen, blocks = [], [], set(), [[]]
    for line in map(str.strip, text.splitlines()):
        if line:
            blocks[-1].append(line)
        else:
            blocks.append([])
    for n, lines in enumerate(filter(None, blocks), 1):
        def take(sign):
            return [x[1:].strip() for x in lines if x[0] in sign]
        q = {"question": "\n".join(x for x in lines if x[0] not in "+-–—="), "correct": take("+"),
             "wrong": take("-–—"), "explanation": " ".join(take("=")), "flag": None}   # phones turn - into a dash
        q["kind"] = "multi" if len(q["correct"]) > 1 else "single"
        if why := problem_with(q, seen):
            problems.append(f"question {n}: {why}")
        seen.add(norm(q["question"]))
        pool.append(q)
    return pool, problems


def read_task(line):
    """One task of the standard library: question | +right | -wrong | -wrong | -wrong | = explanation
    A harder task than its topic ends with its own level: ... | = explanation | @C1"""
    question, *rest = [x.strip() for x in line.split("|")]
    level = rest.pop()[1:] if rest and rest[-1][:1] == "@" else ""
    if not question or any(x[:1] not in ("+", "-", "=") for x in rest) or level not in ("", "B2", "C1", "C2"):
        raise ValueError("expected: question | +right | -wrong | = explanation, then optionally | @B2, @C1 or @C2")
    q = {"question": question, "level": level, "correct": [x[1:].strip() for x in rest if x[0] == "+"],
         "wrong": [x[1:].strip() for x in rest if x[0] == "-"],
         "explanation": " ".join(x[1:].strip() for x in rest if x[0] == "="), "flag": None}
    return {**q, "kind": "multi" if len(q["correct"]) > 1 else "single"}


def read_library(folder):
    """The standard library: [{id, level, base, topic, question, ...}] from topics.txt and NN.txt."""
    out = []
    keywords = dict(line.split(" | ") for line in (folder / "keywords.txt").read_text("utf-8").splitlines())
    for line in (folder / "topics.txt").read_text("utf-8").splitlines():
        number, level, topic = line.split(" | ")
        tasks = (folder / f"{number}.txt").read_text("utf-8").splitlines()
        for n, t in enumerate(tasks, 1):      # "base" is the topic's own level; "level" is higher for the harder tasks
            q = read_task(t)
            out.append({**q, "id": f"s{number}-{n}", "level": q["level"] or level, "base": level, "topic": topic, "keywords": keywords[number]})
    return out


def generate(topic, n_single, n_multi, language="English", ask=ask_model, batch=4, max_calls=10,
             existing=(), progress=lambda done: True):
    """Return (accepted, rejected). Asks in small batches until the pool is full or calls run out."""
    # `existing`: questions already in the library. `progress` is told how many are ready; returning False stops early.
    pool, rejected, seen, calls = [], [], {norm(x) for x in existing}, 0
    for kind, want in (("single", n_single), ("multi", n_multi)):
        got = 0
        rule = ("exactly 1 correct answer and 3 wrong answers" if kind == "single"
                else "2 or 3 correct answers and 2 or 3 wrong answers; the question must say 'select all that apply'")
        while got < want and calls < max_calls and progress(len(pool)):
            calls += 1
            avoid = "\n".join("- " + x for x in [*existing[-20:], *(q["question"] for q in pool)]) or "(none)"
            out = ask(f"You write test questions for a teacher. The teacher asks for: {topic}\nLanguage: {language}\n"
                      f"Write {min(batch, want - got)} questions, each with {rule}.\n"
                      "Every wrong answer must be clearly false, every correct answer clearly true. "
                      "Keep answers short, without letters or numbering. One-sentence explanation.\n"
                      f"Do not repeat these questions:\n{avoid}", GEN_SCHEMA)
            for raw in out.get("questions", []):
                if not isinstance(raw, dict):
                    continue
                q = {**raw, "kind": kind, "flag": None, "explanation": str(raw.get("explanation") or "")}
                for side in ("correct", "wrong"):       # small models add notes such as "--wrong tense" as extra options
                    if isinstance(q.get(side), list):
                        q[side] = [o for o in q[side] if not str(o).strip().startswith("--")]
                why = problem_with(q, seen)
                if why:
                    rejected.append((why, q))
                elif got < want:
                    seen.add(norm(q["question"]))
                    pool.append(q)
                    got += 1
    return pool, rejected


def self_check(pool, ask=ask_model):
    """The model answers each question without seeing the key; disagreement is flagged for the teacher."""
    schema = {"type": "object", "required": ["true_letters"], "additionalProperties": False,
              "properties": {"true_letters": {"type": "array", "items": {"type": "string"}}}}
    for q in pool:
        options = q["correct"] + q["wrong"]
        random.Random(q["question"]).shuffle(options)
        listing = "\n".join(f"{LETTERS[i]}. {o}" for i, o in enumerate(options))
        how = "exactly one option is" if q["kind"] == "single" else "two or more options are"
        out = ask(f"Answer the test question; {how} correct. Return the letters.\n\n{q['question']}\n{listing}",
                  schema, 0)
        picked = {options[LETTERS.index(l[0])] for l in out["true_letters"]
                  if l and l[0] in LETTERS[:len(options)]}
        q["flag"] = None if picked == set(q["correct"]) else "AI check answered: " + "; ".join(sorted(picked))
    return pool


# ---------- scoring ----------
def score_one(kind, correct, chosen, n_options):
    correct, chosen = set(correct), set(chosen)
    if kind == "single":
        return float(chosen == correct)
    # each wrong pick cancels one right pick, or more where wrong options are few, so ticking everything gives 0
    penalty = max(1 / len(correct), 1 / max(1, n_options - len(correct)))
    return max(0.0, len(chosen & correct) / len(correct) - len(chosen - correct) * penalty)


# ---------- storage + student attempts ----------
class NoFreeSet(Exception):
    """Every possible set of questions is already taken by another student."""


class Engine:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=15)
        self.lock, self.depth, self.standard = threading.RLock(), 0, {}     # standard: question -> right answers
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS quiz(id INTEGER PRIMARY KEY, topic TEXT, per_student INT,
                pool TEXT, status TEXT DEFAULT 'draft');
            CREATE TABLE IF NOT EXISTS grp(chat_id INTEGER PRIMARY KEY, title TEXT, active INT DEFAULT 1);
            CREATE TABLE IF NOT EXISTS post(quiz_id INT, chat_id INT, is_open INT DEFAULT 1, PRIMARY KEY(quiz_id, chat_id));
            CREATE TABLE IF NOT EXISTS attempt(quiz_id INT, user_id INT, chat_id INT, name TEXT, items TEXT, pos INT DEFAULT 0,
                done INT DEFAULT 0, score REAL, PRIMARY KEY(quiz_id, user_id));
            CREATE TABLE IF NOT EXISTS message(id INTEGER PRIMARY KEY, chat_id INT, text TEXT, sent_at TEXT);
            CREATE TABLE IF NOT EXISTS last_quiz(id INTEGER);
            CREATE TABLE IF NOT EXISTS member(chat_id INT, user_id INT, name TEXT, username TEXT, status TEXT, PRIMARY KEY(chat_id, user_id));
            CREATE TABLE IF NOT EXISTS seen(update_id INTEGER PRIMARY KEY, at REAL);""")
        with self._tx():        # all or nothing: an interrupted upgrade starts again next time
            new_bank = not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='question'").fetchone()
            self.db.execute("""CREATE TABLE IF NOT EXISTS question(id INTEGER PRIMARY KEY, topic TEXT, key TEXT UNIQUE,
                body TEXT, added_at TEXT)""")
            self._upgrade()
            if new_bank:
                for q in self.library():
                    if q["status"] != "draft":
                        self.bank_add(q["topic"], q["pool"])

    @contextlib.contextmanager
    def _tx(self):
        """One write transaction; nested calls join the outer one. Reads inside it cannot go stale."""
        with self.lock:
            if not self.depth:
                self.db.execute("BEGIN IMMEDIATE")
            self.depth += 1
            try:
                yield
            except BaseException:
                if self.depth == 1 and self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            else:
                if self.depth == 1:
                    try:
                        self.db.execute("COMMIT")
                    except sqlite3.Error:
                        if self.db.in_transaction:
                            self.db.execute("ROLLBACK")
                        raise
            finally:
                self.depth -= 1

    def first_time(self, update_id):
        """Remember a Telegram update; False if it was handled before (Telegram repeats the last ones after a restart)."""
        with self._tx():
            new = self.db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (update_id, time.time())).rowcount == 1
            if new and update_id % 100 == 0:
                self.db.execute("DELETE FROM seen WHERE at < ?", (time.time() - 7 * 86400,))
            return new

    def _upgrade(self):
        """Add what older quiz.db files lack, then (re)create the readable views `result` and `answer`."""
        with self._tx():
            for table, column in (("post", "sent_at"), ("attempt", "started_at"), ("attempt", "finished_at")):
                if column not in [c[1] for c in self.db.execute(f"PRAGMA table_info({table})")]:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
            if "confirmed" not in [c[1] for c in self.db.execute("PRAGMA table_info(post)")]:
                self.db.execute("ALTER TABLE post ADD COLUMN confirmed INT DEFAULT 1")
            for qid, uid, raw in self.db.execute("SELECT quiz_id, user_id, items FROM attempt WHERE done=1").fetchall():
                items = json.loads(raw)
                if any("score" not in it for it in items):
                    for it in items:
                        it.setdefault("score", score_one(it["kind"], it["correct"], it["chosen"], math.inf))  # the rule of that time
                    self.db.execute("UPDATE attempt SET items=? WHERE quiz_id=? AND user_id=?", (json.dumps(items), qid, uid))
            self.db.execute("DROP VIEW IF EXISTS result")
            self.db.execute("""CREATE VIEW result AS SELECT a.quiz_id, q.topic, a.chat_id, g.title AS group_title, a.user_id,
                a.name AS student, a.score, json_array_length(a.items) AS questions, a.done, a.started_at, a.finished_at
                FROM attempt a JOIN quiz q ON q.id=a.quiz_id LEFT JOIN grp g ON g.chat_id=a.chat_id""")
            self.db.execute("DROP VIEW IF EXISTS answer")
            self.db.execute("""CREATE VIEW answer AS SELECT a.quiz_id, a.chat_id, a.user_id, a.name AS student, i.key+1 AS number,
                json_extract(i.value,'$.question') AS question,
                (SELECT group_concat(json_extract(i.value,'$.options['||c.value||']'),'; ')
                    FROM json_each(i.value,'$.chosen') c) AS chosen,
                (SELECT group_concat(json_extract(i.value,'$.options['||c.value||']'),'; ')
                    FROM json_each(i.value,'$.correct') c) AS correct,
                json_extract(i.value,'$.score') AS score FROM attempt a, json_each(a.items) i""")

    def create(self, topic, pool, per_student):
        with self._tx():
            # a number is never used twice, so old Telegram buttons of a deleted quiz cannot reach a new one
            qid = 1 + self.db.execute("SELECT max(COALESCE((SELECT max(id) FROM quiz),0), COALESCE((SELECT max(id) FROM last_quiz),0),"
                                      "COALESCE((SELECT max(quiz_id) FROM attempt),0))").fetchone()[0]
            self.db.execute("DELETE FROM last_quiz")
            self.db.execute("INSERT INTO last_quiz VALUES(?)", (qid,))
            self.db.execute("INSERT INTO quiz(id, topic, per_student, pool) VALUES(?,?,?,?)",
                            (qid, topic, min(per_student, len(pool)), json.dumps(pool)))
            return qid

    def quiz(self, qid):
        with self.lock:
            r = self.db.execute("SELECT topic, per_student, pool, status FROM quiz WHERE id=?", (qid,)).fetchone()
        return r and {"id": qid, "topic": r[0], "per_student": r[1], "pool": json.loads(r[2]), "status": r[3]}

    # groups: Telegram has no "list my groups" call, so the bot remembers them
    def save_group(self, chat_id, title, active=True):
        with self._tx():
            self.db.execute("INSERT INTO grp VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                            "title=excluded.title, active=excluded.active", (chat_id, title, active))

    def groups(self):
        with self.lock:
            return self.db.execute("SELECT chat_id, title FROM grp WHERE active=1 ORDER BY title").fetchall()

    def move_group(self, old, new):
        """Telegram changes a group's id when it is upgraded to a supergroup."""
        with self._tx():
            for table in ("grp", "post", "attempt", "member"):
                self.db.execute(f"UPDATE OR IGNORE {table} SET chat_id=? WHERE chat_id=?", (new, old))
            self.db.execute("DELETE FROM grp WHERE chat_id=?", (old,))

    def drop_group(self, chat_id):
        """Disconnect a group: its open tests are finished, results stay."""
        for (qid,) in self.db_all("SELECT quiz_id FROM post WHERE chat_id=? AND is_open=1", (chat_id,)):
            self.close(qid, chat_id)
        with self._tx():
            self.db.execute("UPDATE grp SET active=0 WHERE chat_id=?", (chat_id,))

    def db_all(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # people: Telegram has no "list the members" call for bots, so the bot remembers everyone it meets in a group
    def note_member(self, chat_id, user_id, name, username="", status="member"):
        with self._tx():
            self.db.execute("INSERT INTO member VALUES(?,?,?,?,?) ON CONFLICT(chat_id, user_id) DO UPDATE SET name=excluded.name, "
                            "username=excluded.username, status=CASE WHEN excluded.status='member' AND member.status='admin' THEN 'admin' ELSE excluded.status END", (chat_id, user_id, name, username or "", status))

    def members(self, chat_id):
        """Everyone known in the group: [{id, name, username, status, started, finished, average}], by name.
        status: member, admin, left, or "test" for someone known only from a test."""
        people = {u: {"id": u, "name": n, "username": un, "status": s, "started": 0, "finished": 0, "average": None}
                  for u, n, un, s in self.db_all("SELECT user_id, name, username, status FROM member WHERE chat_id=?", (chat_id,))}
        for u, n, started, finished, average in self.db_all(
                "SELECT a.user_id, max(a.name), count(*), sum(a.done), avg(CASE WHEN a.done THEN a.score / q.per_student END) "
                "FROM attempt a JOIN quiz q ON q.id=a.quiz_id WHERE a.chat_id=? GROUP BY a.user_id", (chat_id,)):
            p = people.setdefault(u, {"id": u, "name": n, "username": "", "status": "test"})
            p.update(started=started, finished=finished or 0, average=average)
        return sorted(people.values(), key=lambda p: (p["status"] == "left", p["name"].lower()))

    def publish(self, qid, chat_id):
        """Open the quiz in a group. Until `confirm`, it is unknown whether Telegram posted the message."""
        with self._tx():
            self.db.execute("INSERT INTO post(quiz_id, chat_id, is_open, sent_at, confirmed) VALUES(?,?,1,?,0) "
                            "ON CONFLICT DO UPDATE SET is_open=1, confirmed=0", (qid, chat_id, now()))
            self.db.execute("UPDATE quiz SET status='published' WHERE id=?", (qid,))
            q = self.quiz(qid)
            self.bank_add(q["topic"], q["pool"])

    def confirm(self, qid, chat_id):
        with self._tx():
            self.db.execute("UPDATE post SET confirmed=1 WHERE quiz_id=? AND chat_id=?", (qid, chat_id))

    def can_repeat(self, qid, chat_id):
        """The last send got no answer and nobody has started, so sending again is safe."""
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM post p WHERE quiz_id=? AND chat_id=? AND confirmed=0 AND NOT EXISTS("
                                        "SELECT 1 FROM attempt a WHERE a.quiz_id=p.quiz_id AND a.chat_id=p.chat_id)", (qid, chat_id)).fetchone())

    def withdraw(self, qid, chat_id):
        """Telegram refused the message: undo `publish`, so the quiz can be edited or deleted again."""
        with self._tx():
            tries = [d for (d,) in self.db.execute("SELECT done FROM attempt WHERE quiz_id=? AND chat_id=?", (qid, chat_id))]
            if 0 in tries:          # somebody has just started from an older message: let them finish
                return self.confirm(qid, chat_id)
            if tries:
                self.db.execute("UPDATE post SET is_open=0, confirmed=1 WHERE quiz_id=? AND chat_id=?", (qid, chat_id))
                return
            self.db.execute("DELETE FROM post WHERE quiz_id=? AND chat_id=?", (qid, chat_id))
            self.db.execute("UPDATE quiz SET status='draft' WHERE id=? AND NOT EXISTS(SELECT 1 FROM post WHERE quiz_id=?)", (qid, qid))

    def take_back(self, qid, chat_id):
        """The teacher undoes a send. False if a student has already started: then nothing changes."""
        with self._tx():
            if self.db.execute("SELECT 1 FROM attempt WHERE quiz_id=? AND chat_id=?", (qid, chat_id)).fetchone():
                return False
            self.withdraw(qid, chat_id)
            return True

    def students_without_repeats(self, pool, per_student):
        """How many students can get questions that nobody else gets."""
        groups, n_multi = self._mix({"pool": pool, "per_student": per_student})
        return min(len(groups[k]) // n for k, n in (("multi", n_multi), ("single", per_student - n_multi)) if n)

    def posts(self, qid):
        """[(chat_id, group title, is_open)] for every group this quiz was sent to."""
        with self.lock:
            return self.db.execute("SELECT p.chat_id, COALESCE(g.title, p.chat_id), p.is_open FROM post p "
                                   "LEFT JOIN grp g USING(chat_id) WHERE quiz_id=? ORDER BY 2", (qid,)).fetchall()

    def is_open(self, qid, chat_id):
        return any(c == chat_id and o for c, _, o in self.posts(qid))

    def drop(self, qid, number):
        """Teacher removes question `number` (1-based) while the quiz is still a draft."""
        with self._tx():
            q = self.quiz(qid)
            if not q or q["status"] != "draft" or not 1 <= number <= len(q["pool"]) or len(q["pool"]) == 1:
                return False
            q["pool"].pop(number - 1)
            self.db.execute("UPDATE quiz SET pool=?, per_student=? WHERE id=?",
                            (json.dumps(q["pool"]), min(q["per_student"], len(q["pool"])), qid))
            return True

    # ----- question library -----
    def bank_add(self, topic, pool, standard_too=False):
        """Add questions the teacher approved; ones already there are skipped. Returns how many were new.
        Untouched questions of the standard library stay out unless the teacher asked for a copy."""
        if not standard_too:
            pool = [q for q in pool if self.standard.get(norm(q["question"])) != (set(q["correct"]), set(q["wrong"]))]
        with self._tx():
            return sum(self.db.execute("INSERT OR IGNORE INTO question(topic, key, body, added_at) VALUES(?,?,?,?)",
                                       (topic, norm(q["question"]), json.dumps({**q, "flag": None}), now())).rowcount for q in pool)

    def bank_correct(self, old, new):
        """The teacher changed questions of a draft: make the same corrections in the library.
        A library question that was itself changed since then is left alone."""
        parts = ("question", "correct", "wrong", "explanation", "kind")
        before = {norm(q["question"]): q for q in old}
        with self._tx():
            for q in new:
                was = before.get(norm(q["question"]))
                row = self.db.execute("SELECT body FROM question WHERE key=?", (norm(q["question"]),)).fetchone()
                if was and row and all(json.loads(row[0]).get(k) == was[k] for k in parts):
                    self.db.execute("UPDATE question SET body=? WHERE key=?", (json.dumps({**q, "flag": None}), norm(q["question"])))

    def bank(self):
        with self.lock:
            return [{**json.loads(b), "id": i, "topic": t} for i, t, b in
                    self.db.execute("SELECT id, topic, body FROM question ORDER BY topic, id")]

    def bank_edit(self, i, topic, q):
        with self._tx():
            self.db.execute("UPDATE question SET topic=?, key=?, body=? WHERE id=?", (topic, norm(q["question"]), json.dumps(q), i))

    def bank_delete(self, i):
        with self._tx():
            self.db.execute("DELETE FROM question WHERE id=?", (i,))

    # ----- unique sets -----
    @staticmethod
    def _mix(q):
        """The pool by kind, and how many multi questions each student gets (equal for all, so sets are comparable)."""
        groups = {k: [x for x in q["pool"] if x["kind"] == k] for k in ("single", "multi")}
        return groups, round(q["per_student"] * len(groups["multi"]) / len(q["pool"]))

    def possible_sets(self, qid):
        q = self.quiz(qid)
        groups, n_multi = self._mix(q)
        return math.comb(len(groups["multi"]), n_multi) * math.comb(len(groups["single"]), q["per_student"] - n_multi)

    def attempts_outside(self, qid, chats):
        """Sets already taken in other groups."""
        with self.lock:
            return sum(c not in chats for (c,) in self.db.execute("SELECT chat_id FROM attempt WHERE quiz_id=?", (qid,)))

    # ----- used by the desktop app -----
    def library(self):
        with self.lock:
            ids = [i for (i,) in self.db.execute("SELECT id FROM quiz ORDER BY id DESC")]
        return [{**self.quiz(i), "posts": [{"chat": c, "title": str(t), "open": bool(o)} for c, t, o in self.posts(i)]} for i in ids]

    def edit(self, qid, topic, pool, per_student):
        """Replace a draft. A quiz that was already sent never changes, so results stay true."""
        with self._tx():
            return self.db.execute("UPDATE quiz SET topic=?, pool=?, per_student=? WHERE id=? AND status='draft'",
                                   (topic, json.dumps(pool), min(per_student, len(pool)), qid)).rowcount == 1

    def delete_draft(self, qid):
        with self._tx():
            return self.db.execute("DELETE FROM quiz WHERE id=? AND status='draft'", (qid,)).rowcount == 1

    def log_message(self, chat_id, text):
        with self._tx():
            self.db.execute("INSERT INTO message(chat_id, text, sent_at) VALUES(?,?,?)", (chat_id, text, now()))

    def messages(self, limit=30):
        with self.lock:
            return self.db.execute("SELECT COALESCE(g.title, m.chat_id), m.text, m.sent_at FROM message m "
                                   "LEFT JOIN grp g USING(chat_id) ORDER BY m.id DESC LIMIT ?", (limit,)).fetchall()

    def details(self, qid, chat_id):
        """Every student of one group with every answer, best result first."""
        cols = ("user", "student", "score", "questions", "done", "started", "finished")
        with self.lock:
            rows = [dict(zip(cols, r)) for r in self.db.execute(
                "SELECT user_id, student, score, questions, done, started_at, finished_at FROM result "
                "WHERE quiz_id=? AND chat_id=? ORDER BY done DESC, score DESC, student", (qid, chat_id))]
            for row in rows:
                row["answers"] = [dict(zip(("question", "chosen", "correct", "score"), r)) for r in self.db.execute(
                    "SELECT question, chosen, correct, score FROM answer WHERE quiz_id=? AND chat_id=? AND user_id=? "
                    "ORDER BY number", (qid, chat_id, row["user"]))]
        return rows

    def attempt(self, qid, uid):
        with self.lock:
            r = self.db.execute("SELECT name, items, pos, done, score, chat_id FROM attempt WHERE quiz_id=? AND user_id=?",
                                (qid, uid)).fetchone()
        return r and {"name": r[0], "items": json.loads(r[1]), "pos": r[2], "done": bool(r[3]), "score": r[4],
                      "chat_id": r[5]}

    def start(self, qid, uid, name, chat_id):
        """Create this student's own variant, or resume the existing one. Raises NoFreeSet rather than repeat a set."""
        with self._tx():
            if a := self.attempt(qid, uid):
                return a
            q = self.quiz(qid)
            if not q or not self.is_open(qid, chat_id):
                return None
            rnd = random.SystemRandom()     # the code and the library are public, so the order must not be predictable
            groups, n_multi = self._mix(q)
            taken = [frozenset(it["question"] for it in json.loads(raw)) for (raw,) in
                     self.db.execute("SELECT items FROM attempt WHERE quiz_id=?", (qid,))]
            before = {norm(it["question"]) for (raw,) in self.db.execute("SELECT items FROM attempt WHERE user_id=?", (uid,))
                      for it in json.loads(raw)}
            chosen = self._fresh_set(groups, q["per_student"] - n_multi, n_multi, taken, rnd, before)
            items = []
            for x in chosen:
                options = x["correct"] + x["wrong"]
                rnd.shuffle(options)
                items.append({"kind": x["kind"], "question": x["question"], "options": options,
                              "correct": [options.index(c) for c in x["correct"]],
                              "explanation": x["explanation"], "chosen": []})
            self.db.execute("INSERT INTO attempt(quiz_id, user_id, name, items, chat_id, started_at) VALUES(?,?,?,?,?,?)",
                            (qid, uid, name, json.dumps(items), chat_id, now()))
            return self.attempt(qid, uid)

    @staticmethod
    def _fresh_set(groups, n_single, n_multi, taken, rnd, before=()):
        """A set no other student has. While the pool lasts, no question goes to two students, and nobody gets
        a question from their own earlier tests (`before`); after that, the least used questions come first."""
        used, times = set(taken), Counter(x for t in taken for x in t)

        def worn(x):
            return times[x["question"]] + (norm(x["question"]) in before)

        def cost(chosen):
            s = frozenset(x["question"] for x in chosen)
            return s in used, sum(map(worn, chosen)), max((len(s & t) for t in taken), default=0)

        def least_worn(group, n):
            return sorted(rnd.sample(group, len(group)), key=worn)[:n]          # shuffled first, so equals come in any order
        tries = [least_worn(groups["single"], n_single) + least_worn(groups["multi"], n_multi) for _ in range(60 if taken else 1)]
        best = min(tries, key=cost)
        if cost(best)[0]:       # few free sets are left: look through all of them
            every = (list(a + b) for a in itertools.combinations(groups["single"], n_single)
                     for b in itertools.combinations(groups["multi"], n_multi))
            best = next((c for c in every if frozenset(x["question"] for x in c) not in used), None)
            if best is None:
                raise NoFreeSet
        return best

    def act(self, qid, uid, action, item=None, option=None, on=None, update_id=None):
        """Apply a tap: 'pick', 'go' or 'submit'. Returns the attempt, or None if it cannot be changed.
        `on` says whether the option should end up ticked, so a double tap cannot undo itself; None (old buttons) flips it.
        A repeated update_id changes nothing, so a tap is counted once however often Telegram delivers it."""
        with self._tx():
            a = self.attempt(qid, uid)
            if not a or a["done"] or not self.is_open(qid, a["chat_id"]):
                return None
            if update_id is not None and not self.first_time(update_id):
                return a
            if action == "pick" and 0 <= item < len(a["items"]) and 0 <= option < len(a["items"][item]["options"]):
                it = a["items"][item]
                if it["kind"] == "single":
                    it["chosen"] = [option]
                else:
                    on = option not in it["chosen"] if on is None else on
                    it["chosen"] = sorted(set(it["chosen"]) | {option} if on else set(it["chosen"]) - {option})
                a["pos"] = item
            elif action == "go" and 0 <= item < len(a["items"]):
                a["pos"] = item
            elif action == "submit" and all(it["chosen"] for it in a["items"]):
                self._finish(a)
            else:
                return a
            self._save(qid, uid, a)
            return a

    def _finish(self, a):
        a["done"] = True
        for it in a["items"]:
            it["score"] = score_one(it["kind"], it["correct"], it["chosen"], len(it["options"]))
        a["score"] = sum(it["score"] for it in a["items"])

    def _save(self, qid, uid, a):
        self.db.execute("UPDATE attempt SET items=?, pos=?, done=?, score=?, finished_at=? WHERE quiz_id=? AND user_id=?",
                        (json.dumps(a["items"]), a["pos"], a["done"], a["score"], now() if a["done"] else None, qid, uid))

    def close(self, qid, chat_id):
        """Stop the quiz in one group; unfinished attempts are scored on what was answered."""
        with self._tx():
            for (uid,) in self.db.execute("SELECT user_id FROM attempt WHERE quiz_id=? AND chat_id=? "
                                             "AND done=0", (qid, chat_id)).fetchall():
                a = self.attempt(qid, uid)
                self._finish(a)
                self._save(qid, uid, a)
            self.db.execute("UPDATE post SET is_open=0 WHERE quiz_id=? AND chat_id=?", (qid, chat_id))

    def results(self, qid, chat_id):
        with self.lock:
            rows = self.db.execute("SELECT user_id FROM attempt WHERE quiz_id=? AND chat_id=?",
                                   (qid, chat_id)).fetchall()
            attempts = [self.attempt(qid, u) for (u,) in rows]
        table = sorted(((a["name"], a["score"] if a["done"] else None, len(a["items"])) for a in attempts),
                       key=lambda r: (r[1] is None, -(r[1] or 0), r[0]))
        stats = {}
        for a in attempts:
            for it in a["items"] if a["done"] else []:
                stats.setdefault(it["question"], []).append(it["score"])
        hardest = sorted((sum(v) / len(v), len(v), q) for q, v in stats.items())
        return table, hardest
