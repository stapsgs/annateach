"""Find topics by a few typed words: English or Russian, with typos or the wrong keyboard layout."""
import re

EN, RU = "`qwertyuiop[]asdfghjkl;'zxcvbnm,.", "ёйцукенгшщзхъфывапролджэячсмитьбю"
TO_RU, TO_EN = str.maketrans(EN, RU), str.maketrans(RU, EN)
SKIP = {"a", "the", "or", "and", "и", "или", "на", "по", "в", "с", "тест", "тема", "тему", "урок", "test", "quiz"}


def words(text):
    return re.findall(r"[^\W_]+", re.sub("['’`]", "", text.lower().replace("ё", "е")))


def one_slip(a, b):
    """One letter added, missing, changed, or two neighbours swapped."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


def closeness(typed, word):
    """3 the same word, 2 its beginning, 1 another ending in Russian or one slip, 0 different."""
    if typed == word:
        return 3
    if word.startswith(typed) and (len(typed) > 1 or typed.isdigit()):
        return 2
    if len(typed) < 4 or len(word) < 4:
        return 0
    same = next((i for i, (x, y) in enumerate(zip(typed, word)) if x != y), min(len(typed), len(word)))
    if re.search("[а-я]", typed) and same >= max(4, .6 * max(len(typed), len(word))):
        return 1.5
    return int(one_slip(typed, word) or (len(typed) > 4 and one_slip(typed, word[:len(typed)])))


def split_count(text):
    """'present perfect 5' -> ('present perfect', 5)."""
    m = re.fullmatch(r"(.*\S)\s+(\d{1,2})\s*", text)
    return (m[1], int(m[2])) if m and int(m[2]) else (text.strip(), None)


def find(topics, text):
    """topics: [{topic, level, keywords, body}], where body is the set of words of its questions. Best first."""
    def rank(typed, in_questions):
        out = []
        for n, t in enumerate(topics):
            title, keys, total = words(t["topic"]), words(t["keywords"]), 0
            for w in typed:
                score = max([4 * closeness(w, x) for x in title] + [3 * closeness(w, x) for x in keys]
                            + [12 * (w == t["level"].lower())], default=0)
                if not score and in_questions:
                    score = int(w in t["body"] or (len(w) > 3 and any(x.startswith(w) for x in t["body"])))
                if not score:
                    break
                total += score
            else:
                phrase = " ".join(typed)
                total += 6 * " ".join(title).startswith(phrase) + 3 * (phrase in " ".join(title)) + 2 * (phrase in " ".join(keys))
                out.append((-total, len(title), n))
        return [topics[n] for *_, n in sorted(out)]
    low = text.lower()
    variants = [[w for w in words(v) if w not in SKIP] or words(v) for v in (low, low.translate(TO_RU), low.translate(TO_EN))]
    for in_questions in (False, True):          # words inside the questions count only if no title or keyword fits
        for typed in variants:
            if typed and (found := rank(typed, in_questions)):
                return found
    return []
