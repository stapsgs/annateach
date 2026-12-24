# Telegram Teaching Engine: concept

## Goal

A teacher types a topic. A local AI model on the teacher's computer writes a pool of questions. The teacher
reviews them, chooses one of their groups, and the bot posts **one message** there. Each student presses **Start** and gets their own
set of questions, visible only to them. Answers are checked automatically, and the teacher gets a results table.

## How one message gives everyone different questions

Telegram shows the same group message to everybody, and a native quiz poll is also the same for all.
The solution is **ephemeral messages** (Bot API 10.2, July 2026): when a student presses a button, the bot
can reply inside the group with a message only that student sees, then edit it in place.

```
Group:            📝 Photosynthesis, 5 questions      [ Start ]      <- the only public message
                        |                  |
Anna sees:        Question 1 of 5       Boris sees:   Question 1 of 5
                  select ONE                          select ALL correct
                  A. … B. … C. … D. …                 A. … B. … C. … D. …
                  [🔘 A] [B] [C] [D]                  [☑️ A] [⬜ B] [☑️ C] [⬜ D]
                  [Next ›]                            [Next ›]
```

| Option | Different questions? | Multi-select? | Verdict |
|---|---|---|---|
| **Ephemeral message + buttons** | yes | yes | **Chosen**: the student never leaves the group |
| Private chat with the bot, via a link button | yes | yes | Fallback if ephemeral messages prove unreliable |
| Native quiz poll | no, same for all | yes (since API 9.6) | Good only for a common test |
| Mini App (web page in Telegram) | yes | yes | Best interface, but needs public HTTPS hosting; later |

## Architecture

```
Teacher's computer                                        Telegram
┌───────────────────────────────────────────┐
│ Ollama (local AI) ── engine.py ── bot.py  │ ── long polling ──> Bot API <── students' phones
│                          │                │
│                       quiz.db (SQLite)    │
└───────────────────────────────────────────┘
```

- No server, public address or open port is needed: the bot calls out to Telegram.
- AI runs only while a test is being created. Answering and checking use no AI, so they are instant and repeatable.
- Prompts and the question pool stay on the computer. Questions shown and buttons pressed pass through Telegram.

## Flow

1. **Create**: teacher, in private chat: `/new Photosynthesis, grade 7`.
2. **Generate**: the AI writes a pool (default 6 single + 4 multi) in batches. It returns *correct* and *wrong*
   answers as separate lists, so it never has to number the key; the program shuffles them.
3. **Validate**: the program rejects duplicates, a wrong number of correct answers, and texts that are too long.
4. **Self-check**: the AI answers each question without the key. Disagreement is marked ⚠️.
5. **Review**: the teacher reads the draft, removes bad questions with `/drop 1 4`. **This step is required.**
6. **Publish**: `/publish 1` in the private chat. The bot shows the teacher's groups as buttons; one tap sends the test.
7. **Answer**: each student gets a random set with the same single/multi mix and shuffled options. Answers can be
   changed until **Submit**. Every tap is saved; pressing Start again resumes.
8. **Result**: the student sees the score and corrections. The teacher uses `/results 1`
   (a table per group), and `/close 1` to finish the test in a chosen group.

## Several groups

```
Teacher:  /publish 1
Bot:      Send test #1 to which group?
          [ 7A Biology ]
          [ 7B Biology ]
          [ Evening course ]
```

- **Connecting**: the teacher adds the bot to a group and it appears in the list. If someone else added it, or it was
  there already, the teacher writes `/connect` in the group. Telegram gives bots no way to list their groups, so the
  bot remembers them. Groups connected by strangers are ignored.
- **Same test, many groups**: repeat `/publish 1` and choose another group. Each group is opened, finished and
  reported separately, so 7A can finish on Monday while 7B is still answering.
- **A student in two groups** gets one attempt per test, counted in the group where they started.
- Only the teacher's account can use the group buttons and commands.

## Scoring

- Single: 1 or 0.
- Multi: `max(0, right / C − wrong × max(1/C, 1/W))`, where C and W are the numbers of correct and wrong options. Each wrong pick cancels at least one right pick, and ticking everything gives 0.
- Variants differ, so difficulty differs a little. The report lists the hardest questions to expose bad ones.

## Limits and risks

| Risk | Handling |
|---|---|
| **Computer asleep or offline** | The bot must reply to a tap within 15 s, so tests work only while it is on. Answers already given are safe. For homework over several days, move bot.py and quiz.db to a small server; the AI can stay local. |
| **AI writes a wrong key** | Self-check plus teacher review. Self-check can miss errors, as the same model makes both. |
| Ephemeral message not delivered or lost | Telegram does not guarantee delivery; Start opens it again from the saved state. |
| Old Telegram app | Must be tried on students' phones before relying on it. |
| Cheating | Different sets and shuffled options; copying is restricted, but a photo is always possible. Students who finish early see the correct answers to their own set. Use a pool of at least 3× the set size (the prototype's default is 2×: 10 questions, 5 each). |
| Many students at once | Telegram's documented limits are about 30 messages/s overall and 20/min per group. Whether ephemeral replies count toward the group limit is **not documented**: test with a full class. |
| Student data | Names, Telegram IDs and answers are stored in quiz.db. Tell students, and delete it when not needed. |

## What was tested

**Program logic: 11 automated tests pass**, against a simulated Telegram. They cover: 30 students from one post get
30 different sets; choosing a group; two groups running independently; the key is hidden until Submit; answers lock
after it; resuming; scoring; rejecting malformed AI output; students cannot use teacher functions.

**Local AI: real run** of `qwen2.5:7b` in Ollama on an M4 Pro, 24 GB, 22 Dec 2026. One run per topic, 10 questions each:

| Topic | Time (generate + self-check) | Malformed, discarded | Flagged ⚠️ | Quality on manual reading |
|---|---|---|---|---|
| Photosynthesis, grade 7 | 58 + 6 s | 5 | 2 | Single: correct, but two were near-duplicates. Multi: 1 of 4 had a wrong key (Calvin cycle without CO₂); it was flagged. |
| Present Perfect vs Past Simple, B1 | 30 + 7 s | 2 | 6 | Single: keys correct, 2 false alarms. Multi: **all 4 unusable** (e.g. "has read … yesterday" marked correct); all were flagged. |

Conclusions:

- Single-select questions are usable after a quick review.
- Multi-select is this model's weak side, and for grammar it failed. Try a larger model or a more specific topic.
- The self-check caught every clearly wrong key here, at the cost of false alarms. Two topics are too few to rely on it.
- Reworded duplicates are not detected; the teacher removes them.

**Not tested: real Telegram.** That needs a bot token. Ephemeral messages were built from the official
documentation but have not been seen working on a phone.

## Try it

```bash
cd src
python3 -m unittest                                # logic, no network
python3 try_model.py "Photosynthesis, grade 7"     # local AI only
BOT_TOKEN=... TEACHER_ID=... python3 bot.py        # real bot
```

For the real bot: create it with @BotFather, add it to the group, get your numeric ID (e.g. from @userinfobot),
and press Start in the bot's private chat. Optional variables: `QUIZ_MODEL`, `QUIZ_LANGUAGE`.

## Next steps

1. Pilot with a real bot and 2-3 phones: checks ephemeral messages and the group limit.
2. Compare a few models on the teacher's own subject, counting wrong keys.
3. Then add: deadline, editing a question, generation from the teacher's own text, CSV export, reuse of old questions.
