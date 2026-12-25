# AnnaTeach

Программа для учителя (Mac и Windows): тесты в группе Telegram, где у каждого ученика свой набор вопросов. Вопросы, результаты и ключи хранятся только на компьютере учителя.

**[Инструкция по установке и первые шаги](https://stapsgs.github.io/annateach/)**

Установка и обновление одной командой:

- Mac, в Терминале: `curl -fsSL https://raw.githubusercontent.com/stapsgs/annateach/main/install.sh | bash`
- Windows, в PowerShell: `irm https://raw.githubusercontent.com/stapsgs/annateach/main/install.ps1 | iex`

В самом приложении для обновления есть кнопка.

## Для разработчика

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python src/app.py                                  # запуск
cd src && ../.venv/bin/python -m unittest                    # проверки
.venv/bin/python tools/build.py                              # сборка для этого компьютера
```

Новая версия: опишите её в начале `CHANGELOG.md` и выполните `./release.sh X.Y.Z`. GitHub сам соберёт и проверит версии для Mac и Windows и опубликует их, только если всё прошло успешно. Устройство бота описано в `CONCEPT.md`.

Стандартная библиотека: `src/library` (77 тем; в темах 01–50 по 50 вопросов с одним и с несколькими ответами, в остальных по 100). Слова для поиска тем: `src/library/keywords.txt`. После правок запустите `python tools/check_library.py`. Список тем составлен по оглавлениям открытых учебников: An English Grammar (Project Gutenberg), English in Use и English as an Additional Language (Wikibooks), The Grand Grammar Guide (LibreTexts). Сами вопросы написаны с помощью ИИ специально для AnnaTeach и проверены вторым проходом без ключа.
