#!/usr/bin/env python3
"""YT-player の exe ビルドとリリース zip の組み立て（Windows想定）。

nico-player のリリース流儀に合わせ、zip は2つ作る:
  yt_player-windows-x64.zip … 全部入り（初回インストール用。
      exe + _internal + libmpv-2.dll + deno.exe + SABR中継一式）
  yt_player-update.zip      … 軽量更新用（exe + 説明書 + SABR中継の
      ソースだけ。_internal / libmpv / deno / 依存キャッシュは入れず、
      既存インストールへ上書きして土台を再利用する）

「土台世代」（runtime-compat）は runtime_compat.txt の値。次のいずれかが
変わったら値を増やすこと（増やすと利用者は全部入りを取り直す）:
  - Python / PySide6 / yt-dlp 等、_internal の中身の世代
  - libmpv-2.dll / deno.exe の更新
  - tools/sabr-relay/deno.json の依存ピン（youtubei.js / googlevideo）
    ※ 軽量 zip は main.ts / deno.json を含むが依存キャッシュを含まない
      ため、ピンだけ変えると古いキャッシュと食い違う。
  - imageio-ffmpeg 同梱 ffmpeg の更新
逆に、アプリ本体（youtube_player.py 等）と main.ts の修正だけなら
増やさない（軽量 zip で足りる）。

使い方（Windows）:
    py -3.12 -m pip install -r requirements.txt pyinstaller
    py -3.12 tools/fetch_libmpv.py     # libmpv-2.dll をルートへ
    py -3.12 tools/build_release.py    # ビルド＋zip 2つ
    py -3.12 tools/build_release.py --assemble-only
                                       # PyInstaller を飛ばして組み立てだけ
SABR中継の依存は、組み立て時に dist 側へ deno cache で取得する
（初回はネットワークが必要。deno は yt-dlp[deno] 同梱分で可）。
PO Token provider は同梱しない（既定OFF・SABR中継が本命のため。
ソース実行では tools/fetch_pot_provider.py で従来どおり使える）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import sysconfig
import zipfile

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST_DIR = os.path.join(BASE_DIR, "dist", "yt_player")
UPDATE_STAGE = os.path.join(BASE_DIR, ".build_update", "yt_player")
FULL_ZIP = os.path.join(BASE_DIR, "yt_player-windows-x64.zip")
UPDATE_ZIP = os.path.join(BASE_DIR, "yt_player-update.zip")

# ルート（exe と同じフォルダ）に置く文書類。
# yt_player.exe.config は文書ではないが、exe の隣に無いと
# ダウンロードzip展開時のブロック（MOTW）で .NET 部品が読めず
# ログイン画面が開けないため、同じくルートへ置く（軽量zipにも入れる）。
ROOT_DOCS = ("README.md", "THIRD_PARTY_NOTICES.md", "runtime_compat.txt",
             "yt_player.exe.config")
# tools/ へ置く取得スクリプト（ソース実行との作法をそろえる。
# exe フォルダでも任意取得に使える。bgutil 本体は同梱しない）
TOOL_SCRIPTS = ("fetch_libmpv.py", "fetch_sabr_relay.py",
                "fetch_pot_provider.py")
# SABR中継のソース（軽量 zip にも入れる。依存キャッシュは全部入りだけ）
RELAY_FILES = ("main.ts", "deno.json", "README.md")

# 全部入り zip に必須のもの（zip 内パス、トップは yt_player/）
FULL_REQUIRED = (
    "yt_player/yt_player.exe",
    "yt_player/yt_player.exe.config",
    # ウィンドウ／タスクバー用アイコン。exe の隣に置くことで、
    # _internal を再利用する軽量更新でも新しいアイコンが届く
    # （spec の datas でも _internal/assets/ に入る）。
    "yt_player/assets/app_icon.png",
    "yt_player/libmpv-2.dll",
    "yt_player/deno.exe",
    "yt_player/README.md",
    "yt_player/THIRD_PARTY_NOTICES.md",
    "yt_player/runtime_compat.txt",
    "yt_player/tools/sabr-relay/main.ts",
    "yt_player/tools/sabr-relay/deno.json",
    "yt_player/tools/sabr-relay/deno.lock",
    "yt_player/tools/sabr-relay/.deps-fetched",
)
# 軽量 zip に必須のもの
UPDATE_REQUIRED = (
    "yt_player/yt_player.exe",
    "yt_player/yt_player.exe.config",
    "yt_player/assets/app_icon.png",
    "yt_player/README.md",
    "yt_player/THIRD_PARTY_NOTICES.md",
    "yt_player/runtime_compat.txt",
    "yt_player/tools/sabr-relay/main.ts",
    "yt_player/tools/sabr-relay/deno.json",
)
# どちらの zip にも入れてはいけないもの（トップ直下の個人データ等。
# _internal や deno-cache の中にある同名フォルダは対象外）
FORBIDDEN_PREFIXES = (
    "yt_player/data/",       # 設定・Cookie・履歴（ログイン状態そのもの）
    "yt_player/downloads/",  # 保存した動画
    "yt_player/installed_version.txt",  # 自動更新が残す版ファイル
    # PO Token provider は同梱しない
    "yt_player/tools/bgutil-ytdlp-pot-provider/",
)
# 軽量 zip に入れてはいけないもの（土台は既存を再利用する）
UPDATE_FORBIDDEN_PARTS = (
    "/_internal/",
    "libmpv-2.dll",
    "deno.exe",
    "deno-cache",
    "node_modules",
)


def verify_zip_names(names, kind):
    """zip 内パスの並びを検査し、問題があれば ValueError。

    kind は "full"（全部入り）か "update"（軽量）。
    テストからも使う純粋関数（ファイルには触らない）。
    """
    norm = [n.replace("\\", "/") for n in names]
    required = FULL_REQUIRED if kind == "full" else UPDATE_REQUIRED
    for need in required:
        if need not in norm:
            raise ValueError(f"{kind} zip に {need} が入っていません")
    if kind == "full" and not any(
            n.startswith("yt_player/_internal/") for n in norm):
        raise ValueError("full zip に _internal が入っていません")
    if kind == "full" and not any(
            "/tools/sabr-relay/deno-cache/" in n for n in norm):
        raise ValueError(
            "full zip に SABR中継の依存キャッシュ（deno-cache）が"
            "入っていません")
    for name in norm:
        for prefix in FORBIDDEN_PREFIXES:
            if name.startswith(prefix):
                raise ValueError(
                    f"{kind} zip に入れてはいけないものがあります: {name}")
        # 認証情報・個人ファイルは場所を問わず混入禁止
        base = name.rsplit("/", 1)[-1].lower()
        if base in ("cookies.txt", "history.json", "settings.json") \
                or base == ".env" or base.startswith(".env.") \
                or "/webview2_profile/" in name:
            raise ValueError(
                f"{kind} zip に入れてはいけないものがあります: {name}")
        if kind == "update":
            for part in UPDATE_FORBIDDEN_PARTS:
                if part in name:
                    raise ValueError(
                        f"update zip に土台が入っています: {name}")
    return True


def find_deno():
    """ビルドに使う deno。ルート同梱分 → PATH → Python の Scripts。"""
    for cand in (os.path.join(BASE_DIR, "deno.exe"),
                 shutil.which("deno"),
                 os.path.join(sysconfig.get_path("scripts"),
                              "deno" + (sysconfig.get_config_var("EXE")
                                        or ""))):
        if cand and os.path.isfile(cand):
            return cand
    return None


def run(cmd, cwd=None, env=None):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    merged = dict(os.environ if env is None else env)
    merged.setdefault("PYTHONUTF8", "1")
    merged.setdefault("PYTHONIOENCODING", "utf-8")
    subprocess.run(cmd, cwd=cwd, env=merged, check=True)


def check_app_icon(base_dir=BASE_DIR):
    """アプリアイコン（.ico / .png）があるか確かめ、パスを返す。

    無いままビルドすると PyInstaller の既定アイコンの exe が黙って
    出荷されるため、欠け・空ファイルでは止める。見つかった場合は
    サイズ付きでログに残す（Actions のビルドログで確認できる）。
    """
    paths = {}
    for name in ("app_icon.ico", "app_icon.png"):
        path = os.path.join(base_dir, "assets", name)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            raise SystemExit(
                f"assets/{name} がありません（または空です）。"
                "既定アイコンのまま出荷しないため中止します。")
        paths[name] = path
        print(f"app icon: assets/{name} ({os.path.getsize(path)} bytes)")
    return paths


def check_inputs():
    """ビルド前に必要なものを確かめ、deno のパスを返す。"""
    check_app_icon()
    dll = os.path.join(BASE_DIR, "libmpv-2.dll")
    if not os.path.isfile(dll):
        raise SystemExit(
            "libmpv-2.dll がありません。先に次を実行してください:\n"
            "    py -3.12 tools/fetch_libmpv.py")
    deno = find_deno()
    if not deno:
        raise SystemExit(
            "deno が見つかりません。先に次を実行してください:\n"
            "    py -3.12 -m pip install -r requirements.txt\n"
            "（yt-dlp[deno] 同梱の deno.exe を使います）")
    compat = os.path.join(BASE_DIR, "runtime_compat.txt")
    if not os.path.isfile(compat):
        raise SystemExit("runtime_compat.txt がありません")
    with open(compat, encoding="utf-8") as f:
        value = f.read().strip()
    print(f"runtime-compat: {value}")
    print(f"deno: {deno}")
    return deno


def build_exe():
    run([sys.executable, "-m", "PyInstaller",
         "--noconfirm", "--clean",
         os.path.join(BASE_DIR, "yt_player.spec")],
        cwd=BASE_DIR)
    exe = os.path.join(DIST_DIR, "yt_player.exe")
    if not os.path.isfile(exe):
        raise SystemExit(f"ビルド結果が見つかりません: {exe}")


def copy_file(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def assemble(deno):
    """dist/yt_player を配布形に整える（ルート配置＋SABR依存取得）。"""
    if not os.path.isfile(os.path.join(DIST_DIR, "yt_player.exe")):
        raise SystemExit(
            "dist/yt_player/yt_player.exe がありません。"
            "--assemble-only を外してビルドから実行してください。")

    # libmpv-2.dll は exe と同じフォルダが本命（本体の DLL 検索先）。
    # PyInstaller 6 は _internal の中へ入れるため、ルートへ移す。
    dll_root = os.path.join(DIST_DIR, "libmpv-2.dll")
    dll_inner = os.path.join(DIST_DIR, "_internal", "libmpv-2.dll")
    if os.path.isfile(dll_inner):
        shutil.move(dll_inner, dll_root)
    if not os.path.isfile(dll_root):
        copy_file(os.path.join(BASE_DIR, "libmpv-2.dll"), dll_root)

    # deno.exe をルートへ（SABR中継と yt-dlp の JS 解決の両方に使う）
    copy_file(deno, os.path.join(DIST_DIR, "deno.exe"))

    for name in ROOT_DOCS:
        copy_file(os.path.join(BASE_DIR, name),
                  os.path.join(DIST_DIR, name))
    # ウィンドウ／タスクバー用アイコンを exe の隣 assets/ へも置く
    # （spec の datas で _internal/assets/ にも入る。隣に置くのは、
    # _internal を再利用する軽量更新でもアイコンが届くようにするため。
    # 本体は exe の隣を最優先で読む。yt_core.app_icon_candidates 参照）
    copy_file(os.path.join(BASE_DIR, "assets", "app_icon.png"),
              os.path.join(DIST_DIR, "assets", "app_icon.png"))
    # mpv のライセンス全文（GitHub Actions が licenses/ へ取得する。
    # ローカルで用意した場合も同じく同梱する）
    licenses = os.path.join(BASE_DIR, "licenses")
    if os.path.isdir(licenses):
        shutil.copytree(licenses, os.path.join(DIST_DIR, "licenses"),
                        dirs_exist_ok=True)

    for name in TOOL_SCRIPTS:
        copy_file(os.path.join(BASE_DIR, "tools", name),
                  os.path.join(DIST_DIR, "tools", name))

    # SABR中継: ソースを置き、依存を dist 側の deno-cache へ取得する。
    # 実行時は本体が DENO_DIR をこのキャッシュへ向ける
    # （yt_core.sabr_deno_env）。node_modules は作らない
    # （--node-modules-dir=none。symlink の塊を zip に入れないため。
    # 実行コマンド側も同じ指定になっている）。
    relay_src = os.path.join(BASE_DIR, "tools", "sabr-relay")
    relay_dst = os.path.join(DIST_DIR, "tools", "sabr-relay")
    for name in RELAY_FILES:
        copy_file(os.path.join(relay_src, name),
                  os.path.join(relay_dst, name))
    # 取り直しで古いキャッシュと混ざらないよう、生成物は消してから作る
    for stale in ("deno-cache", "node_modules", "deno.lock",
                  ".deps-fetched"):
        path = os.path.join(relay_dst, stale)
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)
    env = dict(os.environ)
    env["DENO_DIR"] = os.path.join(relay_dst, "deno-cache")
    run([deno, "cache", "--lock=deno.lock",
         "--node-modules-dir=none", "main.ts"],
        cwd=relay_dst, env=env)
    if not os.path.isfile(os.path.join(relay_dst, "deno.lock")):
        raise SystemExit("SABR中継の deno.lock が生成されませんでした")
    with open(os.path.join(relay_dst, ".deps-fetched"), "w",
              encoding="utf-8") as f:
        f.write("youtubei.js 18.3.0 / googlevideo 5.2.0\n")

    # 個人データの混入防止（dist へ手で置かれた場合の安全弁）
    for forbidden in ("data", "downloads", "installed_version.txt"):
        path = os.path.join(DIST_DIR, forbidden)
        if os.path.exists(path):
            raise SystemExit(
                f"dist に {forbidden}/ があります。配布物へ個人データを"
                "入れないため中止します。手で取り除いてください。")


def make_zip(src_dir, zip_path):
    """src_dir の中身を yt_player/ トップで zip 化する。"""
    if os.path.exists(zip_path):
        os.remove(zip_path)
    names = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(src_dir):
            dirs.sort()
            for name in sorted(files):
                full = os.path.join(root, name)
                arc = os.path.join(
                    "yt_player", os.path.relpath(full, src_dir))
                zf.write(full, arc)
                names.append(arc.replace(os.sep, "/"))
    return names


def make_update_stage():
    """軽量 zip 用のステージング（exe＋文書＋SABRソースだけ）。"""
    stage_root = os.path.dirname(UPDATE_STAGE)
    if os.path.isdir(stage_root):
        shutil.rmtree(stage_root)
    os.makedirs(UPDATE_STAGE)
    copy_file(os.path.join(DIST_DIR, "yt_player.exe"),
              os.path.join(UPDATE_STAGE, "yt_player.exe"))
    copy_file(os.path.join(DIST_DIR, "assets", "app_icon.png"),
              os.path.join(UPDATE_STAGE, "assets", "app_icon.png"))
    for name in ROOT_DOCS:
        copy_file(os.path.join(DIST_DIR, name),
                  os.path.join(UPDATE_STAGE, name))
    for name in TOOL_SCRIPTS:
        copy_file(os.path.join(DIST_DIR, "tools", name),
                  os.path.join(UPDATE_STAGE, "tools", name))
    for name in RELAY_FILES:
        copy_file(os.path.join(DIST_DIR, "tools", "sabr-relay", name),
                  os.path.join(UPDATE_STAGE, "tools", "sabr-relay", name))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="YT-player exe ビルド＋リリース zip 組み立て")
    parser.add_argument("--assemble-only", action="store_true",
                        help="PyInstaller を飛ばし、既存 dist から"
                             "組み立てと zip 化だけ行う")
    args = parser.parse_args(argv)

    deno = check_inputs()
    if not args.assemble_only:
        build_exe()
    assemble(deno)

    full_names = make_zip(DIST_DIR, FULL_ZIP)
    verify_zip_names(full_names, "full")
    print(f"full zip: {FULL_ZIP} "
          f"({os.path.getsize(FULL_ZIP) / 1048576:.1f} MB, "
          f"{len(full_names)} files)")

    make_update_stage()
    update_names = make_zip(UPDATE_STAGE, UPDATE_ZIP)
    verify_zip_names(update_names, "update")
    print(f"update zip: {UPDATE_ZIP} "
          f"({os.path.getsize(UPDATE_ZIP) / 1048576:.1f} MB, "
          f"{len(update_names)} files)")
    print("Done. Zip contents check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
