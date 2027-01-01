# -*- mode: python ; coding: utf-8 -*-
"""YT-player の PyInstaller spec（Windows / onedir）。

nico-player のリリース流儀に合わせた形:
  dist/yt_player/yt_player.exe + _internal/（Python・PySide6 等の土台）
  + ルートに libmpv-2.dll / deno.exe / tools/sabr-relay/ 等
ルート側の配置と zip の作り分けは tools/build_release.py が行う。
通常は build-exe.bat（または tools/build_release.py）から呼ぶこと。

同梱の考え方:
  - login_helper は別 exe にせず、同じ exe の --login-helper 再起動で
    動かすため、hiddenimports に入れて _internal へ含める。
    pywebview（WebView2 / pythonnet 込み）もここで集める。
  - yt_icons はコード描画のみでデータファイル無し（import で入る）。
  - imageio-ffmpeg は ffmpeg バイナリごと collect する（保存の結合用）。
  - yt-dlp は extractor の遅延読み込みと JS チャレンジ解決スクリプト
    （yt_dlp_ejs）を collect する。解決には同梱 deno.exe を使う
    （本体がアプリフォルダを PATH 先頭へ置く）。
  - PO Token provider は同梱しない（既定OFF・SABR中継が本命・
    生成スクリプトは GPL-3.0 で大きい）。プラグイン
    （yt_dlp_plugins）も exe から外す。ソース実行では従来どおり
    tools/fetch_pot_provider.py で取得すれば使える。
  - libmpv-2.dll はリポジトリに入れず、ビルド前に
    tools/fetch_libmpv.py でルートへ取得しておく（無ければ警告し、
    build_release.py 側でエラーにする）。
"""
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

SPEC_DIR = os.path.abspath(SPECPATH)

datas = []
binaries = []
hiddenimports = [
    "login_helper",
    "yt_core",
    "yt_icons",
    "yt_updater",
    "yt_update_check",
    "mpv",
    # pywebview の Windows バックエンド（WebView2 / pythonnet 経由）
    "webview",
    # pywebview の Windows 実装は winforms が本体で、edgechromium は
    # その描画エンジン。両方を明示する（collect_all でも集まるが、
    # 欠けるとログイン画面だけ開けない exe になるため二重に）。
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
    "clr_loader",
]

# データファイルやネイティブ部品を持つパッケージは丸ごと集める。
# ログイン必須のもの（webview / pythonnet / clr_loader）は、集め損ねた
# まま出荷するとログイン画面だけ開けない exe になるため、失敗したら
# ビルド自体を止める。その他は警告だけ出して続ける。
_REQUIRED_COLLECT = ("webview", "pythonnet", "clr_loader")
for _pkg in ("imageio_ffmpeg",) + _REQUIRED_COLLECT + ("yt_dlp_ejs",):
    try:
        _datas, _binaries, _hidden = collect_all(_pkg)
        datas += _datas
        binaries += _binaries
        hiddenimports += _hidden
    except Exception as _e:  # noqa: BLE001
        if _pkg in _REQUIRED_COLLECT:
            raise SystemExit(
                f"[yt_player.spec] collect_all({_pkg}) failed: {_e}\n"
                "Login (pywebview/pythonnet) would break in the exe. "
                "Install requirements.txt in the build environment.")
        print(f"[yt_player.spec] collect_all({_pkg}) skipped: {_e}")

try:
    hiddenimports += collect_submodules("yt_dlp")
    datas += collect_data_files("yt_dlp")
except Exception as _e:  # noqa: BLE001
    print(f"[yt_player.spec] yt_dlp collect skipped: {_e}")

# バージョン参照等でメタデータを読むパッケージ用
for _pkg in ("yt-dlp", "pywebview", "imageio-ffmpeg", "python-mpv"):
    try:
        datas += copy_metadata(_pkg)
    except Exception as _e:  # noqa: BLE001
        print(f"[yt_player.spec] copy_metadata({_pkg}) skipped: {_e}")

_libmpv = os.path.join(SPEC_DIR, "libmpv-2.dll")
if os.path.isfile(_libmpv):
    # PyInstaller 6 では "." 指定でも _internal の中に入る。
    # build_release.py が exe と同じフォルダ（ルート）へ移す。
    binaries.append((_libmpv, "."))
else:
    print("[yt_player.spec] WARNING: libmpv-2.dll not found. "
          "Run: py tools/fetch_libmpv.py")

# アプリアイコン: exe のリソースには .ico、ウィンドウ／タスクバーには
# 本体が読み込む .png（datas で _internal/assets/ へ。軽量更新でも
# 届くよう build_release.py が exe の隣 assets/ にも置く）。
# どちらか欠けたまま既定アイコンで出荷しないよう、無ければ止める。
# 見つかった場合はビルドログに残す（Actions のログで確認できる）。
_icon = os.path.join(SPEC_DIR, "assets", "app_icon.ico")
_icon_png = os.path.join(SPEC_DIR, "assets", "app_icon.png")
for _path in (_icon, _icon_png):
    if not os.path.isfile(_path) or os.path.getsize(_path) == 0:
        raise SystemExit(
            f"[yt_player.spec] app icon not found or empty: {_path}\n"
            "Put assets/app_icon.ico and assets/app_icon.png in the "
            "repository (the exe would otherwise ship with the "
            "default icon).")
icon = _icon
datas.append((_icon_png, "assets"))
print(f"[yt_player.spec] app icon: {_icon} "
      f"({os.path.getsize(_icon)} bytes), "
      f"window icon png: {_icon_png} "
      f"({os.path.getsize(_icon_png)} bytes)")

a = Analysis(
    [os.path.join(SPEC_DIR, "youtube_player.py")],
    pathex=[SPEC_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # ログインは pywebview/WebView2 で行うため Qt WebEngine は不要
        # （入れると 200MB 級に膨らむ）。使っていない Qt モジュールも外す。
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtWebChannel",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        # PO Token provider プラグインは exe に同梱しない（上記参照）
        "yt_dlp_plugins",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="yt_player",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="yt_player",
)
