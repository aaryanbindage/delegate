"""Builds the Delegate desktop app for the current OS into dist/.

  macOS   -> dist/Delegate.app, dist/Delegate-<ver>-macos-<arch>.dmg
  Windows -> dist/Delegate/ (Delegate.exe), dist/Delegate-<ver>-windows-x64-setup.exe (if Inno Setup is present),
             dist/Delegate-<ver>-windows-x64-portable.zip
  Linux   -> dist/Delegate-<ver>-linux-x86_64.AppImage (if appimagetool is present), dist/Delegate-<ver>-linux-x86_64.tar.gz

Usage: python packaging/build.py   (needs: pip install pyinstaller pillow pywebview[,qt on Linux])
"""
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packaging"
ASSETS = PKG / "build-assets"
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT))
from delegate import __version__ as VERSION  # noqa: E402

SYSTEM = platform.system()
ARCH = {"x86_64": "x64", "AMD64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())


def sh(*cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def pyinstaller():
    sep = ";" if os.name == "nt" else ":"
    icon = {"Darwin": "icon.icns", "Windows": "icon.ico"}.get(SYSTEM, "icon.png")
    args = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--name", "Delegate", "--icon", ASSETS / icon,
        "--distpath", DIST, "--workpath", ROOT / "build" / "pyinstaller", "--specpath", ROOT / "build",
        "--add-data", f"{ROOT / 'delegate' / 'app.html'}{sep}delegate",
        "--add-data", f"{ROOT / 'delegate' / 'dashboard.html'}{sep}delegate",
        "--collect-submodules", "delegate",
        # Delegate Live: screen capture (ImageGrab on Windows/Linux) + JPEG encoding
        "--hidden-import", "PIL.Image", "--hidden-import", "PIL.ImageGrab", "--hidden-import", "PIL.JpegImagePlugin",
    ]
    if SYSTEM == "Darwin":
        args += ["--osx-bundle-identifier", "com.delegate.app"]
    args += ["--collect-data", "webview", "--collect-submodules", "webview"]
    if SYSTEM == "Linux":
        args += ["--add-data", f"{ASSETS / 'icon.png'}{sep}delegate"]
        for mod in ("qtpy", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineCore", "PyQt6.QtWebChannel",
                    "PyQt6.QtNetwork", "PyQt6.QtPrintSupport"):
            args += ["--hidden-import", mod]
    sh(*args, PKG / "entry.py")


def mac():
    app = DIST / "Delegate.app"
    plist = app / "Contents" / "Info.plist"
    import plistlib
    with open(plist, "rb") as f:
        info = plistlib.load(f)
    info.update({"CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
                 "CFBundleDisplayName": "Delegate", "NSHighResolutionCapable": True,
                 "LSMinimumSystemVersion": "11.0", "LSApplicationCategoryType": "public.app-category.developer-tools",
                 # Delegate Live talks to your other machines over plain ws:// inside the (encrypted) tailnet
                 "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True, "NSAllowsLocalNetworking": True},
                 "NSLocalNetworkUsageDescription": "Delegate connects to your other machines for jobs and Delegate Live."})
    with open(plist, "wb") as f:
        plistlib.dump(info, f)
    # ad-hoc sign so Apple Silicon will launch it (no Developer ID needed)
    sh("codesign", "--force", "--deep", "--sign", "-", app)
    stage = ROOT / "build" / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    shutil.copytree(app, stage / "Delegate.app", symlinks=True)
    os.symlink("/Applications", stage / "Applications")
    dmg = DIST / f"Delegate-{VERSION}-macos-{ARCH}.dmg"
    dmg.unlink(missing_ok=True)
    sh("hdiutil", "create", "-volname", "Delegate", "-srcfolder", stage, "-ov", "-format", "UDZO", dmg)
    return [dmg]


def windows():
    out = []
    folder = DIST / "Delegate"
    (folder / "bin").mkdir(exist_ok=True)
    (folder / "bin" / "delegate.cmd").write_text(
        '@echo off\r\nstart "" /b /wait "%~dp0..\\Delegate.exe" %*\r\nexit /b %errorlevel%\r\n')
    portable = DIST / f"Delegate-{VERSION}-windows-{ARCH}-portable.zip"
    with zipfile.ZipFile(portable, "w", zipfile.ZIP_DEFLATED) as z:
        for p in folder.rglob("*"):
            z.write(p, Path("Delegate") / p.relative_to(folder))
    out.append(portable)
    iscc = shutil.which("iscc") or next((p for p in [
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe", r"C:\Program Files\Inno Setup 6\ISCC.exe"]
        if os.path.exists(p)), None)
    if iscc:
        sh(iscc, f"/DAppVersion={VERSION}", f"/DSourceDir={folder}", f"/DOutDir={DIST}",
           f"/DIconFile={ASSETS / 'icon.ico'}", f"/DOutName=Delegate-{VERSION}-windows-{ARCH}-setup",
           PKG / "windows-installer.iss")
        out.append(DIST / f"Delegate-{VERSION}-windows-{ARCH}-setup.exe")
    else:
        print("Inno Setup not found; skipping the installer (portable zip still built)")
    return out


def linux():
    out = []
    folder = DIST / "Delegate"
    arch = platform.machine()
    appdir = ROOT / "build" / "Delegate.AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    (appdir / "usr").mkdir(parents=True)
    shutil.copytree(folder, appdir / "usr" / "lib" / "delegate", symlinks=True)
    desktop = ("[Desktop Entry]\nType=Application\nName=Delegate\nComment=Run heavy jobs on your most powerful machine\n"
               "Exec=Delegate\nIcon=delegate\nCategories=Development;\nTerminal=false\n")
    (appdir / "delegate.desktop").write_text(desktop)
    shutil.copy(ASSETS / "icon-512.png", appdir / "delegate.png")
    apprun = appdir / "AppRun"
    apprun.write_text('#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\nexec "$HERE/usr/lib/delegate/Delegate" "$@"\n')
    apprun.chmod(0o755)
    tool = shutil.which("appimagetool") or (str(ROOT / "build" / "appimagetool")
                                            if (ROOT / "build" / "appimagetool").exists() else None)
    if tool:
        img = DIST / f"Delegate-{VERSION}-linux-{arch}.AppImage"
        env = {**os.environ, "ARCH": arch, "APPIMAGE_EXTRACT_AND_RUN": "1"}
        sh(tool, appdir, img, env=env)
        out.append(img)
    else:
        print("appimagetool not found; skipping AppImage (tarball still built)")
    # plain tarball + installer script for people who prefer it
    tgz = DIST / f"Delegate-{VERSION}-linux-{arch}.tar.gz"
    shutil.copy(ASSETS / "icon-512.png", folder / "delegate.png")
    (folder / "delegate.desktop").write_text(desktop.replace("Exec=Delegate", "Exec=%DIR%/Delegate")
                                             .replace("Icon=delegate", "Icon=%DIR%/delegate.png"))
    (folder / "install.sh").write_text(
        '#!/bin/sh\n# installs a menu entry and the `delegate` command for this user\nset -e\n'
        'DIR="$(cd "$(dirname "$0")" && pwd)"\nmkdir -p ~/.local/share/applications ~/.local/bin\n'
        'sed "s|%DIR%|$DIR|g" "$DIR/delegate.desktop" > ~/.local/share/applications/delegate.desktop\n'
        'ln -sf "$DIR/Delegate" ~/.local/bin/delegate\necho "Installed. Launch Delegate from your app menu, or run: delegate"\n')
    (folder / "install.sh").chmod(0o755)
    with tarfile.open(tgz, "w:gz") as t:
        t.add(folder, arcname="Delegate")
    out.append(tgz)
    return out


def main():
    sh(sys.executable, PKG / "make_icons.py")
    for d in (DIST, ROOT / "build" / "pyinstaller"):
        shutil.rmtree(d, ignore_errors=True)
    pyinstaller()
    built = {"Darwin": mac, "Windows": windows, "Linux": linux}[SYSTEM]()
    print("\nbuilt:")
    for p in built:
        print(f"  {p}  ({p.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
