"""Updates from GitHub Releases: find, download, verify, try out, then replace the app after it closes."""
import hashlib, json, os, platform, re, shutil, sqlite3, subprocess, sys, tempfile, time, urllib.request, zipfile
from pathlib import Path
from version import VERSION

REPO = "stapsgs/annateach"
WINDOWS = sys.platform == "win32"
ASSET = "AnnaTeach-windows.zip" if WINDOWS else f"AnnaTeach-mac-{'arm64' if platform.machine() == 'arm64' else 'intel'}.zip"


TEST = os.environ.get("ANNATEACH_TEST_RELEASE", "")         # release checks on GitHub, before publishing: this computer only
if not re.fullmatch(r"http://127\.0\.0\.1:\d+", TEST):
    TEST = ""


class UpdateError(Exception):
    pass


def fetch(url, timeout=30):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "AnnaTeach-updater"}), timeout=timeout)


def number(version):
    return tuple(int(x) for x in re.findall(r"\d+", version)[:3])


def latest():
    """The newest published version, with the files for this computer."""
    with fetch(f"{TEST}/latest.json" if TEST else f"https://api.github.com/repos/{REPO}/releases/latest") as r:
        rel = json.load(r)
    files = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
    prefix = f"{TEST}/" if TEST else f"https://github.com/{REPO}/releases/download/"
    if not all(files.get(n, "").startswith(prefix) for n in (ASSET, "SHA256SUMS.txt")):
        raise UpdateError("Для этого компьютера в новой версии нет файла.")
    version = rel["tag_name"].lstrip("v")
    return {"version": version, "notes": rel.get("body") or "", "newer": number(version) > number(VERSION),
            "url": files[ASSET], "sums": files["SHA256SUMS.txt"]}


def download(info, folder, progress=lambda done, total: None):
    """Fetch the archive and compare it with the published checksum."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    with fetch(info["sums"]) as r:
        sums = dict(reversed(line.split()) for line in r.read().decode().splitlines() if line.strip())
    path, digest, done = folder / ASSET, hashlib.sha256(), 0
    with fetch(info["url"], 60) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 18):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            progress(done, total)
    if digest.hexdigest() != sums.get(ASSET):
        raise UpdateError("Файл скачался с ошибкой. Попробуйте ещё раз.")
    return path


def unpack(archive):
    out = archive.parent / "new"
    if WINDOWS:
        with zipfile.ZipFile(archive) as z:
            z.extractall(out)
        return out / "AnnaTeach"
    subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, out], check=True)      # keeps links and the signature
    return out / "AnnaTeach.app"


def program(app):
    return app / "AnnaTeach.exe" if WINDOWS else app / "Contents" / "MacOS" / "AnnaTeach"


def clean_env():
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}     # the child is a new app, not a part of this one


def try_out(app, database=None):
    """Run the new version here, with its real window (hidden) and a copy of the teacher's database, before trusting it."""
    folder = Path(tempfile.mkdtemp(prefix="annateach-test-"))
    try:
        if database:
            shutil.copy(database, folder / "quiz.db")
        env = {**clean_env(), "ANNATEACH_DATA": str(folder)}
        ok = all(subprocess.run([program(app), test], timeout=120, env=env, capture_output=True).returncode == 0
                 for test in ("--self-test", "--window-test"))
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if not ok:
        raise UpdateError("Новая версия не запускается на этом компьютере. Осталась прежняя.")


def installed_app():
    """The folder (Windows) or bundle (Mac) this program runs from."""
    exe = Path(sys.executable).resolve()
    app = exe.parent if WINDOWS else exe.parents[2]
    if not getattr(sys, "frozen", False):
        raise UpdateError("Приложение запущено из исходного кода. Обновите его командой git pull.")
    if "previous" in app.name.lower() or app.parent.name in ("previous", "previous.noindex"):
        raise UpdateError("Это сохранённая прежняя версия. Установите новую командой из раздела «Помощь», данные сохранятся.")
    if "AppTranslocation" in str(app) or not os.access(app.parent, os.W_OK) or not os.access(app, os.W_OK):
        raise UpdateError("Нет прав на замену приложения. Установите его командой из раздела «Помощь», данные сохранятся.")
    return app


def backup(db, folder, keep=5):
    """Copy the database safely while it is in use; the newest copies are kept."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"quiz-{time.strftime('%Y%m%d-%H%M%S')}-v{VERSION}.db"
    copy = sqlite3.connect(target)
    try:
        db.backup(copy)
    except sqlite3.Error:       # a failed copy must not stay and push out the good ones
        copy.close()
        target.unlink(missing_ok=True)
        raise
    copy.close()
    for old in sorted(folder.glob("quiz-*.db"))[:-keep]:
        old.unlink()
    return target


MAC = r'''
[ "$2" = "$4" ] && exit 1
i=0; while kill -0 "$1" 2>/dev/null; do i=$((i+1)); [ $i -gt 240 ] && exit 1; sleep 0.25; done
rm -rf "$4"
if mv "$2" "$4"; then mv "$3" "$2" || { rm -rf "$2"; mv "$4" "$2"; }; fi
[ "$5" = 1 ] && open "$2"
'''
WIN = r'''param([int]$ProcId, [string]$Old, [string]$New, [string]$Previous, [int]$Start)
Wait-Process -Id $ProcId -Timeout 60 -ErrorAction SilentlyContinue
if (Get-Process -Id $ProcId -ErrorAction SilentlyContinue) { exit 1 }
$moved = $false
for ($i = 0; $i -lt 40 -and -not $moved; $i++) {
  try {
    if (Test-Path -LiteralPath $Previous) { Remove-Item -LiteralPath $Previous -Recurse -Force -ErrorAction Stop }
    Move-Item -LiteralPath $Old -Destination $Previous -ErrorAction Stop
    $moved = $true
  } catch { Start-Sleep -Milliseconds 500 }
}
if ($moved) {
  try { Copy-Item -LiteralPath $New -Destination $Old -Recurse -ErrorAction Stop; Remove-Item -LiteralPath $New -Recurse -Force -ErrorAction SilentlyContinue }
  catch {
    if (Test-Path -LiteralPath $Old) { Remove-Item -LiteralPath $Old -Recurse -Force }
    Move-Item -LiteralPath $Previous -Destination $Old
  }
}
if ($Start) { Start-Process -FilePath (Join-Path $Old 'AnnaTeach.exe') }
'''


def replace_after_exit(app, new, data, pid, start=True):
    """A small helper outlives this process, swaps the apps and starts the new one. The old one is kept in `previous.noindex` (Windows: beside the app)."""
    # Windows cannot move folders between disks, so there the old version stays beside the new one
    previous = app.with_name(app.name + ".previous") if WINDOWS else data / "previous.noindex" / app.name
    if not WINDOWS and (data / "previous").is_dir() and not previous.parent.exists():
        (data / "previous").rename(previous.parent)      # .noindex keeps the old version out of Spotlight, so no second AnnaTeach is offered
    previous.parent.mkdir(parents=True, exist_ok=True)
    args = [str(pid), str(app), str(new), str(previous), "1" if start else "0"]
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": clean_env(), "cwd": str(data)}
    if WINDOWS:
        script = data / "updates" / "replace.ps1"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(WIN, "utf-8-sig")
        return subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
                                creationflags=subprocess.CREATE_NO_WINDOW, **quiet)
    return subprocess.Popen(["/bin/sh", "-c", MAC, "replace", *args], start_new_session=True, **quiet)


def update(db, data, progress=lambda step, done=0, total=0: None, force=False, start=True):
    """Everything up to the moment the app must close. Nothing is replaced before all checks pass."""
    app, info = installed_app(), latest()
    if not info["newer"] and not force:
        raise UpdateError("Уже установлена последняя версия.")
    if shutil.disk_usage(data).free < 5e8:
        raise UpdateError("Мало места на диске: нужно 500 МБ.")
    archive = download(info, data / "updates", lambda d, t: progress("download", d, t))
    progress("check")
    new = unpack(archive)
    try_out(new, backup(db, data / "backups"))
    replace_after_exit(app, new, data, os.getpid(), start)
    return info["version"]
