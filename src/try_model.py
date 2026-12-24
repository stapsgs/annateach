"""Real run against the local model: python3 try_model.py "topic and level" [language]"""
import sys, time
from bot import Bot
from engine import CURRENT, Engine, generate, self_check

topic = sys.argv[1]
t = time.time()
pool, rejected = generate(topic, 6, 4, language=sys.argv[2] if len(sys.argv) > 2 else "English")
t1 = time.time()
self_check(pool)
e = Engine()
print(Bot(None, e, 0).preview(e.create(topic, pool, 5)))
print(f"\n{CURRENT["model"]}: generated {len(pool)}/10 in {t1 - t:.0f}s, self-check {time.time() - t1:.0f}s, "
      f"flagged {sum(bool(q['flag']) for q in pool)}, rejected {[w for w, _ in rejected]}")
