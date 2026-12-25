"""Telegram layer. Run on the teacher's computer: BOT_TOKEN=... TEACHER_ID=... python3 bot.py"""
import http.client, json, math, os, sqlite3, threading, time, urllib.error, urllib.request
import engine
from engine import Engine, NoFreeSet, LETTERS, generate, parse_own, self_check

HELP = ("/new <topic and level> - create a draft with the AI model chosen in the app\n"
        "/new 3 <topic and level> - the same, 3 questions per student (1-10), one correct answer each\n"
        "/own 3 <topic>, then your own questions on new lines (+ right, - wrong, = explanation, blank line between)\n/show <id> - review it\n"
        "/drop <id> <question number> - remove a question\n/publish <id> - choose a group and send\n/groups - connected groups\n"
        "/results <id> - by group\n/close <id> - finish in one group\n\n"
        "To connect a group, add me to it, or write /connect there.")


class ApiError(Exception):
    pass


class SendUnknown(ValueError):
    pass


class NotEnoughQuestions(ValueError):
    def __init__(self, sets, students):
        self.sets, self.students = sets, students
        super().__init__(f"only {sets} different sets for {students} students; add more questions")


def telegram(token):
    def call(method, **params):
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                     json.dumps(params).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            if e.code >= 500:                   # a server failure does not say whether the request was carried out
                raise ConnectionError(f"Telegram error {e.code}") from None
            raise ApiError(e.read().decode(errors="replace")) from None
        except (ValueError, KeyError, TypeError, http.client.HTTPException) as e:     # a reply that was cut off or is not JSON
            raise ConnectionError(f"bad reply: {type(e).__name__}") from None
    return call


def percent(x):
    return f"{math.floor(x * 100 + .5)}%"       # rounds halves up, like the table on the screen


def num(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


def button(text, data):
    return {"text": text, "callback_data": data}


class Bot:
    def __init__(self, api, engine, teacher_id, pool_size=(6, 4), per_student=5, language="English"):
        self.api, self.engine, self.teacher = api, engine, teacher_id
        self.running, self.status, self.update_id, self.warned = True, "connecting", None, set()
        self.pool_size, self.per_student, self.language = pool_size, per_student, language

    # ----- what a student sees -----
    def view(self, qid, a, page=0):
        if a["done"]:
            lines = [f"Result: {num(a['score'])} / {len(a['items'])}"]
            for n, it in enumerate(a["items"], 1):
                ok = set(it["chosen"]) == set(it["correct"])
                lines.append(f"\n{'✅' if ok else '❌'} {n}. {it['question']}" + ("" if ok else "\nCorrect: " + "; ".join(
                    it["options"][i] for i in it["correct"]) + "\n" + it["explanation"]))
            pages = [""]
            for line in lines:                  # Telegram allows 4096 characters in one message
                if pages[-1] and len(pages[-1]) + len(line) > 3500:
                    pages.append("")
                pages[-1] += ("\n" if pages[-1] else "") + line[:3900]
            page = min(max(page, 0), len(pages) - 1)
            nav = [button("‹ Back", f"v:{qid}:{page - 1}")] if page else []
            nav += [button("More answers ›", f"v:{qid}:{page + 1}")] if page + 1 < len(pages) else []
            return pages[page].strip("\n"), {"inline_keyboard": [nav] if nav else []}
        p, total = a["pos"], len(a["items"])
        it = a["items"][p]
        multi = it["kind"] == "multi"
        text = (f"Question {p + 1} of {total} · {'select ALL correct' if multi else 'select ONE'}\n\n{it['question']}\n\n"
                + "\n".join(f"{LETTERS[i]}. {o}" for i, o in enumerate(it["options"])))
        mark = ("☑️ ", "⬜ ") if multi else ("🔘 ", "")
        picks = [button(mark[i not in it["chosen"]] + LETTERS[i], f"p:{qid}:{p}:{i}:{int(i not in it['chosen'])}") for i in range(len(it["options"]))]
        nav = [button("‹ Back", f"g:{qid}:{p - 1}")] if p else []
        nav += [button("Next ›", f"g:{qid}:{p + 1}")] if p + 1 < total else []
        rows = [picks[i:i + 4] for i in range(0, len(picks), 4)] + [nav]
        if all(x["chosen"] for x in a["items"]):
            rows.append([button("Submit answers", f"f:{qid}")])
        return text, {"inline_keyboard": [r for r in rows if r]}

    def on_callback(self, cb):
        user, msg = cb["from"], cb["message"]
        if cb["data"].startswith("t:"):
            return self.on_teacher_button(cb)
        action, qid, *rest = cb["data"].split(":")
        qid, rest = int(qid), [int(x) for x in rest]
        name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        self.meet(msg["chat"], user)
        # the variant is always looked up by who pressed, never by anything in the button
        if action == "s":
            try:
                a = self.engine.start(qid, user["id"], name, msg["chat"]["id"])
            except NoFreeSet:
                if qid not in self.warned:
                    self.warned.add(qid)
                    self.say(f"Test #{qid}: all question sets are taken, so {name} could not start. "
                             "Add questions to the library and send a new test.")
                return self.api("answerCallbackQuery", callback_query_id=cb["id"], show_alert=True,
                                text="All question sets are taken. Please tell your teacher.")
        elif action == "v":                     # another page of the corrections; before the end it shows the question
            a = self.engine.attempt(qid, user["id"])
        else:
            verb = {"p": "pick", "g": "go", "f": "submit"}[action]
            a = self.engine.act(qid, user["id"], verb, *rest, update_id=self.update_id) or self.engine.attempt(qid, user["id"])
        if not a:
            return self.api("answerCallbackQuery", callback_query_id=cb["id"], text="This test is closed.", show_alert=True)
        try:
            self.api("answerCallbackQuery", callback_query_id=cb["id"])
        except (ApiError, OSError) as e:      # a late tap is already saved, so still refresh the screen
            print("late tap:", e)
        text, markup = self.view(qid, a, rest[0] if action == "v" else 0)
        chat = msg["chat"]["id"]
        if msg.get("ephemeral_message_id"):
            try:
                return self.api("editEphemeralMessageText", chat_id=chat, receiver_user_id=user["id"],
                                ephemeral_message_id=msg["ephemeral_message_id"], text=text, reply_markup=markup)
            except ApiError as e:
                if "not modified" in str(e):
                    return
        self.api("sendMessage", chat_id=chat, text=text, reply_markup=markup, protect_content=True,
                 ephemeral_message_parameters={"callback_query_id": cb["id"]})

    # ----- teacher -----
    def say(self, text, chat=None):
        for i in range(0, len(text), 4000):
            self.api("sendMessage", chat_id=chat or self.teacher, text=text[i:i + 4000])

    def make_draft(self, topic, count=None, choice=None):
        """With a count: single-answer questions only, and a pool three times the set so that sets differ."""
        try:
            size = (3 * count, 0) if count else self.pool_size
            ask = engine.make_ask(**(choice or engine.CURRENT))         # the same model to the end, even if the choice changes
            pool, rejected = generate(topic, *size, language=self.language, ask=ask)
            if not pool:
                return self.say("The model returned no usable questions. Try a more specific topic.")
            qid = self.engine.create(topic, self_check(pool, ask=ask), count or self.per_student)
            self.say(self.preview(qid) + f"\n\n({len(rejected)} malformed questions were discarded)")
        except Exception as e:
            self.say(f"Generation failed: {e}")

    def own_draft(self, arg):
        head, _, body = arg.partition("\n")
        first, _, rest = head.strip().partition(" ")
        count, topic = (int(first), rest.strip()) if first.isdecimal() and rest.strip() else (None, head.strip())
        pool, problems = parse_own(body)
        if not topic or not pool or count == 0:
            return self.say(HELP)
        if problems:
            return self.say("Nothing was saved. Please correct:\n" + "\n".join(problems))
        self.say(self.preview(self.engine.create(topic, pool, count or len(pool))))

    def preview(self, qid):
        q = self.engine.quiz(qid)
        out = [f"Test #{qid} [{q['status']}]: {q['topic']}\n{len(q['pool'])} in the pool, {q['per_student']} per student"]
        for n, x in enumerate(q["pool"], 1):
            out.append(f"\n{n}. [{x['kind']}] {x['question']}\n" + "\n".join(
                [f"  ✅ {o}" for o in x["correct"]] + [f"  ✗ {o}" for o in x["wrong"]])
                + (f"\n  ⚠️ {x['flag']}" if x["flag"] else ""))
        return "\n".join(out)

    def check_unique(self, qid, chat_id):
        """Refuse a quiz that cannot give everybody in its groups a different set."""
        chats, people = {chat_id} | {c for c, _, is_open in self.engine.posts(qid) if is_open}, 0
        for c in chats:
            count = self.api("getChatMemberCount", chat_id=c)
            people += max(count - 1, 1) if isinstance(count, int) else 1        # minus the bot itself
        people += self.engine.attempts_outside(qid, chats)
        sets = self.engine.possible_sets(qid)
        if sets < people:
            raise NotEnoughQuestions(sets, people)

    def post_test(self, qid, chat_id):
        """Post the Start message and return its number; raises if Telegram did not accept it."""
        q = self.engine.quiz(qid)
        self.check_unique(qid, chat_id)
        again = self.engine.can_repeat(qid, chat_id)
        self.engine.publish(qid, chat_id)       # open first, so the earliest tap is accepted
        try:
            sent = self.api("sendMessage", chat_id=chat_id,
                     text=f"📝 {q['topic']}\n{q['per_student']} questions, each student gets their own set. "
                          "Only you will see your questions. Press Start again at any time to continue.",
                     reply_markup={"inline_keyboard": [[button("Start", f"s:{qid}")]]})
        except ApiError:                        # refused for certain: as if it was never sent
            if not again:                       # but an earlier unconfirmed message may be in the group: then stay open
                self.engine.withdraw(qid, chat_id)
            raise
        except OSError:                         # no answer: students may already see it, so it stays open
            raise SendUnknown("Telegram did not confirm. Check the group: if the test is there, all is well; "
                              "if not, send it again.") from None
        try:
            self.engine.confirm(qid, chat_id)
        except sqlite3.OperationalError as e:   # it is sent; only the note about it was not saved
            print("not confirmed:", e)
        return sent.get("message_id") if isinstance(sent, dict) else None

    def send_test(self, qid, chat_id):
        try:
            self.post_test(qid, chat_id)
        except (ApiError, OSError, ValueError) as e:
            return self.say(f"Could not send to this group: {e}")
        self.say(f"Test #{qid} sent to: {dict(self.engine.groups()).get(chat_id, chat_id)}")

    def choose(self, action, qid):
        """Ask the teacher which group, as buttons."""
        if action == "publish":
            options = self.engine.groups()
            question, empty = f"Send test #{qid} to which group?", "No groups yet. Add me to a group first."
        else:
            options = [(c, title) for c, title, is_open in self.engine.posts(qid) if is_open]
            question, empty = f"Finish test #{qid} in which group?", "This test is not open in any group."
        if not options:
            return self.say(empty)
        self.api("sendMessage", chat_id=self.teacher, text=question, reply_markup={
            "inline_keyboard": [[button(str(title)[:60], f"t:{action}:{qid}:{c}")] for c, title in options[:50]]})

    def on_teacher_button(self, cb):
        try:
            self.api("answerCallbackQuery", callback_query_id=cb["id"])
        except (ApiError, OSError) as e:        # only the little clock on the button; the action itself still runs
            print("late tap:", e)
        if cb["from"]["id"] != self.teacher:
            return
        _, action, qid, chat_id = cb["data"].split(":")
        qid, chat_id = int(qid), int(chat_id)
        # a second tap must not post twice or close twice
        if action == "publish" and self.engine.is_open(qid, chat_id) and not self.engine.can_repeat(qid, chat_id):
            self.say("This test is already open in that group.")
        elif action == "publish" and chat_id in dict(self.engine.groups()):
            self.send_test(qid, chat_id)
        elif action == "close" and self.engine.is_open(qid, chat_id):
            self.engine.close(qid, chat_id)
            self.say(self.report(qid, chat_id))

    def on_membership(self, m):
        """The bot was added to or removed from a chat."""
        chat = m["chat"]
        if chat["type"] not in ("group", "supergroup"):
            return
        if m["new_chat_member"]["status"] in ("left", "kicked"):
            self.engine.save_group(chat["id"], chat["title"], active=False)
        elif m["from"]["id"] == self.teacher and m.get("old_chat_member", {}).get("status", "left") in ("left", "kicked"):   # strangers may add the bot too; ignore their groups
            self.engine.save_group(chat["id"], chat["title"])
            self.say(f"Group connected: {chat['title']}")

    def meet(self, chat, user, status="member"):
        """Remember a person seen in a connected group."""
        if chat.get("type") in ("group", "supergroup") and chat["id"] in dict(self.engine.groups()) and not user.get("is_bot"):
            name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or str(user["id"])
            try:
                self.engine.note_member(chat["id"], user["id"], name, user.get("username", ""), status)
            except sqlite3.Error as e:        # the list of people is a convenience; a test must go on without it
                print("member not saved:", repr(e))

    def on_member(self, m):
        """Someone joined or left a group (Telegram tells the bot only where it is an administrator)."""
        status = m["new_chat_member"]["status"]
        self.meet(m["chat"], m["new_chat_member"]["user"],
                  "left" if status in ("left", "kicked") else "admin" if status in ("administrator", "creator") else "member")

    def on_message(self, msg):
        if "migrate_to_chat_id" in msg:
            return self.engine.move_group(msg["chat"]["id"], msg["migrate_to_chat_id"])
        for user in msg.get("new_chat_members", []):
            self.meet(msg["chat"], user)
        if "left_chat_member" in msg:
            self.meet(msg["chat"], msg["left_chat_member"], "left")
        elif "from" in msg and not msg.get("new_chat_members"):
            self.meet(msg["chat"], msg["from"])
        text = msg.get("text", "")
        if msg.get("from", {}).get("id") != self.teacher or not text.startswith("/"):
            return
        cmd, _, arg = text.partition(" ")
        cmd, private = cmd.split("@")[0], msg["chat"]["type"] == "private"
        if cmd == "/new" and arg.strip() and private:
            first, _, rest = arg.strip().partition(" ")
            count, topic = (int(first), rest.strip()) if first.isdecimal() and rest.strip() else (None, arg.strip())
            if count is not None and not 1 <= count <= 10:
                return self.say("Choose from 1 to 10 questions per student, for example: /new 3 Present Perfect, B1")
            choice = dict(engine.CURRENT)       # what is announced is what is used
            self.say(f"Generating with {choice['model']}"
                     f"{'' if choice['provider'] == 'ollama' else ' (paid)'}, please wait…")
            threading.Thread(target=self.make_draft, args=(topic, count, choice), daemon=True).start()
            return
        if cmd == "/own" and private:
            return self.own_draft(arg)
        if cmd == "/connect" and not private:
            self.engine.save_group(msg["chat"]["id"], msg["chat"]["title"])
            return self.say(f"Group connected: {msg['chat']['title']}")
        if cmd == "/groups":
            return self.say("\n".join(["Connected groups:"] + [t for _, t in self.engine.groups()]))
        nums = [int(x) for x in arg.split() if x.isdigit()]
        if cmd not in ("/show", "/drop", "/publish", "/results", "/close") or not nums or not self.engine.quiz(nums[0]):
            return self.say(HELP)
        qid = nums[0]
        if cmd == "/publish":
            self.choose("publish", qid)
        elif cmd == "/drop":
            ok = len(nums) > 1 and self.engine.drop(qid, nums[1])
            self.say(self.preview(qid) if ok else "Nothing removed (draft tests only, and one question must stay).")
        elif cmd == "/show":
            self.say(self.preview(qid))
        elif cmd == "/close":
            self.choose("close", qid)
        else:
            self.say("\n\n".join(self.report(qid, c) for c, _, _ in self.engine.posts(qid)) or "Not sent to any group yet.")

    def report(self, qid, chat_id):
        table, hardest = self.engine.results(qid, chat_id)
        title, is_open = next((t, o) for c, t, o in self.engine.posts(qid) if c == chat_id)
        out = [f"Test #{qid} · {title} · {'open' if is_open else 'finished'}"]
        out += [f"{name}: " + ("in progress" if s is None else f"{num(s)}/{n} ({percent(s / n)})") for name, s, n in table]
        if hardest:
            out.append("\nHardest questions:")
            out += [f"{percent(avg)} of {n} answers: {q}" for avg, n, q in hardest[:3]]
        return "\n".join(out)

    def handle(self, update):
        if "callback_query" in update:
            self.on_callback(update["callback_query"])
        elif "my_chat_member" in update:
            self.on_membership(update["my_chat_member"])
        elif "chat_member" in update:
            self.on_member(update["chat_member"])
        elif "message" in update:
            self.on_message(update["message"])

    def process(self, u):
        """Handle one update. A student's tap is safe to repeat (see Engine.act), so while the database cannot save,
        it is tried again and again; Telegram keeps the later ones meanwhile. Returns False if stopped before it was saved."""
        tap = "callback_query" in u and not u["callback_query"].get("data", "").startswith("t:")
        safe, waits, net_tries, new = tap or "my_chat_member" in u, [1, 3, 10], 1, False
        while True:
            try:
                self.update_id = u["update_id"]
                new = new or safe or self.engine.first_time(u["update_id"])
                if new:
                    self.handle(u)
                return True
            except sqlite3.OperationalError as e:       # disk full, locked, unreadable
                print("not saved:", repr(e))
                if not waits and not safe:
                    return True
                self.status = "disk error"
                for _ in range(waits.pop(0) if waits else 10):
                    time.sleep(1)
                    if not self.running:
                        return False
            except OSError as e:
                print("update failed:", repr(e))
                if not tap or not net_tries:
                    return True
                net_tries -= 1
                time.sleep(1)
            except Exception as e:
                print("update failed:", repr(e))
                return True

    def run(self):
        offset = 0
        while self.running:
            try:
                updates = self.api("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query", "my_chat_member", "chat_member"])
                updates = [(u["update_id"], u) for u in updates]
            except Exception as e:      # whatever goes wrong here, keep polling
                print("getUpdates:", repr(e))
                self.status = "conflict" if "Conflict" in str(e) else "bad token" if "Unauthorized" in str(e) else "offline"
                time.sleep(3)
                continue
            self.status = "online"
            for number, u in updates:
                if not self.running or not self.process(u):     # leave the rest to the next start
                    return
                self.status, offset = "online", number + 1


if __name__ == "__main__":
    Bot(telegram(os.environ["BOT_TOKEN"]), Engine("quiz.db"), int(os.environ["TEACHER_ID"]),
        language=os.environ.get("QUIZ_LANGUAGE", "English")).run()
