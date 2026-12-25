"""Check the standard library: python tools/check_library.py [topic numbers]. Every topic: 50 single and 50 multiple."""
import re, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from engine import norm, problem_with, read_task

folder = Path(__file__).resolve().parent.parent / "src" / "library"
topics = [line.split(" | ") for line in (folder / "topics.txt").read_text("utf-8").splitlines()]
seen, bad = {}, 0
if [t[0] for t in topics] != [f"{n:02}" for n in range(1, 51)]:
    sys.exit("topics.txt must list the topics 01 to 50")
if [line.split(" | ")[0] for line in (folder / "keywords.txt").read_text("utf-8").splitlines()] != [t[0] for t in topics]:
    sys.exit("keywords.txt must have one line for every topic")
for number, level, title in topics:
    path, chosen, problems = folder / f"{number}.txt", not sys.argv[1:] or number in sys.argv[1:], []
    if not path.exists():
        if chosen:
            print(f"{number} missing")
            bad += 1
        continue
    kinds, shapes = Counter(), Counter()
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
        kinds[q["kind"]] += 1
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
    if (kinds["single"], kinds["multi"]) != (50, 50):
        problems.append(f"has {kinds['single']} single and {kinds['multi']} multiple, needs 50 and 50")
    problems += [f"{k} questions start with '{s}'" for s, k in shapes.items() if k > 12]
    if chosen:
        bad += len(problems)
        print(number, title, "OK" if not problems else "\n   " + "\n   ".join(problems))
print("problems:", bad)
sys.exit(bool(bad))
