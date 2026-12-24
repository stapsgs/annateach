"""Build, self-test and pack the app for this computer: python tools/build.py -> dist/AnnaTeach-<system>.zip"""
import os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from updater import ASSET, WINDOWS, try_out
from version import VERSION

os.chdir(ROOT)
data = [x for f in ("ui.html", "help.html") for x in ("--add-data", f"{ROOT / 'src' / f}{os.pathsep}.")]
data += ["--add-data", f"{ROOT / 'src' / 'library'}{os.pathsep}library"]
icon = ROOT / "assets" / ("icon.ico" if WINDOWS else "icon.icns")
subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "AnnaTeach", "--icon", icon,
                "--osx-bundle-identifier", "io.github.stapsgs.annateach", "--paths", "src",
                "--specpath", "build", "--hidden-import", "certifi", *data, "src/app.py"], check=True)
app = ROOT / "dist" / ("AnnaTeach" if WINDOWS else "AnnaTeach.app")
if not WINDOWS:         # name and version as Finder shows them; the change needs a new local signature
    plist = app / "Contents" / "Info.plist"
    for key, value in (("CFBundleShortVersionString", VERSION), ("CFBundleVersion", VERSION),
                       ("LSApplicationCategoryType", "public.app-category.education")):
        subprocess.run(["plutil", "-replace", key, "-string", value, plist], check=True)
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
try_out(app)
if WINDOWS:
    shutil.make_archive(str(ROOT / "dist" / ASSET[:-4]), "zip", ROOT / "dist", "AnnaTeach")
else:
    subprocess.run(["ditto", "-c", "-k", "--keepParent", app, ROOT / "dist" / ASSET], check=True)
print("ready:", ROOT / "dist" / ASSET)
