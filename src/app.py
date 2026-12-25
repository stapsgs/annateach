"""Desktop app for the teacher (Mac and Windows): python3 app.py. Needs: pip install pywebview certifi openpyxl"""
import html, json, os, random, re, shutil, sqlite3, sys, tempfile, threading, time, webbrowser
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
if FROZEN and sys.platform == "darwin":     # a packaged app cannot rely on this Mac's own certificates
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())

from bot import ApiError, Bot, NotEnoughQuestions, SendUnknown, percent, num, telegram
import engine, models, updater
from search import find, split_count, words
from version import VERSION
from engine import Engine, generate, norm, parse_own, problem_with, read_library, self_check

HERE = Path(__file__).resolve().parent


def data_dir():
    if os.environ.get("ANNATEACH_DATA"):
        d = Path(os.environ["ANNATEACH_DATA"])
    elif sys.platform == "win32":
        d = Path(os.environ["APPDATA"]) / "AnnaTeach"
    else:
        d = Path.home() / "Library" / "Application Support" / "AnnaTeach"
    d.mkdir(parents=True, exist_ok=True)
    return d


MODEL_NAME = re.compile(r"[A-Za-z0-9][\w.:/-]{0,120}")


def memory_gb():
    try:
        if sys.platform == "win32":
            import ctypes
            kb = ctypes.c_ulonglong()
            ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kb))
            return round(kb.value / 2**20)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30)
    except (OSError, ValueError, AttributeError):
        return 0


PROBLEMS = {"question empty or too long": "нет текста вопроса или он длиннее 500 знаков",
            "duplicate question": "такой вопрос уже есть", "needs 3-8 options": "нужно от 3 до 8 вариантов ответа",
            "option empty or too long": "пустой или слишком длинный вариант ответа",
            "duplicate options": "есть одинаковые варианты ответа",
            "single needs exactly 1 correct": "отметьте верный ответ", "no wrong options": "нужен хотя бы один неверный ответ"}


SAVING = threading.Lock()


def write_safely(path, text):
    """Replace a file in one step: after a crash or a full disk the old one is still whole. Readable by this user only."""
    temp = path.with_name(f"{path.name}.{threading.get_ident()}.new")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def only_one(folder):
    """Hold a lock while the app runs. None if another copy already uses this data folder; the system frees it on exit."""
    f = open(folder / "app.lock", "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def readable(e):
    if isinstance(e, SendUnknown):
        return "Telegram не подтвердил отправку. Посмотрите в группу: если тест там есть, всё в порядке. Если нет, отправьте этот же тест ещё раз из раздела «Тесты»."
    if isinstance(e, NotEnoughQuestions):
        return f"не отправлено. Разных наборов: {e.sets}, а учеников: {e.students}. Добавьте вопросы, чтобы у каждого был свой набор."
    text = str(e)
    for sign, ru in (("Unauthorized", "Telegram не принял токен бота."), ("Not Found", "Telegram не принял токен бота."),
                     ("kicked", "Бот удалён из этой группы."), ("not a member", "Бота нет в этой группе."),
                     ("not enough rights", "Боту запрещено писать в эту группу."), ("Too Many", "Слишком много сообщений, подождите минуту.")):
        if sign in text:
            return ru
    return "Нет связи с Telegram." if isinstance(e, OSError) else text


class Api:
    """Everything the window can ask for. Names starting with _ are not visible to the page."""
    def __init__(self, folder, connect=telegram, start=True):
        self._dir, self._connect = Path(folder), connect
        self._engine, self._bot, self._name = Engine(str(self._dir / "quiz.db")), None, ""
        self._standard = read_library(HERE / "library")
        self._engine.standard = {norm(q["question"]): (set(q["correct"]), set(q["wrong"])) for q in self._standard}
        self._topics = self._by_topic(self._standard, True)
        self._sent = {}                 # (quiz, group) -> message, for undoing a send
        self._file = self._dir / "settings.json"
        self._cfg, self._code = {}, f"{random.SystemRandom().randrange(10**6):06}"
        if self._file.exists():
            try:
                self._cfg = dict(json.loads(self._file.read_text("utf-8")))
            except (ValueError, TypeError):         # keep the damaged file, start as if new
                os.replace(self._file, self._dir / "settings.damaged.json")
        self._publishing, self._generating = threading.Lock(), threading.Lock()
        self._ai = {"done": 0, "total": 0, "stop": False}
        self._window = None
        self._upd = {"active": False, "step": "", "done": 0, "total": 0, "error": ""}
        self._pull = {"model": "", "active": False, "done": 0, "total": 0, "status": "", "error": "", "stop": False}
        try:
            self._config()
        except ValueError as e:         # shown again on the settings page
            print(e)
        if start:
            self._start()

    def _start(self):
        if self._bot:
            self._bot.running = False
        self._bot = None
        if self._cfg.get("token") and self._cfg.get("teacher"):
            self._bot = Bot(self._connect(self._cfg["token"]), self._engine, self._cfg["teacher"],
                            language=self._cfg.get("language", "English"))
            threading.Thread(target=self._bot.run, daemon=True).start()

    def _need_bot(self):
        if not self._bot:
            raise ValueError("Сначала подключите бота в разделе «Настройки».")
        return self._bot

    # ----- state -----
    def state(self):
        return {"status": self._bot.status if self._bot else "not set", "name": self._cfg.get("name", ""),
                "teacher": self._cfg.get("teacher", ""), "language": self._cfg.get("language", "English"),
                "folder": str(self._dir), "code": self._code, "send": self._cfg.get("send", {}), "groups": [{"id": str(c), "title": t} for c, t in self._engine.groups()]}

    # ----- help and updates -----
    def help(self):
        return {"html": (HERE / "help.html").read_text("utf-8"), "version": VERSION, "windows": sys.platform == "win32"}

    def check_update(self):
        try:
            info = updater.latest()
        except (OSError, ValueError, KeyError):
            raise ValueError("Не удалось проверить обновления. Проверьте интернет.") from None
        except updater.UpdateError as e:
            raise ValueError(str(e)) from None
        return {k: info[k] for k in ("version", "notes", "newer")}

    def update(self):
        """Download and check the new version, then close; a helper replaces the app and opens it again."""
        if self._upd["active"]:
            return
        if self._generating.locked() or self._pull["active"]:
            raise ValueError("Подождите, пока закончит работу ИИ или скачается модель.")
        state = self._upd = {"active": True, "step": "", "done": 0, "total": 0, "error": ""}

        def work():
            try:
                updater.update(self._engine.db, self._dir, lambda step, done=0, total=0: state.update(step=step, done=done, total=total))
                state["step"] = "restart"
                time.sleep(1.5)
                self._window.destroy()
            except updater.UpdateError as e:
                state["error"] = str(e)
            except Exception as e:
                print("update:", repr(e))
                state["error"] = "Обновить не удалось, осталась прежняя версия. Проверьте интернет и попробуйте ещё раз."
            finally:
                state["active"] = False
        threading.Thread(target=work, daemon=True).start()

    def updating(self):
        return self._upd

    # ----- settings -----
    def find_teacher(self, token):
        """Who sent the code shown in the app to the bot's private chat. Works only while the bot is not running."""
        try:
            for u in reversed(self._connect(token.strip())("getUpdates", timeout=0)):
                m = u.get("message", {})
                if m.get("chat", {}).get("type") == "private" and m.get("text", "").strip() == self._code:
                    self._code = f"{random.SystemRandom().randrange(10**6):06}"      # each code works once
                    return {"id": m["from"]["id"], "name": m["from"].get("first_name", "")}
        except (ApiError, OSError) as e:
            raise ValueError(readable(e)) from None
        raise ValueError(f"Код пока не пришёл. Отправьте {self._code} своему боту в личный чат и повторите.")

    def save_settings(self, token, teacher, language):
        token = token.strip() or self._cfg.get("token", "")
        if not token or not str(teacher).strip().isdecimal():
            raise ValueError("Нужны токен бота и числовой ID учителя.")
        try:
            me = self._connect(token)("getMe")
        except (ApiError, OSError) as e:
            raise ValueError(readable(e)) from None
        self._cfg = {**self._cfg, "token": token, "teacher": int(teacher), "language": language, "name": me["username"]}
        self._save_cfg()
        self._start()

    def _save_cfg(self):
        with SAVING:
            write_safely(self._file, json.dumps(self._cfg))

    # ----- library -----
    def library(self):
        return [{**q, "sets": str(self._engine.possible_sets(q["id"])), "posts": [{**p, "chat": str(p["chat"])} for p in q["posts"]]} for q in self._engine.library()]

    @staticmethod
    def _checked(questions):
        """Questions from the edit form, validated; the message names the one to correct."""
        pool, seen = [], set()
        for n, x in enumerate(questions, 1):
            q = {"question": x["question"].strip(), "correct": [o.strip() for o in x["correct"]],
                 "wrong": [o.strip() for o in x["wrong"]], "explanation": x.get("explanation", "").strip(),
                 "flag": x.get("flag"), "kind": "multi" if len(x["correct"]) > 1 else "single"}
            if why := problem_with(q, seen):
                raise ValueError(f"Вопрос {n}: {PROBLEMS.get(why, why)}.")
            seen.add(norm(q["question"]))
            pool.append(q)
        if not pool:
            raise ValueError("Добавьте хотя бы один вопрос.")
        return pool

    def save_quiz(self, qid, topic, per_student, questions):
        if not topic.strip():
            raise ValueError("Введите название теста.")
        pool = self._checked(questions)
        if not 1 <= int(per_student) <= len(pool):
            raise ValueError(f"Вопросов на ученика: от 1 до {len(pool)}.")
        if qid is None:
            self._engine.bank_add(topic.strip(), pool)
            return self._engine.create(topic.strip(), pool, int(per_student))
        old = self._engine.quiz(int(qid))
        if not self._engine.edit(int(qid), topic.strip(), pool, int(per_student)):
            raise ValueError("Тест уже отправлен, изменить его нельзя. Сделайте копию.")
        self._engine.bank_add(topic.strip(), pool)
        self._engine.bank_correct(old["pool"], pool)
        return int(qid)

    def delete_quiz(self, qid):
        if not self._engine.delete_draft(int(qid)):
            raise ValueError("Удалить можно только черновик.")

    # ----- question library -----
    def questions(self):
        """The teacher's own library."""
        return self._engine.bank()

    def standard(self):
        """The library that comes with the app. It never changes on this computer; an edited task is saved as the teacher's own."""
        return self._standard

    def save_questions(self, i, topic, questions):
        """Add reviewed questions to the library, or replace one. Returns how many were new."""
        if not topic.strip():
            raise ValueError("Введите тему.")
        pool = self._checked(questions)
        if i is None:
            mine = {norm(q["question"]): q for q in self._engine.bank()}
            for q in pool:      # the same question with other answers: say so instead of dropping the teacher's changes
                old = mine.get(norm(q["question"]))
                if old and any(old[k] != q[k] for k in ("correct", "wrong", "explanation")):
                    raise ValueError(f"В «Моей» библиотеке уже есть вопрос «{q['question'][:80]}» с другими ответами. Измените его там или поменяйте текст вопроса здесь.")
            return self._engine.bank_add(topic.strip(), pool, standard_too=True)
        if len(pool) != 1:
            raise ValueError("Здесь должен быть один вопрос.")
        try:
            self._engine.bank_edit(int(i), topic.strip(), {**pool[0], "flag": None})
        except sqlite3.IntegrityError:
            raise ValueError("Такой вопрос уже есть в библиотеке.") from None

    def delete_question(self, i):
        self._engine.bank_delete(int(i))

    @staticmethod
    def _fits(q, kind, level):
        """level: "" the topic's own level, "B2"/"C1"/"C2" only its harder tasks of that level, "all" everything. Own questions have no level."""
        return kind in ("", q["kind"]) and (level == "all" or "base" not in q or q["level"] == (level or q["base"]))

    def send_unique(self, topic, count, chats, standard=False, kind="", level=""):
        """One action: take every question on the topic (of one kind and level) and send; each student gets their own set."""
        self._need_bot()
        pool = [{k: v for k, v in q.items() if k not in ("id", "topic", "level", "base", "keywords")}
                for q in (self._standard if standard else self._engine.bank()) if q["topic"] == topic and self._fits(q, kind, level)]
        if not 1 <= int(count) <= len(pool):
            raise ValueError(f"По этой теме вопросов: {len(pool)}. Выберите число от 1 до {len(pool)}.")
        qid = self._engine.create(topic, pool, int(count))
        try:
            res = self.publish(qid, chats)
        finally:
            self._engine.delete_draft(qid)      # only if it reached no group
        if any(not r["error"] or r["unsure"] for r in res):
            old = self._cfg.get("send", {}).get("recent", [])
            this = {"topic": topic, "standard": bool(standard)}
            self._cfg["send"] = {"count": int(count), "kind": kind, "level": level, "chat": str(chats[-1]), "recent": [this, *(r for r in old if r != this)][:6]}
            try:
                self._save_cfg()
            except OSError as e:                # the test is sent; only these conveniences were not saved
                print("not remembered:", e)
        return res

    @staticmethod
    def _by_topic(questions, standard):
        out = {}
        for q in questions:
            t = out.setdefault(q["topic"], {"topic": q["topic"], "standard": standard, "level": q.get("base", q.get("level", "")),
                                            "keywords": q.get("keywords", ""), "pool": [], "body": set()})
            t["pool"].append(q)
            t["body"].update(words(" ".join([q["question"], *q["correct"], *q["wrong"]])))
        return list(out.values())

    def find_topics(self, text, count=5, kind="", level=""):
        """Topics of both libraries for the typed words; the recent ones if nothing is typed. A number at the end sets the count."""
        everything = self._by_topic(self._engine.bank(), False) + self._topics
        text, typed = split_count(text)
        count = typed or int(count or 0)
        if text:
            found = find(everything, text)
        elif level in ("B2", "C1", "C2"):
            found = self._topics                                 # nothing typed: every topic that has tasks of the chosen level
        else:
            by = {(t["topic"], t["standard"]): t for t in everything}
            found = [by[k] for r in self._cfg.get("send", {}).get("recent", []) if (k := (r["topic"], r["standard"])) in by]
        hits = []
        hard = level in ("B2", "C1", "C2")                       # a chosen level: only topics that have such tasks, shown with that level
        for t in found:
            pool = [q for q in t["pool"] if self._fits(q, kind, level)]
            if len(hits) == 20 or hard and t["standard"] and not pool:
                continue
            hits.append({"topic": t["topic"], "standard": t["standard"], "level": level if hard and t["standard"] else t["level"], "size": len(pool),
                         "harder": [] if level else sorted({q["level"] for q in t["pool"] if q.get("base", q.get("level")) != q.get("level")}),
                         "free": self._engine.students_without_repeats(pool, count) if 1 <= count <= len(pool) else 0})
        return {"hits": hits, "count": typed}

    def undo_send(self, qid, chat):
        """Take a test back while nobody has started it: the message disappears from the group."""
        key = int(qid), int(chat)
        with self._publishing:
            if key not in self._sent:
                raise ValueError("Эту отправку уже нельзя отменить.")
            if not self._engine.take_back(*key):
                raise ValueError("Кто-то из учеников уже начал. Тест можно завершить в разделе «Результаты».")
            message = self._sent.pop(key)
            self._engine.delete_draft(key[0])
        try:
            self._need_bot().api("deleteMessage", chat_id=key[1], message_id=message)
        except (ApiError, OSError, ValueError) as e:
            print("not deleted:", e)
            raise ValueError("Тест отменён, начать его нельзя. Но сообщение убрать не удалось: удалите его в группе сами.") from None

    def parse(self, text):
        first, _, rest = text.strip().partition("\n")
        pool, problems = parse_own(rest if first.startswith("/own") else text)
        if problems or not pool:
            raise ValueError("; ".join(re.sub(r"question (\d+): (.*)", lambda m: f"Вопрос {m[1]}: {PROBLEMS.get(m[2], m[2])}", p)
                                       for p in problems) or "Вопросы не найдены.")
        return pool

    # ----- AI models -----
    def _config(self):
        """Read config.json every time, so a change made by hand works without a restart."""
        path = self._dir / "config.json"
        if not path.exists():
            self._write_config("ollama", models.DEFAULT["model"], models.DEFAULT["url"])
        try:
            c = json.loads(path.read_text("utf-8-sig"))
            provider, model = c.get("provider", "ollama"), c["model"].strip()
            url = c.get("ollama_url", models.DEFAULT["url"]).rstrip("/")
            if provider != "ollama" and provider not in models.CLOUD or not model:
                raise ValueError
        except (ValueError, KeyError, AttributeError, TypeError):
            raise ValueError(f"Ошибка в файле настроек модели: {path}") from None
        cfg = {"provider": provider, "model": model, "url": url, "key": self._cfg.get("keys", {}).get(provider, "")}
        engine.CURRENT = cfg            # also used by /new in Telegram
        return cfg

    def _write_config(self, provider, model, url):
        write_safely(self._dir / "config.json", json.dumps({"provider": provider, "model": model, "ollama_url": url}, indent=2))

    def ai(self):
        """Everything the models page shows. Keys themselves are never sent to the page."""
        out = {"file": str(self._dir / "config.json"), "provider": "", "model": "", "error": "", "running": False,
               "local": [], "ram": memory_gb(), "free": round(shutil.disk_usage(self._dir).free / 1e9), "cloud": [
                   {"id": p, **c, "ready": bool(self._cfg.get("keys", {}).get(p))} for p, c in models.CLOUD.items()]}
        have, url = {}, models.DEFAULT["url"]
        try:
            cfg = self._config()
            out["provider"], out["model"], url = cfg["provider"], cfg["model"], cfg["url"]
        except ValueError as e:
            out["error"] = str(e)
        try:
            have = models.installed(url)
            out["running"] = True
        except (OSError, models.AIError):
            pass
        known = {n: (s, note) for n, s, note in models.CATALOGUE}
        out["local"] = [{"name": n, "size": have.get(n, s), "note": note, "installed": n in have} for n, (s, note) in known.items()]
        out["local"] += [{"name": n, "size": s, "note": "", "installed": True} for n, s in have.items() if n not in known]
        if not out["error"] and out["provider"] == "ollama":
            if not out["running"]:
                out["error"] = "Программа Ollama не запущена на этом компьютере."
            elif not {out["model"], out["model"] + ":latest"} & set(have):
                out["error"] = f"Модель {out['model']} не скачана."
        elif not out["error"] and not self._cfg.get("keys", {}).get(out["provider"]):
            out["error"] = "Для платной модели нужен ключ API."
        return out

    def choose_model(self, provider, model):
        if not MODEL_NAME.fullmatch(model.strip()) or provider != "ollama" and provider not in models.CLOUD:
            raise ValueError("Введите название модели.")
        try:
            url = self._config()["url"]
        except ValueError:
            url = models.DEFAULT["url"]     # choosing in the app also repairs a broken file
        self._write_config(provider, model.strip(), url)
        self._config()

    def save_key(self, provider, key):
        """An empty key removes the saved one."""
        key = key.strip()
        if key:
            try:
                models.check_key(provider, key)
            except (OSError, models.AIError) as e:
                raise ValueError(f"Ключ не сохранён: {e}") from None
        self._cfg = {**self._cfg, "keys": {**self._cfg.get("keys", {}), provider: key}}
        self._save_cfg()

    def open_link(self, name):
        """Only these pages; the window cannot open arbitrary addresses."""
        links = {"ollama": "https://ollama.com/download", **{p: c["keys"] for p, c in models.CLOUD.items()}}
        if name == "newgroup" and self._cfg.get("name"):        # Telegram asks which group to add the bot to, as an administrator
            links[name] = f"https://t.me/{self._cfg['name']}?startgroup=connect&admin=restrict_members+delete_messages"
        url = links.get(name, name)
        if url in links.values() or url == "https://t.me/BotFather":
            webbrowser.open(url)

    def pull(self, model):
        model = model.strip()
        if not MODEL_NAME.fullmatch(model):
            raise ValueError("Введите название модели, например qwen3:8b.")
        if self._pull["active"]:
            raise ValueError("Другая модель уже скачивается.")
        size = next((s for n, s, _ in models.CATALOGUE if n == model), 0)
        if shutil.disk_usage(self._dir).free / 1e9 < size + 5:
            raise ValueError(f"Мало места на диске: нужно {size + 5:.0f} ГБ с запасом.")
        url = self._config()["url"]
        state = self._pull = {"model": model, "active": True, "done": 0, "total": 0, "status": "", "error": "", "stop": False}

        def work():
            def progress(status, done, total):
                state.update(status=status, done=done, total=total)
                return not state["stop"]
            try:
                if not models.pull(url, model, progress) and not state["stop"]:
                    state["error"] = "Скачивание прервалось. Нажмите «Скачать» ещё раз, оно продолжится."
            except (OSError, ValueError, models.AIError) as e:
                state["error"] = str(e) if isinstance(e, models.AIError) else "Нет связи с Ollama или интернетом."
            finally:
                state["active"] = False
        threading.Thread(target=work, daemon=True).start()

    def pulling(self):
        return self._pull

    def stop_pull(self):
        self._pull["stop"] = True

    def remove_model(self, model):
        cfg = self._config()
        if cfg["provider"] == "ollama" and cfg["model"] == model:
            raise ValueError("Эта модель сейчас выбрана. Сначала выберите другую.")
        try:
            models.remove(cfg["url"], model)
        except (OSError, models.AIError) as e:
            raise ValueError(f"Не удалось удалить: {e}") from None

    def generate(self, prompt, count, several, choice=None):
        """Draft questions for review; nothing is saved until the teacher saves them. choice: [provider, model]."""
        count = int(count)
        if not prompt.strip() or not 1 <= count <= 30:
            raise ValueError("Напишите запрос и выберите от 1 до 30 вопросов.")
        cfg = self._config()
        if choice:
            cfg = {**cfg, "provider": choice[0], "model": choice[1], "key": self._cfg.get("keys", {}).get(choice[0], "")}
        if cfg["provider"] != "ollama" and not cfg["key"]:
            raise ValueError("Для платной модели нужен ключ API. Добавьте его в разделе «Модели ИИ».")
        if not self._generating.acquire(blocking=False):
            raise ValueError("ИИ уже составляет вопросы.")
        try:
            self._ai = {"done": 0, "total": count, "stop": False}
            ask, began = models.make_ask(**cfg), time.time()

            def progress(done):
                self._ai["done"] = done
                return not self._ai["stop"]
            pool, _ = generate(prompt.strip(), 0 if several else count, count if several else 0, max_calls=count // 2 + 4,
                               language=self._cfg.get("language", "English"), progress=progress, ask=ask,
                               batch=4 if cfg["provider"] == "ollama" else 10,
                               existing=[q["question"] for q in self._engine.bank()])
            progress(len(pool))
            for q in pool:
                if self._ai["stop"]:
                    q["flag"] = "самопроверка не проводилась"
                else:
                    self_check([q], ask=ask)
        except OSError:
            raise ValueError("Программа Ollama не запущена." if cfg["provider"] == "ollama" else "Нет связи с сервисом ИИ.") from None
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"ИИ не справился с запросом: {e}") from None
        finally:
            self._generating.release()
        if not pool:
            raise ValueError("Вопросов не получилось. Уточните запрос.")
        return {"pool": pool, "model": cfg["model"], "seconds": round(time.time() - began)}

    def generating(self):
        return self._ai

    def stop_generating(self):
        self._ai["stop"] = True

    # ----- groups: each one is handled separately, so one failure does not hide the others -----
    def _each_group(self, chats, action):
        titles, out = dict(self._engine.groups()), []
        for c in dict.fromkeys(int(c) for c in chats):
            try:
                if c not in titles:
                    raise ValueError("Группа не подключена.")
                out.append({"group": titles[c], "error": None, "unsure": False, **(action(c) or {})})
            except (ApiError, OSError, ValueError) as e:
                out.append({"group": titles.get(c, str(c)), "error": readable(e), "unsure": isinstance(e, SendUnknown)})
        return out

    def publish(self, qid, chats):
        bot, qid = self._need_bot(), int(qid)
        if not self._engine.quiz(qid):
            raise ValueError("Тест не найден.")

        def send(c):
            if self._engine.is_open(qid, c) and not self._engine.can_repeat(qid, c):
                raise ValueError("Этот тест там уже открыт.")
            if message := bot.post_test(qid, c):
                self._sent[qid, c] = message
            return {"undo": [qid, str(c)] if message else None}
        with self._publishing:                  # a double click must not post twice
            return self._each_group(chats, send)

    def close_quiz(self, qid, chat):
        if self._bot and self._bot.status == "disk error":
            raise ValueError("Ответы учеников сейчас не сохраняются: проверьте место на диске. Завершите тест, когда предупреждение слева исчезнет.")
        self._engine.close(int(qid), int(chat))

    def send_message(self, text, chats):
        bot, text = self._need_bot(), text.strip()
        if not 1 <= len(text) <= 4000:
            raise ValueError("Введите текст до 4000 знаков.")

        def send(c):
            bot.api("sendMessage", chat_id=c, text=text)
            self._engine.log_message(c, text)
        return self._each_group(chats, send)

    # ----- groups and their people -----
    def group(self, chat):
        """One group for the Groups page: everyone the program knows there, and what the bot may do."""
        chat, bot = int(chat), self._need_bot()
        if chat not in dict(self._engine.groups()):
            raise ValueError("Группа не подключена.")
        out = {"count": None, "can_remove": False, "error": None}
        try:
            out["count"] = bot.api("getChatMemberCount", chat_id=chat)
            me = bot.api("getMe").get("id")
            for a in bot.api("getChatAdministrators", chat_id=chat) or []:
                if a["user"].get("id") == me:
                    out["can_remove"] = a.get("status") == "creator" or bool(a.get("can_restrict_members"))
                bot.meet({"id": chat, "type": "group"}, a["user"], "admin")
        except (ApiError, OSError) as e:
            out["error"] = readable(e)
        teacher = int(self._cfg.get("teacher") or 0)
        out["members"] = [{**m, "id": str(m["id"]), "teacher": m["id"] == teacher} for m in self._engine.members(chat)]
        return out

    def remove_student(self, chat, user):
        """Remove a person from the Telegram group. They can come back by an invitation link."""
        chat, user, bot = int(chat), int(user), self._need_bot()
        who = next((m for m in self._engine.members(chat) if m["id"] == user), None)
        if not who or chat not in dict(self._engine.groups()):
            raise ValueError("Ученик не найден.")
        if who["status"] == "admin" or user == int(self._cfg.get("teacher") or 0):
            raise ValueError("Администратора группы убрать нельзя.")
        try:
            bot.api("banChatMember", chat_id=chat, user_id=user)
            bot.api("unbanChatMember", chat_id=chat, user_id=user, only_if_banned=True)     # removed, not blocked for ever
        except ApiError as e:
            raise ValueError("Telegram не разрешил: сделайте бота администратором группы с правом блокировать участников. " + readable(e)) from None
        self._engine.note_member(chat, user, who["name"], who.get("username", ""), "left")

    def drop_group(self, chat):
        """Disconnect a group: open tests are finished, results stay, the bot leaves the group."""
        chat = int(chat)
        if chat not in dict(self._engine.groups()):
            raise ValueError("Группа не подключена.")
        if self._bot and self._bot.status == "disk error":
            raise ValueError("Ответы учеников сейчас не сохраняются: проверьте место на диске и повторите позже.")
        self._engine.drop_group(chat)
        try:
            self._need_bot().api("leaveChat", chat_id=chat)
        except (ApiError, OSError, ValueError) as e:
            return {"left": False, "error": readable(e)}
        return {"left": True, "error": None}

    def messages(self):
        return [{"group": str(g), "text": t, "at": a} for g, t, a in self._engine.messages()]

    # ----- results -----
    def results(self, qid=None, chat=None):
        """One block per quiz and group; empty filters mean all."""
        out = []
        for q in self._engine.library():
            for p in q["posts"]:
                if (qid and int(qid) != q["id"]) or (chat and int(chat) != p["chat"]):
                    continue
                rows = self._engine.details(q["id"], p["chat"])
                done = [r for r in rows if r["done"]]
                _, hardest = self._engine.results(q["id"], p["chat"])
                out.append({"quiz": q["id"], "topic": q["topic"], "chat": str(p["chat"]), "group": p["title"], "open": p["open"],
                            "students": [{**r, "user": str(r["user"])} for r in rows], "finished": len(done),
                            "average": sum(r["score"] / r["questions"] for r in done) / len(done) if done else None,
                            "hardest": [{"share": a, "n": n, "question": t} for a, n, t in hardest[:3] if a < 1]})
        return out

    def _out(self, ext):
        d = self._dir / "reports"
        d.mkdir(exist_ok=True)
        return d / f"report-{time.strftime('%Y-%m-%d-%H%M%S')}.{ext}"

    def report(self, qid=None, chat=None):
        """A page to print or save as PDF, opened in the browser."""
        blocks = self.results(qid, chat)
        if not blocks:
            raise ValueError("Результатов пока нет.")
        path = self._out("html")
        path.write_text(report_html(blocks), "utf-8")
        webbrowser.open(path.as_uri())
        return str(path)

    def table(self, qid=None, chat=None, answers=False):
        """The results as a spreadsheet: one row per student, or one row per answer."""
        blocks = self.results(qid, chat)
        students = [(b, s) for b in blocks for s in b["students"]]
        if answers:
            return {"columns": ["Ученик", "Группа", "Тест", "Вопрос", "Ответ", "Верный ответ", "Балл"],
                    "rows": [[s["student"], b["group"], b["topic"], a["question"], a["chosen"] or "", a["correct"],
                              a["score"] if s["done"] else None] for b, s in students for a in s["answers"]]}
        width = max((len(s["answers"]) for _, s in students), default=0)
        return {"columns": ["Ученик", "Группа", "Тест", "Балл", "Из", "%", *(f"В{i + 1}" for i in range(width)), "Начал(а)", "Закончил(а)"],
                "rows": [[s["student"], b["group"], b["topic"], s["score"], s["questions"],
                          s["score"] / s["questions"] if s["done"] else None,
                          *([a["score"] if s["done"] else None for a in s["answers"]] + [None] * (width - len(s["answers"]))),
                          s["started"] or "", (s["finished"] or "да") if s["done"] else "в процессе"] for b, s in students]}

    def _ask_path(self, ext):
        """Where to save: the system dialog, or the reports folder when there is no window. None if cancelled."""
        if not self._window:
            return self._out(ext)
        import webview
        got = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"results-{time.strftime('%Y-%m-%d')}.{ext}")
        if not got:
            return None
        path = Path(got if isinstance(got, str) else got[0])
        return path if path.suffix.lower() == "." + ext else path.with_name(path.name + "." + ext)

    def export(self, kind, columns, rows):
        """Write the table exactly as shown (same rows, same order): xlsx, txt, or a page to print."""
        if not rows:
            raise ValueError("В таблице нет строк.")
        if kind == "print":
            path = self._out("html")
            path.write_text(print_html(columns, rows), "utf-8")
            webbrowser.open(path.as_uri())
            return str(path)
        path = self._ask_path({"xlsx": "xlsx", "txt": "txt"}[kind])
        if not path:
            return ""
        try:
            if kind == "xlsx":
                write_xlsx(path, columns, rows)
            else:
                path.write_text(as_text(columns, rows), "utf-8-sig")    # the mark lets Windows Notepad read Russian
        except PermissionError:
            raise ValueError("Не удалось записать файл. Возможно, он открыт в Excel.") from None
        return str(path)


def shown(column, x):
    return "" if x is None else " ".join(str(x).split()) if not isinstance(x, (int, float)) else percent(x) if column == "%" else ru(x)


def as_text(columns, rows):
    cells = [columns] + [[shown(c, x) for c, x in zip(columns, r)] for r in rows]
    width = [max(len(r[i]) for r in cells) for i in range(len(columns))]
    lines = ["  ".join(x.ljust(w) for x, w in zip(r, width)).rstrip() for r in cells]
    return "\n".join([lines[0], "  ".join("-" * w for w in width), *lines[1:]]) + "\n"


def write_xlsx(path, columns, rows):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "Результаты"
    for i, row in enumerate([columns, *rows], 1):
        for j, x in enumerate(row, 1):
            cell = sheet.cell(i, j)
            if isinstance(x, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", x)
                cell.data_type = "s"            # a name such as "=cmd()" stays text, never a formula
            else:
                cell.value = x
            if i == 1:
                cell.font = Font(bold=True)
            elif columns[j - 1] == "%":
                cell.number_format = "0%"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for j, c in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(j)].width = min(45, max(len(shown(c, r[j - 1])) for r in [columns, *rows]) + 3)
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    book.save(path)


def print_html(columns, rows):
    line = lambda tag, r: "<tr>" + "".join(f"<{tag}>{html.escape(x)}" for x in r)
    body = "".join(line("td", [shown(c, x) for c, x in zip(columns, r)]) for r in rows)
    return f"""<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><title>Результаты</title><style>
@page{{size:landscape;margin:12mm}}body{{font:13px/1.4 system-ui,sans-serif;color:#111;background:#fff;margin:20px}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #999;padding:5px 7px;text-align:left;vertical-align:top}}tr{{break-inside:avoid}}
button{{font:inherit;padding:9px 16px}}@media print{{button{{display:none}}}}</style><button onclick="print()">Печать</button>
<h1>Результаты</h1><p>{time.strftime('%d.%m.%Y %H:%M')}</p><table><thead>{line("th", columns)}</thead>{body}</table>
<script>onload=()=>print()</script></html>"""


def ru(x):
    return "" if x is None else num(x).replace(".", ",")


def report_html(blocks):
    e = lambda x: html.escape(str(x if x is not None else "нет ответа"))
    out = []
    for b in blocks:
        rows = "".join(f"<tr><td>{e(s['student'])}<td>" + (f"{ru(s['score'])} из {s['questions']}<td>{percent(s['score'] / s['questions'])}" if s["done"]
                       else "не закончил(а)<td>") + f"<td>{e(s['finished'] or '')}" for s in b["students"])
        wrong = ""
        for s in b["students"]:
            bad = [a for a in s["answers"] if s["done"] and a["score"] < 1]
            if bad:
                wrong += f"<h3>{e(s['student'])}</h3><ul>" + "".join(
                    f"<li>{e(a['question'])}<br>Ответ: {e(a['chosen'])}. Верно: <b>{e(a['correct'])}</b>" for a in bad) + "</ul>"
        hard = "".join(f"<li>{e(h['question'])}: {percent(h['share'])} верно, ответов: {h['n']}" for h in b["hardest"])
        avg = "нет" if b["average"] is None else percent(b['average'])
        out.append(f"<section><h2>{e(b['topic'])}: {e(b['group'])}</h2><p>Начали: {len(b['students'])}. Закончили: {b['finished']}. "
                   f"Средний результат: <b>{avg}</b>. Тест {'открыт' if b['open'] else 'завершён'}.</p>"
                   + (f"<table><tr><th>Ученик<th>Балл<th>%<th>Когда закончил(а)</tr>{rows}</table>" if rows else "")
                   + (f"<h3>Самые трудные вопросы</h3><ul>{hard}</ul>" if hard else "")
                   + (f"<h2 class=s>Ошибки</h2>{wrong}" if wrong else "") + "</section>")
    return f"""<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><title>Отчёт по тестам</title><style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:800px;margin:32px auto;padding:0 20px;color:#111;background:#fff}}
table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:7px 8px;border-bottom:1px solid #bbb}}
section+section{{break-before:page;margin-top:48px}}h2.s{{font-size:19px}}h3{{margin-bottom:4px}}li{{margin-bottom:6px;break-inside:avoid}}
button{{font:inherit;padding:10px 18px}}@media print{{button{{display:none}}}}</style>
<button onclick="print()">Печать или сохранить в PDF</button><h1>Отчёт по тестам</h1><p>Составлен {time.strftime('%d.%m.%Y %H:%M')}.
Кто не нажал Start, в отчёт не попадает.</p>{''.join(out)}</html>"""


def self_test():
    """Run by the build, the installers and the updater before this version replaces another one."""
    import certifi, openpyxl, webview
    if sys.platform == "win32":
        import clr                      # the Windows window needs it
    e = Engine(":memory:")
    q = e.create("t", [{"kind": "single", "question": "Q", "correct": ["a"], "wrong": ["b", "c"], "explanation": "", "flag": None}], 1)
    e.publish(q, 1)
    assert e.start(q, 1, "x", 1) and all((HERE / f).exists() for f in ("ui.html", "help.html")) and read_library(HERE / "library")


def window_test(folder):
    """Open the real window, hidden, on a copy of the data, and walk through its pages. No bot is started."""
    import webview
    api, result = Api(folder, start=False), []
    window = webview.create_window("AnnaTeach test", str(HERE / "ui.html"), js_api=api, hidden=True)

    def look():
        try:
            for page, title in (("send", "Отправить тест"), ("ques", "Библиотека вопросов"), ("lib", "Тесты"), ("res", "Результаты"), ("grp", "Группы"), ("help", "Помощь")):
                for _ in range(80):     # the title appears only after the page got its data; click again if startup got in between
                    seen = window.evaluate_js("(document.querySelector('#main h2')||{}).textContent||''")
                    if seen == title:
                        break
                    window.evaluate_js(f"if(document.querySelector('[data-v={page}]').getAttribute('aria-current')!=='page')"
                                       f"document.querySelector('[data-v={page}]').click()")
                    time.sleep(.25)
                else:
                    raise RuntimeError(f"page {page} did not open; on screen: {seen!r}, "
                                       + str(window.evaluate_js("document.querySelector('#note').textContent")))
            result.append("ok")
        except Exception as e:
            print("window test:", repr(e))
        finally:
            window.destroy()
    window.events.loaded += lambda: threading.Thread(target=look, daemon=True).start()
    webview.start()
    assert result == ["ok"]


def main(args):
    if "--self-test" in args:
        return self_test()
    if "--trial" in args:               # used by the installers before they replace anything
        self_test()
        with tempfile.TemporaryDirectory(prefix="annateach-", ignore_cleanup_errors=True) as temp:
            if (data_dir() / "quiz.db").exists():
                db = sqlite3.connect(data_dir() / "quiz.db", timeout=15)
                shutil.copy(updater.backup(db, data_dir() / "backups"), Path(temp) / "quiz.db")
                db.close()
            return window_test(temp)
    if "--window-test" in args:         # ANNATEACH_DATA must point to a temporary folder
        return window_test(Path(os.environ["ANNATEACH_DATA"]))
    folder = data_dir()
    if FROZEN:
        sys.stdout = sys.stderr = open(folder / "app.log", "a", encoding="utf-8", buffering=1)
    import webview
    lock = only_one(folder)
    if not lock:
        if args:
            raise RuntimeError("AnnaTeach is already running")
        webview.create_window("AnnaTeach", html="<body style='font:18px system-ui;padding:30px'>AnnaTeach уже открыт. "
                              "Найдите его окно, а это закройте.", width=460, height=180)
        return webview.start()
    if "--update" in args:              # without a window; used to check releases
        updater.update(Engine(str(folder / "quiz.db")).db, folder, force="--force" in args,
                       start=not os.environ.get("ANNATEACH_NO_START"))
        return
    api = Api(folder)
    api._window = webview.create_window("AnnaTeach", str(HERE / "ui.html"), js_api=api, width=1120, height=780, min_size=(760, 560))
    webview.start()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        if not sys.argv[1:]:
            raise
        import traceback                # a windowed app must not open an error dialog in the installer
        if sys.stderr:
            traceback.print_exc()
        sys.exit(1)
