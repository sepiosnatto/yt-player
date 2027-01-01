#!/usr/bin/env python3
"""YT-player ログイン用ヘルパー（別プロセス）。

pywebview（WindowsではWebView2/EdgeChromium）はQtとGUIループが
競合するため、本体とは別プロセスで起動する。

使い方:
    py login_helper.py --mode login   # 公式YouTubeを開いてログインさせる
    py login_helper.py --mode check   # 専用プロファイルからCookieを再取得
    （--profile / --cookies で保存先を指定。本体が自動で渡す）

動作:
    - 専用プロファイル（既定 data/webview2_profile）でYouTubeを開く。
    - ログインに必要なCookieがそろったら、data/cookies.txt へ
      yt-dlp用Netscape形式で書き出して自動で閉じる。
      本体はこのファイルをyt-dlpのcookiefileとInnerTube認証の両方に使う。
    - checkモードは小さいウィンドウで開き、操作なしで再取得して閉じる。
      起動時のCookie更新（ローテーション追随）に使う。

安全のため、Cookieの値は画面・ログのどこにも出さない。
プロファイルフォルダとcookies.txtはログイン状態そのものなので、
他人へ渡したりGitへ入れたりしないこと。

終了コード:
    0 = 成功（ログインCookieを取得して保存した）
    1 = 失敗（未ログイン、ブロック、タイムアウト、ウィンドウを閉じた）
    2 = 実行環境の問題（Windows以外、pywebviewなし、WebView2起動失敗）
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)
import yt_core  # noqa: E402

# exe版では本体 exe の --login-helper 再起動でここへ来る。
# 既定の保存先も exe と同じフォルダ基準にする（本体は明示的に渡す）。
BASE_DIR = yt_core.app_base_dir(
    sys.executable, __file__, bool(getattr(sys, "frozen", False)))

_RESULT_PATH = None


def _emit(message):
    """結果メッセージを stdout と（指定時）結果ファイルへ出す。

    --noconsole の exe では stdout が当てにならないため、本体は
    --result-file でも受け取る。Cookieの値はここへ出さない。
    """
    try:
        print(message, flush=True)
    except Exception:  # noqa: BLE001
        pass
    if _RESULT_PATH:
        try:
            with open(_RESULT_PATH, "a", encoding="utf-8") as f:
                f.write(message + "\n")
        except OSError:
            pass

START_URL = "https://www.youtube.com/"
BLOCKED_MARKERS = (
    "disallowed_useragent",
    "this browser or app may not be secure",
    "couldn't sign you in",
    "安全でない可能性",
    "ログインできませんでした",
    "別のブラウザをお試しください",
)


def cookie_list_from_jars(cookies, url):
    """window.get_cookies()の戻り値を、値を含む保存用リストへ変換する。

    値は戻り値の中だけにあり、呼び出し側はファイルへ書くだけで
    画面・ログへ出してはいけない。
    """
    host = urlparse(url).hostname or ""
    fallback_domain = ("." + host) if host else ".youtube.com"
    out = []
    seen = set()
    for jar in cookies or []:
        try:
            morsels = jar.values()
        except AttributeError:
            continue
        for morsel in morsels:
            if not morsel.value:
                continue
            domain = morsel.get("domain") or fallback_domain
            path = morsel.get("path") or "/"
            key = (morsel.key, domain, path)
            if key in seen:
                continue
            seen.add(key)
            expires = 0
            expires_raw = morsel.get("expires") or ""
            if expires_raw:
                try:
                    expires = int(
                        parsedate_to_datetime(expires_raw).timestamp())
                except Exception:  # noqa: BLE001
                    expires = 0
            out.append({
                "name": morsel.key,
                "value": morsel.value,
                "domain": domain,
                "path": path,
                "secure": bool(morsel.get("secure")),
                "expires": expires,
            })
    return out


def is_youtube_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "youtube.com" or host.endswith(".youtube.com")


def looks_blocked(page_text):
    text = (page_text or "").lower()
    return any(marker.lower() in text for marker in BLOCKED_MARKERS)


def unblock_dotnet_assemblies(dirs, remover=os.remove, walker=os.walk):
    """同梱 .NET アセンブリの Zone.Identifier（MOTW）を外す。

    GitHub Releases から落とした zip を Explorer で展開すると、
    展開後の DLL に「インターネットから取得したファイル」の印
    （Zone.Identifier 代替データストリーム）が残り、.NET Framework が
    Python.Runtime.dll / Microsoft.Web.WebView2.Core.dll の読み込みを
    拒否する（HRESULT 0x80131515、pythonnet では
    "Failed to resolve Python.Runtime.Loader.Initialize"）。
    clr を読む前に印だけを消しておく。消せなくても
    yt_player.exe.config の loadFromRemoteSources が受け止める。
    戻り値は印を消せたファイル数。
    """
    removed = 0
    for base in dirs:
        if not base or not os.path.isdir(base):
            continue
        for root, _subdirs, files in walker(base):
            for name in files:
                if not name.lower().endswith(".dll"):
                    continue
                try:
                    remover(os.path.join(root, name)
                            + ":Zone.Identifier")
                    removed += 1
                except OSError:
                    pass
    return removed


def _frozen_dotnet_dirs():
    """exe版で .NET アセンブリが入っているフォルダ（_internal 配下）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return []
    return [
        os.path.join(meipass, "webview", "lib"),
        os.path.join(meipass, "pythonnet", "runtime"),
        os.path.join(meipass, "clr_loader"),
    ]


def _startup_error_hint(exc):
    """起動失敗の例外から、次の一手が分かる案内文を作る。"""
    text = f"{type(exc).__name__}: {exc}"
    if ("Python.Runtime" in text or "0x80131515" in text
            or "FileLoadException" in text):
        return ("同梱の .NET 部品（pythonnet / WebView2）が"
                "読み込めませんでした。ダウンロードした zip の"
                "ブロックが残っている可能性があります。zip を"
                "右クリック→プロパティ→「ブロックの解除」に"
                "チェックしてから展開し直すか、"
                "yt_player.exe と同じフォルダに "
                "yt_player.exe.config があるか確認してください。")
    return ("Edge / WebView2ランタイムが入っていない可能性が"
            "あります。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="YT-player login helper")
    parser.add_argument("--mode", choices=("login", "check"),
                        default="login")
    parser.add_argument("--profile",
                        default=os.path.join(BASE_DIR, "data",
                                             "webview2_profile"))
    parser.add_argument("--cookies",
                        default=os.path.join(BASE_DIR, "data",
                                             "cookies.txt"))
    parser.add_argument("--timeout", type=int, default=0,
                        help="制限時間（秒）。0ならモード既定値")
    parser.add_argument("--result-file", default=None,
                        help="結果メッセージの書き出し先（exe版用）")
    args = parser.parse_args(argv)
    global _RESULT_PATH
    _RESULT_PATH = args.result_file
    timeout = args.timeout or (25 if args.mode == "check" else 600)

    if sys.platform != "win32":
        _emit("このヘルパーはWindows専用です（WebView2でログインするため）。")
        return 2
    # clr（pythonnet）を読む前に、同梱アセンブリの MOTW を外す。
    # import webview 自体は clr を読まないが、順序を固定しておく。
    if getattr(sys, "frozen", False):
        unblock_dotnet_assemblies(_frozen_dotnet_dirs())
    try:
        import webview
    except ImportError:
        _emit("pywebviewが見つかりません。"
              "先に `py -m pip install -r requirements.txt` を実行してください。")
        return 2
    except Exception as e:  # noqa: BLE001 - 理由を本体ダイアログへ出す
        _emit(f"pywebviewの読み込みに失敗しました: "
              f"{type(e).__name__}: {e}")
        _emit(_startup_error_hint(e))
        return 2

    try:
        os.makedirs(args.profile, exist_ok=True)
        if args.mode == "check":
            window = webview.create_window(
                "YT-player ログイン状態を確認中…", START_URL,
                width=480, height=360, hidden=True)
        else:
            window = webview.create_window(
                "YouTubeログイン（YT-player）", START_URL,
                width=1100, height=800)
    except Exception as e:  # noqa: BLE001
        _emit(f"ログイン用ウィンドウを作れませんでした: "
              f"{type(e).__name__}: {e}")
        _emit(_startup_error_hint(e))
        return 2
    state = {"done": False, "ok": False}

    def finish(ok, message):
        if state["done"]:
            return
        state["done"] = True
        state["ok"] = ok
        _emit(message)
        try:
            window.destroy()
        except Exception:  # noqa: BLE001
            pass

    def poll():
        deadline = time.time() + timeout
        while not state["done"] and time.time() < deadline:
            time.sleep(1)
            try:
                url = window.get_current_url() or ""
            except Exception:  # noqa: BLE001
                continue
            host = (urlparse(url).hostname or "").lower()
            if host == "accounts.google.com":
                if args.mode == "check":
                    # check中にログイン画面へ飛んだら期限切れ
                    finish(False, "ログインの期限が切れているようです。")
                    return
                try:
                    page_text = window.evaluate_js(
                        "document.body ? "
                        "document.body.innerText.slice(0, 6000) : ''")
                except Exception:  # noqa: BLE001
                    page_text = ""
                if looks_blocked(page_text):
                    finish(False,
                           "Googleログインがブロックされた可能性のある"
                           "画面を検出しました。")
                    return
                continue
            if not is_youtube_url(url):
                continue
            try:
                cookie_list = cookie_list_from_jars(
                    window.get_cookies(), url)
            except Exception:  # noqa: BLE001 - 次のポーリングで再試行
                continue
            as_dict = {c["name"]: c["value"] for c in cookie_list}
            if yt_core.has_login_cookies(as_dict):
                try:
                    yt_core.write_cookies_netscape(args.cookies, cookie_list)
                except OSError as e:
                    finish(False, f"Cookieの保存に失敗しました: {e}")
                    return
                finish(True, "ログインCookieを取得して保存しました。")
                return
        if not state["done"]:
            if args.mode == "check":
                finish(False, "ログイン状態を確認できませんでした"
                              "（未ログインか期限切れ）。")
            else:
                finish(False, "制限時間内にログイン完了を確認できませんでした。")

    if args.mode == "login":
        _emit("YouTubeを開きます。右上の「ログイン」から"
              "普段どおりログインしてください。")
        _emit("ログイン後にyoutube.comへ戻ると、自動で閉じます。")
    threading.Thread(target=poll, daemon=True).start()
    try:
        webview.start(private_mode=False, storage_path=args.profile)
    except Exception as e:  # noqa: BLE001
        _emit(f"WebView2の起動に失敗しました: {type(e).__name__}: {e}")
        _emit(_startup_error_hint(e))
        return 2
    if not state["done"]:
        _emit("ウィンドウが閉じられました（ログイン未完了）。")
        return 1
    return 0 if state["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
