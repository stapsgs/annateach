"""Write docs/index.html (the public installation page) from the app's own help: python tools/make_docs.py"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = "https://raw.githubusercontent.com/stapsgs/annateach/main"
PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>Установка AnnaTeach</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:light dark;--bg:light-dark(#fff,#13212b);--sky:light-dark(#a9dcf5,#0d3650);--ink:light-dark(#10222e,#eaf3f8);--soft:light-dark(#eef7fb,#1b2d39);--line:light-dark(#cfe0e9,#2c4252);--btn:light-dark(#0b5f8a,#8fd3f5);--on:light-dark(#fff,#08202e)}
*{box-sizing:border-box;min-width:0}body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 system-ui,"Segoe UI",sans-serif}
header,main{padding:clamp(28px,5vw,56px) max(5vw,16px)}header{background:var(--sky)}header>div,main>div{max-width:820px;margin:auto}
h1{font-size:clamp(32px,5vw,48px);line-height:1.1;margin:0 0 14px}h2{font-size:30px;margin:0 0 14px}h3{font-size:21px;margin:34px 0 8px}p{margin:0 0 12px}li{margin-bottom:7px}
code{font:.9em ui-monospace,Menlo,Consolas,monospace;background:var(--soft);padding:2px 6px;border-radius:6px;overflow-wrap:anywhere}
.cmd{background:var(--soft);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0}.cmd code{display:block;background:none;padding:0 0 12px;font-size:15px}
button{font:600 16px system-ui,"Segoe UI",sans-serif;border:0;border-radius:9px;min-height:44px;padding:0 18px;background:var(--btn);color:var(--on);cursor:pointer}a{color:var(--btn)}dt{font-weight:600}dd{margin:0 0 12px}:focus-visible{outline:3px solid var(--btn);outline-offset:2px}
</style></head><body>
<header><div><h1>AnnaTeach: тесты для учеников в Telegram</h1><p>Программа для учителя, для Mac и Windows. Каждый ученик получает свой набор вопросов прямо в группе, а ответы проверяются сами. Установка занимает пару минут и делается одной командой.</p><p><a href="#mac">Mac</a> · <a href="#windows">Windows</a> · <a href="#start">Первые шаги</a> · <a href="https://github.com/stapsgs/annateach/releases">Все версии</a></p></div></header>
<main><div>
<h2 id="mac">Установка на Mac</h2>
<ol><li>Нажмите Cmd+пробел, введите <b>Терминал</b> (или Terminal) и нажмите Enter.</li><li>Скопируйте команду, вставьте её в окно (Cmd+V) и нажмите Enter:</li></ol>
<div class="cmd"><code>curl -fsSL @@RAW@@/install.sh | bash</code><button>Скопировать</button></div>
<p>Приложение откроется само. Потом ищите его в папке «Программы».</p>
<h2 id="windows" style="margin-top:44px">Установка на Windows</h2>
<ol><li>Нажмите кнопку «Пуск», введите <b>PowerShell</b> и нажмите Enter. Права администратора не нужны.</li><li>Скопируйте команду, вставьте её в окно (правая кнопка мыши) и нажмите Enter:</li></ol>
<div class="cmd"><code>irm @@RAW@@/install.ps1 | iex</code><button>Скопировать</button></div>
<p>Приложение откроется само, а на рабочем столе появится значок AnnaTeach. Если окно пустое, установите бесплатный компонент <a href="https://developer.microsoft.com/microsoft-edge/webview2/">Microsoft WebView2</a>; в Windows 11 он уже есть.</p>
<p>Программа не подписана платным сертификатом, поэтому антивирус может предупредить о ней. Команда скачивает её с GitHub и сверяет контрольную сумму файла.</p>
<h2 id="start" style="margin-top:44px">Первые шаги</h2><p>Эта же инструкция есть в приложении, в разделе «Помощь».</p>
@@HELP@@
</div></main>
<script>document.querySelectorAll('.cmd button').forEach(b=>b.onclick=async()=>{const c=b.previousElementSibling;try{await navigator.clipboard.writeText(c.textContent);b.textContent='Скопировано'}catch{getSelection().selectAllChildren(c);b.textContent='Выделено, скопируйте'}setTimeout(()=>b.textContent='Скопировать',2500)})</script>
</body></html>
"""


def page():
    return PAGE.replace("@@RAW@@", RAW).replace("@@HELP@@", (ROOT / "src" / "help.html").read_text("utf-8"))


if __name__ == "__main__":
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(page(), "utf-8", newline="\n")
