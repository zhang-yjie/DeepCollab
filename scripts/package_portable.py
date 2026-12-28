"""package_portable.py — Deep Collab 绿色便携包打包脚本（方案 B）。

产物：DeepCollab-portable-win-x64.zip（默认 scripts/.portable，--out-dir 可指定）
包结构：
  DeepCollab/
    app/        git 跟踪的干净源码 + dist 前端构建 + python/ 便携运行时
    electron/   Electron 运行时（来自 node_modules/electron/dist）
    data/       用户数据目录（首次启动创建，不进包）
    run.bat     双击启动（--prod --self-managed-backend）
    deepCollab.vbs    无黑框启动器（隐藏窗口拉起 run.bat；首次启动自动在
                      桌面创建带图标的 Deep Collab.lnk，data/shortcut.created
                      标记防止重复创建）
    app.ico     应用图标（assets/app.ico）

清单驱动：只打包 git 跟踪文件，并叠加 PACKAGED_TOP 顶层白名单与开发残留过滤
（排除 .tmp/_repro/.deepcollab 等目录，以及 _*/tmp_*/*.log/测试输出等临时产物），
不包含任何用户数据与密钥。skills/ 技能包按 PACKAGED_SKILLS 白名单过滤：当前只
随包分发 collaboration-workflow（其余技能仅存仓库供开发/测试，不进产品包）。

用法: python scripts/package_portable.py [--skip-build] [--skip-zip] [--out-dir DIR] [--keep-build]
每次运行结束（无论成功或中途失败）自动删除 .portable 下所有 build-* 中间目录
（--keep-build 可保留，便于排错）；cache/ 与产物 zip 不受影响。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "scripts", ".portable")
ZIP_DIR = OUT_DIR
BUILD_DIR = ""
ELECTRON_SRC = os.path.join(ROOT, "node_modules", "electron", "dist")
KEEP_LOCALES = {"en-US.pak", "zh-CN.pak"}
PACKAGED_SKILLS = {"collaboration-workflow", "experience-summary"}
PACKAGED_TOP = {".gitignore", "AGENTS.md", "assets", "backend", "dist",
                "electron", "index.html", "kb", "package.json", "package-lock.json",
                "pytest.ini", "scripts", "skills", "src", "tests", "tsconfig.json",
                "vite.config.ts", "vitest.config.ts"}
EXCLUDE_TOP = {".git", ".reasonix", ".sandbox", ".trash", "checkpoints", "logs",
               "node_modules", "__pycache__", ".pytest_cache", ".tmp", "_repro",
               ".deepcollab", ".venv"}
JUNK_PREFIXES = ("_", "tmp_")
JUNK_SUFFIXES = (".log",)
JUNK_NAMES = {"pytest_out.txt", "vitest_out.txt", "tsc-out.txt", "vitest-out.txt"}


def app_dir():
    return os.path.join(BUILD_DIR, "DeepCollab", "app")


def in_packaged_skills(rel: str) -> bool:
    """skills/ 白名单过滤：非 skills/ 路径放行；skills/<id>/... 仅白名单内放行。"""
    parts = rel.replace(os.sep, "/").split("/")
    if parts[0] != "skills":
        return True
    return len(parts) > 1 and parts[1] in PACKAGED_SKILLS


def excluded(rel: str) -> bool:
    """黑名单过滤：路径任一组件命中黑名单目录（含嵌套 __pycache__）不进包。"""
    return any(part in EXCLUDE_TOP for part in rel.replace(os.sep, "/").split("/"))


def in_packaged_top(rel: str) -> bool:
    """顶层白名单过滤：顶层条目不在 PACKAGED_TOP 内的一律不进包。"""
    return rel.replace(os.sep, "/").split("/")[0] in PACKAGED_TOP


def is_dev_junk(rel: str) -> bool:
    """开发残留过滤：_*/tmp_* 前缀、*.log 后缀、测试输出名不进包（__init__.py 豁免）。"""
    base = rel.replace(os.sep, "/").split("/")[-1]
    if base == "__init__.py":
        return False
    return (base.startswith(JUNK_PREFIXES) or base.endswith(JUNK_SUFFIXES)
            or base in JUNK_NAMES)


def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd or ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900)
    if r.returncode != 0:
        print(f"[fail] {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
        sys.exit(1)
    return r


def step_build():
    print("[1/6] npm run build（tsc + vite）...")
    run(["npm.cmd" if os.name == "nt" else "npm", "run", "build"])


def _rmtree_force(path, tries=3):
    for i in range(tries):
        try:
            shutil.rmtree(path)
            return
        except PermissionError:
            if i == tries - 1:
                old = path + f".old{i}"
                os.rename(path, old)
                print(f"    [warn] {path} 被占用，已改名 {old}")
                return
            time.sleep(1.5)


def step_export_source():
    print("[2/6] 导出 git 跟踪的干净源码到 app/ ...")
    os.makedirs(app_dir())
    r = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, timeout=60)
    if r.returncode != 0:
        print("[fail] git ls-files 失败（打包需要 git 仓库）")
        sys.exit(1)
    files = [f for f in r.stdout.decode("utf-8", errors="replace").split("\0") if f]
    r2 = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "--others", "--exclude-standard"],
                        capture_output=True, timeout=60)
    untracked = [f for f in r2.stdout.decode("utf-8", errors="replace").split("\0") if f]
    files = sorted(set(files) | set(untracked))
    tracked_count = len(files) - len(untracked)
    skipped_skills = sum(1 for rel in files if not in_packaged_skills(rel))
    dropped_top = sorted({rel.replace(os.sep, "/").split("/")[0] for rel in files
                          if not in_packaged_top(rel)})
    files = [rel for rel in files
             if in_packaged_top(rel) and in_packaged_skills(rel)
             and not excluded(rel) and not is_dev_junk(rel)]
    print(f"    已跟踪 {tracked_count} + 未跟踪 {len(untracked)} 个文件")
    print(f"    技能白名单 {sorted(PACKAGED_SKILLS)}，过滤掉 {skipped_skills} 个 skills/ 文件")
    print(f"    顶层白名单过滤掉 {len(dropped_top)} 个顶层条目：{dropped_top}")
    for rel in files:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(app_dir(), rel)
        if not os.path.isfile(src):
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    dist_src = os.path.join(ROOT, "dist")
    if os.path.isdir(dist_src):
        shutil.copytree(dist_src, os.path.join(app_dir(), "dist"))
    print(f"    导出 {len(files)} 个文件")


def step_electron():
    print("[3/6] 拷贝 Electron 运行时 ...")
    if not os.path.isdir(ELECTRON_SRC):
        print("[fail] node_modules/electron/dist 不存在，先 npm install")
        sys.exit(1)
    dst = os.path.join(BUILD_DIR, "DeepCollab", "electron")
    shutil.copytree(ELECTRON_SRC, dst)
    locales = os.path.join(dst, "locales")
    if os.path.isdir(locales):
        for name in os.listdir(locales):
            if name not in KEEP_LOCALES and name.endswith(".pak"):
                os.remove(os.path.join(locales, name))


def _download(url, dest):
    print(f"    下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=300) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f)
    os.replace(tmp, dest)


def _zip_ok(path):
    try:
        with zipfile.ZipFile(path) as zf:
            return zf.testzip() is None
    except Exception:
        return False


def step_python():
    print("[4/6] 准备便携 Python 运行时 ...")
    py_dst = os.path.join(app_dir(), "python")
    cache = os.path.join(OUT_DIR, "cache")
    os.makedirs(cache, exist_ok=True)
    v = sys.version_info
    tag = f"{v.major}.{v.minor}.{v.micro}"
    embed_zip = os.path.join(cache, f"python-{tag}-embed-amd64.zip")
    if not _zip_ok(embed_zip):
        url = f"https://www.python.org/ftp/python/{tag}/python-{tag}-embed-amd64.zip"
        _download(url, embed_zip)
    with zipfile.ZipFile(embed_zip) as zf:
        zf.extractall(py_dst)

    pth = [f for f in os.listdir(py_dst) if f.endswith("._pth")]
    if pth:
        zlibs = [f for f in os.listdir(py_dst) if f.endswith(".zip")]
        zlib_line = f"{zlibs[0]}\n" if zlibs else ""
        with open(os.path.join(py_dst, pth[0]), "w", encoding="utf-8") as f:
            f.write(zlib_line + ".\nLib\\site-packages\nimport site\n")

    venv_sp = os.path.join(ROOT, "backend", ".venv", "Lib", "site-packages")
    if not os.path.isdir(venv_sp):
        print("[fail] backend/.venv 不存在，便携 Python 会缺全部运行时依赖，打出的包无法启动")
        print("       python -m venv backend/.venv")
        print("       backend/.venv/Scripts/python -m pip install -r backend/requirements.txt")
        sys.exit(1)
    print("    从 backend/.venv 拷贝 site-packages ...")
    dst_sp = os.path.join(py_dst, "Lib", "site-packages")
    shutil.copytree(venv_sp, dst_sp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def step_bat():
    print("[5/6] 生成启动脚本 ...")
    with open(os.path.join(ROOT, "scripts", "ports.json"), encoding="utf-8") as pf:
        prod_backend = json.load(pf)["prod"]["backend"]
    base = os.path.join(BUILD_DIR, "DeepCollab")
    os.makedirs(base, exist_ok=True)
    bat = (
        "@echo off\r\n"
        "setlocal\r\n"
        'cd /d "%~dp0"\r\n'
        f'netstat -ano | findstr ":{prod_backend} " | findstr LISTENING >nul\r\n'
        "if not errorlevel 1 (\r\n"
        "  endlocal\r\n"
        "  exit\r\n"
        ")\r\n"
        'if not exist data mkdir data\r\n'
        'set "SUPERGUY_DATA_DIR=%~dp0data"\r\n'
        'start "" "%~dp0electron\\electron.exe" "%~dp0app" --prod --self-managed-backend\r\n'
        "endlocal\r\n"
        "exit\r\n"
    )
    with open(os.path.join(base, "run.bat"), "w", encoding="gbk",
              newline="") as f:
        f.write(bat)
    vbs = (
        'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
        'Set sh = CreateObject("WScript.Shell")\r\n'
        'here = fso.GetParentFolderName(WScript.ScriptFullName)\r\n'
        'dataDir = here & "\\data"\r\n'
        'If Not fso.FolderExists(dataDir) Then fso.CreateFolder(dataDir)\r\n'
        'marker = dataDir & "\\shortcut.created"\r\n'
        'If Not fso.FileExists(marker) Then\r\n'
        '  On Error Resume Next\r\n'
        '  desktop = sh.SpecialFolders("Desktop")\r\n'
        '  lnkPath = desktop & "\\Deep Collab.lnk"\r\n'
        '  If desktop <> "" And Not fso.FileExists(lnkPath) Then\r\n'
        '    Set lnk = sh.CreateShortcut(lnkPath)\r\n'
        '    lnk.TargetPath = here & "\\deepCollab.vbs"\r\n'
        '    lnk.WorkingDirectory = here\r\n'
        '    lnk.IconLocation = here & "\\app.ico"\r\n'
        '    lnk.Save\r\n'
        '  End If\r\n'
        '  If Err.Number = 0 And fso.FileExists(lnkPath) Then\r\n'
        '    Set tf = fso.CreateTextFile(marker, True)\r\n'
        '    tf.Close\r\n'
        '  End If\r\n'
        '  On Error GoTo 0\r\n'
        'End If\r\n'
        'bat = here & "\\run.bat"\r\n'
        'sh.Run """" & bat & """", 0, False\r\n'
    )
    with open(os.path.join(base, "deepCollab.vbs"), "w", encoding="ascii",
              newline="") as f:
        f.write(vbs)
    shutil.copy2(os.path.join(ROOT, "assets", "app.ico"), os.path.join(base, "app.ico"))


def step_zip():
    print("[6/6] 压缩 zip ...")
    os.makedirs(ZIP_DIR, exist_ok=True)
    zip_path = os.path.join(ZIP_DIR, "DeepCollab-portable-win-x64.zip")
    if os.path.isfile(zip_path):
        os.remove(zip_path)
    base = os.path.join(BUILD_DIR, "DeepCollab")
    data_dir = os.path.join(base, "data")
    if os.path.isdir(data_dir):
        _rmtree_force(data_dir)
    total = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(base) for f in fs)
    done = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, _, files in os.walk(base):
            for name in files:
                fp = os.path.join(root, name)
                rel = os.path.relpath(fp, BUILD_DIR)
                zf.write(fp, rel)
                done += os.path.getsize(fp)
    size = os.path.getsize(zip_path)
    print(f"[done] {zip_path}")
    print(f"    解压体积约 {total / 1048576:.0f} MB，zip 体积 {size / 1048576:.1f} MB")


def main():
    global BUILD_DIR, ZIP_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-build", action="store_true")
    ap.add_argument("--skip-zip", action="store_true")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--keep-build", action="store_true")
    args = ap.parse_args()
    if args.out_dir:
        ZIP_DIR = os.path.abspath(args.out_dir)
    BUILD_DIR = os.path.join(OUT_DIR, f"build-{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(BUILD_DIR, exist_ok=True)
    try:
        if not args.skip_build:
            step_build()
        step_export_source()
        step_electron()
        step_python()
        step_bat()
        if not args.skip_zip:
            step_zip()
    finally:
        if args.keep_build:
            print(f"    保留打包目录 {BUILD_DIR}（--keep-build）")
        else:
            cleanup_builds()


def cleanup_builds():
    """删除 OUT_DIR 下所有 build-* 中间目录（含本次与历史遗留）。"""
    for name in sorted(os.listdir(OUT_DIR)):
        path = os.path.join(OUT_DIR, name)
        if name.startswith("build-") and os.path.isdir(path):
            _rmtree_force(path)
            print(f"    已清理打包目录 {path}")


if __name__ == "__main__":
    main()
