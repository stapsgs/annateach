"""Check the standard library: python tools/check_library.py [topic numbers]. Topics 01-50: 50 single and 50 multiple; later topics: 100 and 100. Harder tasks (| @B2, @C1, @C2) come after them, as many single as multiple at each level."""
import re, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from engine import norm, problem_with, read_task

folder = Path(__file__).resolve().parent.parent / "src" / "library"
topics = [line.split(" | ") for line in (folder / "topics.txt").read_text("utf-8").splitlines()]
seen, bad = {}, 0
if len(topics) < 77 or [t[0] for t in topics] != [f"{n:02}" for n in range(1, len(topics) + 1)]:
    sys.exit("topics.txt must list at least 77 topics, numbered in order")
if {t[1] for t in topics} - {"A1", "A2", "B1", "B2", "C1", "C2"} or len({t[2] for t in topics}) != len(topics):
    sys.exit("topics.txt: unknown level or repeated title")
if [line.split(" | ")[0] for line in (folder / "keywords.txt").read_text("utf-8").splitlines()] != [t[0] for t in topics]:
    sys.exit("keywords.txt must have one line for every topic")
for number, level, title in topics:
    path, chosen, problems = folder / f"{number}.txt", not sys.argv[1:] or number in sys.argv[1:], []
    if not path.exists():
        if chosen:
            print(f"{number} missing")
            bad += 1
        continue
    kinds, shapes, hard = Counter(), Counter(), False
    for n, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        try:
            q = read_task(line)
        except ValueError as e:
            problems.append(f"line {n}: {e}")
            continue
        why = problem_with(q, set())
        key = norm(q["question"])
        if key in seen:
            why = f"same question as {seen[key]}"
        seen.setdefault(key, f"{number} line {n}")
        c, w = len(q["correct"]), len(q["wrong"])
        kinds[q["level"], q["kind"]] += 1
        if q["level"] and "ABC".index(q["level"][0]) * 2 + int(q["level"][1]) <= "ABC".index(level[0]) * 2 + int(level[1]) and q["level"] != level:
            why = why or f"level {q['level']} is below the topic's level"
        if hard and not q["level"]:
            why = why or "a task without a level after the harder tasks"
        hard = hard or bool(q["level"])
        shapes[" ".join(q["question"].split()[:4]).lower()] += 1
        if q["kind"] == "single" and w != 3:
            why = why or "single needs 1 right and 3 wrong"
        if q["kind"] == "multi" and not (2 <= c <= 3 and 2 <= w <= 3):
            why = why or "multiple needs 2-3 right and 2-3 wrong"
        if not q["explanation"]:
            why = why or "no explanation"
        if re.search(r"all of the above|none of the above|both a and b", line, re.I):
            why = why or "refers to other options"
        if len(q["question"]) > 220 or any(len(o) > 90 for o in q["correct"] + q["wrong"]):
            why = why or "too long for a phone"
        if why:
            problems.append(f"line {n}: {why}: {q['question'][:70]}")
    need = 50 if int(number) <= 50 else 100
    if (kinds["", "single"], kinds["", "multi"]) != (need, need):
        problems.append(f"has {kinds['', 'single']} single and {kinds['', 'multi']} multiple, needs {need} and {need}")
    problems += [f"{lv}: {kinds[lv, 'single']} single and {kinds[lv, 'multi']} multiple, must be equal" for lv in ("B2", "C1", "C2") if kinds[lv, "single"] != kinds[lv, "multi"]]
    problems += [f"{k} questions start with '{s}'" for s, k in shapes.items() if k > 20]
    if chosen:
        bad += len(problems)
        print(number, title, "OK" if not problems else "\n   " + "\n   ".join(problems))
print("problems:", bad)
sys.exit(bool(bad))
