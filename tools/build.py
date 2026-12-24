"""Build, self-test and pack the app for this computer: python tools/build.py -> dist/AnnaTeach-<system>.zip"""
import os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from updater import ASSET, WINDOWS, program

os.chdir(ROOT)
data = [x for f in ("ui.html", "help.html") for x in ("--add-data", f"{ROOT / 'src' / f}{os.pathsep}.")]
subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "AnnaTeach", "--paths", "src",
                "--specpath", "build", "--hidden-import", "certifi", *data, "src/app.py"], check=True)
app = ROOT / "dist" / ("AnnaTeach" if WINDOWS else "AnnaTeach.app")
subprocess.run([program(app), "--self-test"], check=True, timeout=120)
if WINDOWS:
    shutil.make_archive(str(ROOT / "dist" / ASSET[:-4]), "zip", ROOT / "dist", "AnnaTeach")
else:
    subprocess.run(["ditto", "-c", "-k", "--keepParent", app, ROOT / "dist" / ASSET], check=True)
print("ready:", ROOT / "dist" / ASSET)
