"""YT-player の自己アップデート処理（GUI に依存しない部分）。

nico-player の自動アップデートと同じ作法:
  - GitHub Releases の最新版を確認する
  - リリース本文の <!-- runtime-compat: N --> と手元の
    runtime_compat.txt が一致するときだけ軽量 zip
    （yt_player-update.zip）を使い、それ以外は全部入り zip を使う
  - zip をダウンロード・検証・展開し、本体終了後にフォルダを
    差し替えて新しい exe を起動する PowerShell ヘルパーを生成する
  - data/（設定・ログイン・履歴）と downloads/ は消さない

Qt を import しないので、GUI なしで単体テストできる。
通信は標準ライブラリ（urllib）だけを使う（requests を増やさない）。
リポジトリが非公開の間は、環境変数 YT_PLAYER_GITHUB_TOKEN が
あればそれで認証する（無ければ未認証。公開後は不要）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import yt_core

APP_EXE_NAME = "yt_player.exe"
GITHUB_REPO = "sepiosnatto/yt-player"
RELEASES_LATEST_URL = (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest")
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
TOKEN_ENV = "YT_PLAYER_GITHUB_TOKEN"

FULL_PACKAGE_NAME = "yt_player-windows-x64.zip"
UPDATE_PACKAGE_NAME = "yt_player-update.zip"

# 全部入り zip に必ず入っているもの（軽量 zip は exe だけ確かめる。
# _internal / libmpv / deno は既存インストールを再利用するため）
REQUIRED_FILES = (APP_EXE_NAME, "libmpv-2.dll", "deno.exe")
# 差し替えで絶対に消さないもの（ユーザーのデータ）
PRESERVE_DIRS = ("data", "downloads")

RUNTIME_COMPAT_VALUE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
RUNTIME_COMPAT_MARKER_RE = re.compile(
    r"<!--\s*runtime-compat\s*:\s*([A-Za-z0-9._-]+)\s*-->")
_SHA256_DIGEST_RE = re.compile(r"sha256:([0-9a-fA-F]{64})")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

WAIT_SECONDS = 30
CREATE_NO_WINDOW = 0x08000000
MAX_EXTRACTED_BYTES = 4 * 1024 * 1024 * 1024
MAX_EXTRACTED_ENTRIES = 20000
MAX_COMPRESSION_RATIO = 200


class UpdateError(Exception):
    """更新の準備・実行に失敗したとき（画面に出せる日本語メッセージ）。"""


class UpdateCancelled(UpdateError):
    """ユーザーがダウンロードを中止したとき。"""


class UpdateCheckError(UpdateError):
    """リリース確認に失敗したとき（status_code 付き）。"""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """アプリの基準フォルダ（exe 版は exe の隣、ソース版はスクリプトの隣）。"""
    return yt_core.app_base_dir(sys.executable, __file__, is_frozen())


# ------------------------------------------------------------------ 版判定

def parse_version(text):
    """'v0.4.1' / '0.4.1' / '0.4.1-beta.2' を比較用タプルにする。"""
    if text is None:
        return ()
    s = str(text).strip()
    if s[:1] in ("v", "V"):
        s = s[1:]
    s = re.split(r"[-+]", s, maxsplit=1)[0]
    parts = []
    for p in s.split("."):
        m = re.match(r"\d+", p.strip())
        if not m:
            break
        parts.append(int(m.group(0)))
    return tuple(parts)


def is_newer_version(latest, current):
    lv, cv = parse_version(latest), parse_version(current)
    if not lv or not cv:
        return False
    n = max(len(lv), len(cv))
    return lv + (0,) * (n - len(lv)) > cv + (0,) * (n - len(cv))


def _read_text_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def current_version(base_dir=None):
    """いま入っている版。更新ヘルパーが残す installed_version.txt が
    ソースの APP_VERSION より新しければそちらを使う（nico と同じ）。"""
    base = yt_core.APP_VERSION
    v = _read_text_file(os.path.join(base_dir or app_dir(),
                                     "installed_version.txt"))
    if re.fullmatch(r"\d+(?:\.\d+)*", v or "") and is_newer_version(v, base):
        return v
    return base


def installed_runtime_compat(base_dir=None):
    """手元の土台世代（runtime_compat.txt）。読めなければ ""。

    "" のときは軽量 zip を使わず全部入りに倒れる（安全側）。
    ソース実行ではリポジトリの runtime_compat.txt がそのまま読める。
    """
    value = _read_text_file(os.path.join(base_dir or app_dir(),
                                         "runtime_compat.txt"))
    return value if RUNTIME_COMPAT_VALUE_RE.fullmatch(value or "") else ""


def parse_runtime_compat(body):
    m = RUNTIME_COMPAT_MARKER_RE.search(body or "")
    return m.group(1) if m else ""


# ------------------------------------------------------- リリース情報の取得

def _github_token(env=None):
    env = os.environ if env is None else env
    return (env.get(TOKEN_ENV) or "").strip()


class _StripAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """別ホストへリダイレクトされたら Authorization を外す。

    非公開リポジトリのアセット取得は api.github.com から署名付き
    ストレージ URL へリダイレクトされるため、トークンを漏らさない。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_host = urllib.parse.urlsplit(req.full_url).hostname
            new_host = urllib.parse.urlsplit(newurl).hostname
            if old_host != new_host:
                new.remove_header("Authorization")
        return new


def _opener():
    return urllib.request.build_opener(_StripAuthOnCrossHostRedirect())


def _request(url, accept, env=None):
    headers = {"Accept": accept, "User-Agent": "yt-player"}
    token = _github_token(env)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def parse_release_payload(data):
    """GitHub Releases API の応答 dict を更新判定用の形に整える。"""
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateCheckError("GitHub の応答にリリース情報が入っていませんでした。")
    tag = str(data.get("tag_name") or "").strip()
    assets = {}
    other = None
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        browser_url = str(asset.get("browser_download_url") or "")
        api_url = str(asset.get("url") or "")
        if not name.lower().endswith(".zip") or not (browser_url or api_url):
            continue
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        digest = asset.get("digest")
        entry = {
            "name": name,
            "url": browser_url,
            "api_url": api_url,
            "size": size,
            "digest": digest.strip() if isinstance(digest, str) else "",
        }
        if name in (FULL_PACKAGE_NAME, UPDATE_PACKAGE_NAME):
            assets[name] = entry
        elif other is None or ("windows" in name.lower()
                               and "windows" not in other["name"].lower()):
            other = entry
    full = assets.get(FULL_PACKAGE_NAME) or other or {}
    update = assets.get(UPDATE_PACKAGE_NAME) or {}
    body = data.get("body") or ""
    return {
        "tag_name": tag,
        "version": tag[1:] if tag[:1] in ("v", "V") else tag,
        "name": data.get("name") or tag,
        "body": body,
        "html_url": data.get("html_url") or RELEASES_PAGE_URL,
        "published_at": data.get("published_at") or "",
        "zip_name": full.get("name", ""),
        "zip_url": full.get("url", ""),
        "zip_api_url": full.get("api_url", ""),
        "zip_size": full.get("size", 0),
        "zip_digest": full.get("digest", ""),
        "update_zip_name": update.get("name", ""),
        "update_zip_url": update.get("url", ""),
        "update_zip_api_url": update.get("api_url", ""),
        "update_zip_size": update.get("size", 0),
        "update_zip_digest": update.get("digest", ""),
        "runtime_compat": parse_runtime_compat(body),
    }


def fetch_latest_release(timeout=10, opener=None, env=None):
    """GitHub Releases の最新版を取得する。失敗は UpdateCheckError。"""
    opener = opener or _opener()
    req = _request(RELEASES_LATEST_URL,
                   "application/vnd.github+json", env=env)
    try:
        with opener.open(req, timeout=timeout) as res:
            payload = res.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateCheckError(
                "まだ公開中のリリースがありません（準備中または非公開）。",
                404) from e
        if e.code in (401, 403):
            raise UpdateCheckError(
                "GitHub のリリース情報にアクセスできませんでした"
                "（認証が必要か、回数制限に達した可能性）。", e.code) from e
        raise UpdateCheckError(
            f"GitHub からリリース情報を取得できませんでした（HTTP {e.code}）。",
            e.code) from e
    except (urllib.error.URLError, OSError, TimeoutError):
        raise UpdateCheckError(
            "GitHub に接続できませんでした。インターネット接続を"
            "確認して、もう一度お試しください。")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise UpdateCheckError("GitHub の応答を読み取れませんでした。")
    return parse_release_payload(data)


# --------------------------------------------------------- どちらの zip か

def _to_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def select_update_asset(release_info, local_runtime_compat):
    """使う zip を選ぶ。土台世代が一致するときだけ軽量 zip。

    マーカーが無い・値が違う・軽量 zip が無いときは全部入り（安全側）。
    全部入りも無いときは url="" の full を返し、呼び出し側で案内する。
    """
    info = release_info if isinstance(release_info, dict) else {}
    local = str(local_runtime_compat or "").strip()
    marker = str(info.get("runtime_compat") or "").strip()
    if (info.get("update_zip_url") or info.get("update_zip_api_url")) \
            and local and marker and marker == local:
        return {
            "kind": "update",
            "name": str(info.get("update_zip_name") or UPDATE_PACKAGE_NAME),
            "url": str(info.get("update_zip_url") or ""),
            "api_url": str(info.get("update_zip_api_url") or ""),
            "size": _to_int(info.get("update_zip_size")),
            "digest": str(info.get("update_zip_digest") or "").strip(),
            "runtime_compat": marker,
        }
    return {
        "kind": "full",
        "name": str(info.get("zip_name") or FULL_PACKAGE_NAME),
        "url": str(info.get("zip_url") or ""),
        "api_url": str(info.get("zip_api_url") or ""),
        "size": _to_int(info.get("zip_size")),
        "digest": str(info.get("zip_digest") or "").strip(),
        "runtime_compat": marker,
    }


STARTUP_ACTION_DIALOG = "dialog"   # 手動確認: 確認ダイアログ
STARTUP_ACTION_AUTO = "auto"       # exe + 自動更新ON: 確認なしで更新
STARTUP_ACTION_NOTICE = "notice"   # ソース版/設定OFF/zip無し: 通知だけ


def startup_update_action(manual, frozen, auto_enabled, asset=None):
    if manual:
        return STARTUP_ACTION_DIALOG
    if not frozen or not auto_enabled:
        return STARTUP_ACTION_NOTICE
    info = asset if isinstance(asset, dict) else {}
    if not (str(info.get("url") or "").strip()
            or str(info.get("api_url") or "").strip()):
        return STARTUP_ACTION_NOTICE
    return STARTUP_ACTION_AUTO


# ------------------------------------------------------------- zip の検証

def _zip_member_name(info):
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _safe_zip_target(root, name):
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_RE.match(normalized):
        return None
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(_DRIVE_RE.match(p) for p in parts):
        return None
    target = os.path.abspath(os.path.join(root, *parts))
    try:
        if os.path.commonpath([root, target]) != root:
            return None
    except ValueError:
        return None
    return target


def extract_zip(zip_path, dest_dir):
    """zip を展開する。危険なパスは無視、異常な膨張は止める。"""
    os.makedirs(dest_dir, exist_ok=True)
    root = os.path.abspath(dest_dir)
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_EXTRACTED_ENTRIES:
            raise UpdateError("zip の中身が多すぎます。ダウンロードし直してください。")
        declared = sum(max(i.file_size, 0) for i in infos)
        if declared > MAX_EXTRACTED_BYTES:
            raise UpdateError("zip の展開後サイズが大きすぎます。ダウンロードし直してください。")
        try:
            compressed = os.path.getsize(zip_path)
        except OSError:
            compressed = 0
        if (compressed > 0 and declared > 10 * 1024 * 1024
                and declared > compressed * MAX_COMPRESSION_RATIO):
            raise UpdateError("zip の圧縮率が異常です。ダウンロードし直してください。")
        written = 0
        for info in infos:
            name = _zip_member_name(info)
            target = _safe_zip_target(root, name)
            if target is None:
                continue
            if info.is_dir() or name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target) or root, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_EXTRACTED_BYTES:
                        raise UpdateError(
                            "zip の展開後サイズが大きすぎます。"
                            "ダウンロードし直してください。")
                    dst.write(chunk)
    return root


def _sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_downloaded_zip(zip_path, expected_size=0, expected_digest=""):
    """サイズ・SHA-256 digest（あれば）・zip として開けることを確かめる。"""
    try:
        actual = os.path.getsize(zip_path)
    except OSError as e:
        raise UpdateError(f"ダウンロードしたファイルが見つかりません: {e}") from e
    if actual <= 0:
        raise UpdateError("ダウンロードしたファイルが空です。もう一度お試しください。")
    if expected_size and actual != expected_size:
        raise UpdateError(
            f"ダウンロードしたファイルのサイズが合いません"
            f"（{actual} バイト、想定 {expected_size} バイト）。"
            "通信が途中で切れた可能性があります。もう一度お試しください。")
    m = _SHA256_DIGEST_RE.fullmatch(str(expected_digest or "").strip())
    if m:
        try:
            actual_digest = _sha256_of_file(zip_path)
        except OSError as e:
            raise UpdateError(f"ダウンロードしたファイルを読めません: {e}") from e
        if actual_digest != m.group(1).lower():
            raise UpdateError(
                "ダウンロードしたファイルのハッシュ（SHA-256）が"
                "リリース情報と合いません。通信が途中で切れたか、"
                "ファイルが差し替わった可能性があります。もう一度お試しください。")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            if not zf.infolist():
                raise UpdateError("zip の中身が空です。もう一度お試しください。")
    except zipfile.BadZipFile as e:
        raise UpdateError(
            "ダウンロードしたファイルが zip として開けません。"
            "もう一度お試しください。") from e


def find_package_root(extract_dir):
    """展開先から yt_player.exe のあるフォルダを探す（2階層まで）。"""
    extract_dir = os.path.abspath(extract_dir)
    if os.path.isfile(os.path.join(extract_dir, APP_EXE_NAME)):
        return extract_dir
    try:
        entries = sorted(os.listdir(extract_dir))
    except OSError:
        return None
    for name in entries:
        if name == "__MACOSX" or name.startswith("."):
            continue
        sub = os.path.join(extract_dir, name)
        if not os.path.isdir(sub):
            continue
        if os.path.isfile(os.path.join(sub, APP_EXE_NAME)):
            return sub
        try:
            sub_entries = sorted(os.listdir(sub))
        except OSError:
            continue
        for name2 in sub_entries:
            sub2 = os.path.join(sub, name2)
            if os.path.isdir(sub2) and os.path.isfile(
                    os.path.join(sub2, APP_EXE_NAME)):
                return sub2
    return None


def validate_package(root, kind="full"):
    """差し替えに必要なファイルの不足を返す。軽量 zip は exe だけ。"""
    files = (APP_EXE_NAME,) if kind == "update" else REQUIRED_FILES
    missing = []
    for f in files:
        path = os.path.join(root, f)
        if not os.path.isfile(path) or os.path.getsize(path) <= 0:
            missing.append(f)
    return missing


def package_runtime_compat(root, fallback=""):
    value = _read_text_file(os.path.join(root, "runtime_compat.txt"))
    if RUNTIME_COMPAT_VALUE_RE.fullmatch(value or ""):
        return value
    return (fallback or "").strip()


# ------------------------------------------------------- ダウンロードと準備

def download_asset(asset, dest_path, progress=None, cancel=None,
                   timeout=30, opener=None, env=None):
    """アセット zip をダウンロードする。

    トークンがあるときは API のアセット URL（非公開リポジトリでも
    取れる形）を優先し、無ければブラウザ用 URL を使う。
    progress(done, total) / cancel（threading.Event）対応。
    """
    token = _github_token(env)
    if token and asset.get("api_url"):
        url = asset["api_url"]
        accept = "application/octet-stream"
    else:
        url = asset.get("url") or asset.get("api_url") or ""
        accept = "application/octet-stream"
    if not url:
        raise UpdateError("配布用の zip が見つかりませんでした"
                          "（リリースに添付されていません）。")
    opener = opener or _opener()
    req = _request(url, accept, env=env)
    try:
        with opener.open(req, timeout=timeout) as res:
            try:
                total = int(res.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            done = 0
            with open(dest_path, "wb") as f:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateCancelled("ダウンロードを中止しました。")
                    chunk = res.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        try:
                            progress(done, total)
                        except Exception:
                            pass
    except UpdateCancelled:
        raise
    except Exception as e:
        raise UpdateError(f"ダウンロードに失敗しました: {e}") from e
    return dest_path


def prepare_update(release, work_dir=None, progress=None, cancel=None,
                   asset=None, local_runtime_compat=None, base_dir=None,
                   downloader=None):
    """zip 選択〜ダウンロード〜検証〜展開〜中身確認まで行う。"""
    release = release if isinstance(release, dict) else {}
    if asset is None:
        if local_runtime_compat is None:
            local_runtime_compat = installed_runtime_compat(base_dir)
        asset = select_update_asset(release, local_runtime_compat)
    kind = "update" if asset.get("kind") == "update" else "full"
    if not (asset.get("url") or asset.get("api_url")):
        raise UpdateError(
            "配布用の zip が見つかりませんでした（リリースに添付されていません）。")
    created = work_dir is None
    if created:
        work_dir = tempfile.mkdtemp(prefix="yt_update_")
    default_name = UPDATE_PACKAGE_NAME if kind == "update" else FULL_PACKAGE_NAME
    zip_name = os.path.basename(str(asset.get("name") or default_name))
    zip_path = os.path.join(work_dir, zip_name or default_name)
    try:
        if downloader is not None:
            downloader(asset, zip_path, progress=progress, cancel=cancel)
        else:
            download_asset(asset, zip_path, progress=progress, cancel=cancel)
        if cancel is not None and cancel.is_set():
            raise UpdateCancelled("ダウンロードを中止しました。")
        verify_downloaded_zip(zip_path, _to_int(asset.get("size")),
                              str(asset.get("digest") or ""))
        pkg_dir = extract_zip(zip_path, os.path.join(work_dir, "pkg"))
        root = find_package_root(pkg_dir)
        if not root:
            raise UpdateError("zip の中に yt_player.exe が見つかりませんでした。")
        missing = validate_package(root, kind)
        if missing:
            raise UpdateError("zip の中身が足りません: " + ", ".join(missing))
        runtime_compat = package_runtime_compat(
            root, asset.get("runtime_compat") if kind == "update" else "")
    except Exception:
        if created:
            shutil.rmtree(work_dir, ignore_errors=True)
        raise
    return {
        "work_dir": work_dir,
        "zip_path": zip_path,
        "package_root": root,
        "target_dir": os.path.abspath(base_dir or app_dir()),
        "pid": os.getpid(),
        "asset": asset,
        "runtime_compat": runtime_compat,
    }


# --------------------------------------------------- 差し替えヘルパー（PS）

def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _find_powershell():
    if os.name != "nt":
        return "powershell"
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    cand = os.path.join(system_root, "System32", "WindowsPowerShell",
                        "v1.0", "powershell.exe")
    if os.path.isfile(cand):
        return cand
    return shutil.which("powershell") or cand


def build_update_script(target_dir, package_root, pid, work_dir=None,
                        log_path=None, version="", runtime_compat="",
                        replace_internal=None):
    """差し替えて新しい exe を起動する PowerShell スクリプトを書き出す。

    軽量 zip（_internal 無し）のときは既存の _internal・libmpv・deno に
    触らない。全部入りのときは旧 _internal と exe/dll/deno を退避し、
    新版がすぐ落ちたら旧版へ戻す。data/ と downloads/ は常に除外。
    """
    target_dir = os.path.abspath(target_dir)
    package_root = os.path.abspath(package_root)
    if replace_internal is None:
        replace_internal = os.path.isdir(
            os.path.join(package_root, "_internal"))
    if log_path is None:
        log_path = os.path.join(tempfile.gettempdir(),
                                "yt_player_update.log")
    script_path = os.path.join(tempfile.gettempdir(),
                               f"yt_player_update_{int(pid)}.ps1")
    preserve_dirs = ", ".join(
        _ps_quote(os.path.join(target_dir, d)) for d in PRESERVE_DIRS)
    work_line = _ps_quote(work_dir) if work_dir else "$null"
    version_line = _ps_quote(version) if version else "$null"
    compat_line = _ps_quote(runtime_compat) if runtime_compat else "$null"
    replace_line = "$true" if replace_internal else "$false"

    script = f"""# YT-player auto update helper (generated by the app)
$ErrorActionPreference = 'Stop'
$TargetDir = {_ps_quote(target_dir)}
$SourceDir = {_ps_quote(package_root)}
$WorkDir = {work_line}
$AppPid = {int(pid)}
$LogPath = {_ps_quote(log_path)}
$ExeName = {_ps_quote(APP_EXE_NAME)}
$NewVersion = {version_line}
$NewRuntimeCompat = {compat_line}
$ReplaceInternal = {replace_line}
$PreserveDirs = @({preserve_dirs})
$BackupDir = Join-Path $TargetDir '_internal.old-update'
$RootBackups = @($ExeName, 'libmpv-2.dll', 'deno.exe')

function Write-Log([string]$Message) {{
    try {{
        $line = '[{{0}}] {{1}}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
        Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
    }} catch {{ }}
}}

function Start-App {{
    try {{
        $exe = Join-Path $TargetDir $ExeName
        if (Test-Path -LiteralPath $exe) {{
            $proc = Start-Process -FilePath $exe -WorkingDirectory $TargetDir -PassThru
            Write-Log "started $exe (pid=$($proc.Id))"
            return $proc
        }}
    }} catch {{
        Write-Log "failed to start app: $($_.Exception.Message)"
    }}
    return $null
}}

function Restore-Backup {{
    try {{
        if ($ReplaceInternal -and (Test-Path -LiteralPath $BackupDir)) {{
            $internalDir = Join-Path $TargetDir '_internal'
            if (Test-Path -LiteralPath $internalDir) {{
                Remove-Item -LiteralPath $internalDir -Recurse -Force -ErrorAction SilentlyContinue
            }}
            Move-Item -LiteralPath $BackupDir -Destination $internalDir -Force
            Write-Log 'restored _internal from backup'
        }}
        foreach ($name in $RootBackups) {{
            $backup = Join-Path $TargetDir ($name + '.old-update')
            if (Test-Path -LiteralPath $backup) {{
                $path = Join-Path $TargetDir $name
                if (Test-Path -LiteralPath $path) {{
                    Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
                }}
                Move-Item -LiteralPath $backup -Destination $path -Force
                Write-Log "restored $name from backup"
            }}
        }}
    }} catch {{
        Write-Log "restore failed: $($_.Exception.Message)"
    }}
}}

Write-Log '--- update helper start ---'
Write-Log "target=$TargetDir"
Write-Log "source=$SourceDir"
Write-Log "replace _internal=$ReplaceInternal"

try {{
    $deadline = (Get-Date).AddSeconds({WAIT_SECONDS})
    while ((Get-Date) -lt $deadline) {{
        if (-not (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {{ break }}
        Start-Sleep -Milliseconds 300
    }}
    if (Get-Process -Id $AppPid -ErrorAction SilentlyContinue) {{
        Write-Log 'app is still running; stopping it'
        Stop-Process -Id $AppPid -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }}
    Write-Log 'app stopped'

    $internalDir = Join-Path $TargetDir '_internal'
    if ($ReplaceInternal -and (Test-Path -LiteralPath $internalDir)) {{
        if (Test-Path -LiteralPath $BackupDir) {{
            Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
        }}
        Move-Item -LiteralPath $internalDir -Destination $BackupDir -Force
        Write-Log 'old _internal moved to _internal.old-update'
    }}
    foreach ($name in $RootBackups) {{
        # exe は軽量更新でも差し替えるので常に退避する。
        # dll / deno は全部入りのときだけ退避する。
        if (($name -ne $ExeName) -and (-not $ReplaceInternal)) {{ continue }}
        $path = Join-Path $TargetDir $name
        $backup = Join-Path $TargetDir ($name + '.old-update')
        if (Test-Path -LiteralPath $path) {{
            if (Test-Path -LiteralPath $backup) {{
                Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
            }}
            Move-Item -LiteralPath $path -Destination $backup -Force
            Write-Log "old $name moved to backup"
        }}
    }}

    $robocopyArgs = @(
        $SourceDir, $TargetDir,
        '/E', '/IS', '/IT', '/R:3', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP'
    )
    foreach ($d in $PreserveDirs) {{ $robocopyArgs += @('/XD', $d) }}
    & robocopy @robocopyArgs | Out-Null
    $rc = $LASTEXITCODE
    Write-Log "robocopy exit=$rc"
    if ($null -eq $rc) {{ throw 'robocopy not found' }}
    if ($rc -ge 8) {{ throw "robocopy failed (exit $rc)" }}

    $newExe = Join-Path $TargetDir $ExeName
    if (-not (Test-Path -LiteralPath $newExe)) {{
        throw "$ExeName not found after copy"
    }}
    if ((Get-Item -LiteralPath $newExe).Length -le 0) {{
        throw "$ExeName is empty after copy"
    }}

    $proc = Start-App
    if ($null -eq $proc) {{ throw 'failed to start new version' }}
    $aliveDeadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $aliveDeadline) {{
        if ($proc.HasExited) {{ throw "new version exited immediately (code $($proc.ExitCode))" }}
        Start-Sleep -Milliseconds 300
        $proc.Refresh()
    }}
    if ($proc.HasExited) {{ throw "new version exited immediately (code $($proc.ExitCode))" }}
    Write-Log 'new version is running; removing backups'
    if (Test-Path -LiteralPath $BackupDir) {{
        Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
    }}
    foreach ($name in $RootBackups) {{
        $backup = Join-Path $TargetDir ($name + '.old-update')
        if (Test-Path -LiteralPath $backup) {{
            Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
        }}
    }}
    if ($NewVersion) {{
        try {{
            Set-Content -LiteralPath (Join-Path $TargetDir 'installed_version.txt') -Value $NewVersion -Encoding ASCII
            Write-Log "wrote installed_version.txt ($NewVersion)"
        }} catch {{
            Write-Log "version file failed: $($_.Exception.Message)"
        }}
    }}
    if ($NewRuntimeCompat) {{
        try {{
            Set-Content -LiteralPath (Join-Path $TargetDir 'runtime_compat.txt') -Value $NewRuntimeCompat -Encoding ASCII
            Write-Log "wrote runtime_compat.txt ($NewRuntimeCompat)"
        }} catch {{
            Write-Log "runtime compat file failed: $($_.Exception.Message)"
        }}
    }}
    Write-Log 'update completed'
}} catch {{
    Write-Log "update failed: $($_.Exception.Message)"
    Restore-Backup
    try {{
        $ws = New-Object -ComObject WScript.Shell
        $ws.Popup("アップデートに失敗しました。`n$($_.Exception.Message)`n`nログ: $LogPath", 20, 'YT-player アップデート', 48) | Out-Null
    }} catch {{ }}
    $null = Start-App
}} finally {{
    Start-Sleep -Seconds 1
    if ($WorkDir) {{
        try {{ Remove-Item -LiteralPath $WorkDir -Recurse -Force }} catch {{ }}
    }}
    try {{ Remove-Item -LiteralPath $PSCommandPath -Force }} catch {{ }}
}}
"""
    with open(script_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(script)
    return script_path


def launch_update_helper(script_path):
    if os.name != "nt":
        raise UpdateError("自動アップデートは Windows 版でのみ使えます。")
    cmd = [_find_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-WindowStyle", "Hidden", "-File", script_path]
    try:
        return subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW,
                                cwd=tempfile.gettempdir(), close_fds=True)
    except Exception as e:
        raise UpdateError(f"更新プログラムを起動できませんでした: {e}") from e


def apply_update(release, progress=None, cancel=None, asset=None,
                 local_runtime_compat=None, base_dir=None):
    """ダウンロード〜ヘルパー起動まで（呼び出し側はこのあと終了する）。"""
    info = prepare_update(release, progress=progress, cancel=cancel,
                          asset=asset,
                          local_runtime_compat=local_runtime_compat,
                          base_dir=base_dir)
    try:
        script = build_update_script(
            info["target_dir"], info["package_root"], info["pid"],
            work_dir=info["work_dir"],
            version=str(release.get("version") or ""),
            runtime_compat=info.get("runtime_compat") or "")
        proc = launch_update_helper(script)
    except Exception:
        shutil.rmtree(info["work_dir"], ignore_errors=True)
        raise
    info["script_path"] = script
    info["process"] = proc
    return info
