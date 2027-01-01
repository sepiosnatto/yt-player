"""YouTube用簡易再生ツール: GUI非依存のコアロジック。

PySide6 / yt-dlp / libmpv に依存しない部分だけを置く。
（検索結果のShorts判定、RSSパース、履歴・設定の保存、字幕パース、
フォーマット選択、EDL組み立てなど。単体テスト対象）
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone

APP_NAME = "YT-player"
# 段階3完了＋仕上げ（ダウンロード・exe化等）で 0.4.0。
# リリースタグ（v0.4.0 等）とそろえること。表示は設定→アプリ情報。
APP_VERSION = "0.4.5"


def app_base_dir(executable, file_path, frozen):
    """アプリの基準フォルダ（data/・downloads/・tools/ の置き場所）。

    ソース実行では youtube_player.py と同じフォルダ。PyInstaller の
    exe（onedir）では __file__ が _internal/ の中を指すため、exe 自体と
    同じフォルダを使う（nico-player と同じ考え方。data 等を _internal の
    中に作らない／軽量更新で消えないようにするため）。
    """
    if frozen:
        return os.path.dirname(os.path.abspath(executable))
    return os.path.dirname(os.path.abspath(file_path))


def app_icon_candidates(base_dir, script_dir=None, meipass=None):
    """ウィンドウアイコン（assets/app_icon.png）の候補パスを優先順に返す。

    exe版では置き場所が3か所あり得るため、全部見る:
      1. exe の隣（base_dir/assets/）… 軽量更新 zip にも入れる置き場所。
         _internal を再利用する軽量更新でもアイコンが届く。
      2. PyInstaller の展開先（sys._MEIPASS/assets/）… spec の datas。
      3. youtube_player.py と同じフォルダ（script_dir/assets/）…
         ソース実行。frozen では _internal/assets/ と同じになる。
    重複は取り除く。実在確認は呼び出し側（exists を渡す形にしないのは、
    QIcon 側で null 判定もするため）。
    """
    candidates = []
    for root in (base_dir, meipass, script_dir):
        if not root:
            continue
        path = os.path.join(root, "assets", "app_icon.png")
        if path not in candidates:
            candidates.append(path)
    return candidates


def bundled_deno_path(base_dir, exists=os.path.isfile):
    """アプリフォルダに同梱した deno 実行ファイル。無ければ None。

    exe版は全部入り zip のルートに deno.exe を置く（SABR中継と
    yt-dlp の JS チャレンジ解決の両方に使う）。tools/ 配下も見る。
    """
    for rel in ("deno.exe", "deno",
                os.path.join("tools", "deno.exe"),
                os.path.join("tools", "deno")):
        cand = os.path.join(base_dir, rel)
        if exists(cand):
            return cand
    return None


def login_helper_command(executable, frozen, helper_path, mode,
                         profile_dir, cookies_path, result_path=None):
    """ログイン用ヘルパーの起動コマンド（引数リスト）を組み立てる。

    ソース実行では login_helper.py を別プロセスで起動する。exe版では
    Python が無いため、同じ exe を --login-helper 付きで再起動し、
    本体入口でヘルパーとして振る舞わせる（別 exe を増やさず、
    軽量更新 zip も exe 1つで済む）。
    result_path は結果メッセージの書き出し先（--noconsole の exe では
    stdout が当てにならないため、ファイルでも受け取る）。
    """
    if frozen:
        cmd = [executable, "--login-helper"]
    else:
        cmd = [executable, helper_path]
    cmd += ["--mode", mode,
            "--profile", profile_dir,
            "--cookies", cookies_path]
    if result_path:
        cmd += ["--result-file", result_path]
    return cmd


def login_helper_result_message(stdout, stderr, result_text, returncode):
    """ログイン用ヘルパーの結果メッセージを組み立てる。

    本体は stdout / 結果ファイルのどちらかで受け取るが、子プロセスが
    例外で落ちた場合は理由が stderr にしか無い（以前は捨てていて、
    ダイアログに理由が出なかった）。失敗時は stderr の末尾も添える。
    署名付きURL等が混ざっても伏せる。
    """
    message = (result_text or "").strip() or (stdout or "").strip()
    err = (stderr or "").strip()
    if returncode != 0 and err and err not in message:
        tail = err[-1500:]
        message = f"{message}\n{tail}" if message else tail
    if not message and returncode != 0:
        message = f"（終了コード {returncode}、詳細なし）"
    # ダイアログで読めるよう改行は残し、行ごとに伏せる
    return "\n".join(
        mask_ytdl_log_text(line, max_len=1000)
        for line in message.splitlines())

# ---------------------------------------------------------------- 設定

DEFAULT_SETTINGS = {
    "quality_cap": 1080,            # 画質上限（縦ピクセル）
    "codec_pref": "vp9",            # "vp9" | "avc" | "av1"
    "shorts_loop": True,            # Shorts自動ループ
    # 連続再生（リスト内の次の動画／曲へ自動で進む）。
    # "auto": 再生リスト／Musicキューなど明示的なリストからの
    #         再生だけ次へ進み、おすすめ・検索・履歴等は1本で止まる
    # "always": どのリストからでも次へ進む（従来の動き）
    # "never": 1本で止まる
    # 手動の次へ／前へはどれでも効き、リピート1曲とShortsループ
    # （どちらも同じ1本の繰り返し）は優先する。
    "continuous_mode": "auto",
    "search_include_shorts": False,  # 検索でShortsを含める既定値
    "subtitle_lang": "ja",          # 字幕の優先言語
    "cc_on": False,                  # 字幕表示ON/OFF（次回起動へ引き継ぐ）
    "subtitle_font_size": 16,       # 字幕バーのフォントサイズ(pt)
    "theme": "dark",                # "dark" | "light"
    "always_on_top": False,
    # 分離パネルの追従（nico-playerのマグネット）。ONの間、分離した
    # 右パネルがメインウィンドウの右横に吸着して付いてくる。
    "panel_magnet": True,
    "volume": 80,
    "speed": 1.0,
    # Premium判定の上書き: "auto" | "premium" | "non_premium"
    "premium_override": "auto",
    # ブランドアカウント（複数チャンネル）選択。空文字は既定の
    # チャンネル（onBehalfOfUserを付けない）。複数チャンネルが
    # あるときだけ設定画面に選択UIが出る。ログイン切り替えで
    # 一覧に無いIDになったら取得時に自動で空へ戻す。
    "brand_account_id": "",
    "sponsorblock_enabled": True,    # SponsorBlock自動スキップ
    # 既定はスポンサー系のみ（intro/outro等は本編の味付けを消しやすい）
    "sponsorblock_categories": ["sponsor", "selfpromo"],
    # PO Token provider（bgutil script）。生成スクリプトが
    # tools/ 配下に取得済みのときだけ実際に有効になる。
    "pot_enabled": False,
    # SABR中継（Denoサイドカー）。依存取得済み＋ログイン済みの
    # ときだけ実際に有効になる。失敗時は従来経路へ自動で戻る。
    "sabr_enabled": True,
    # 切り分け用詳細ログ。既定OFFで、エラーと最小限の状態だけ出す。
    # 環境変数 YT_PLAYER_VERBOSE_LOG が設定されていればそちらを優先。
    "verbose_log": False,
    # アプリ内アップデート（nico-playerと同じ既定: どちらもON）。
    # check がOFFなら起動時の確認自体が走らず、auto も働かない。
    # ソース実行では確認と通知だけで、差し替えはしない。
    "check_updates_on_startup": True,
    "auto_update_on_startup": True,
}

# 設定画面で選択式（トグルボタン）にする項目の選択肢（表示名, 保存値）。
# 保存値は従来のプルダウン時代と同じで、設定JSONの形式は変えない。
SETTING_CHOICES = {
    "theme": (("ライト", "light"), ("ダーク", "dark")),
    "quality_cap": tuple((f"{q}p", q)
                         for q in (360, 480, 720, 1080, 1440, 2160)),
    "codec_pref": (("VP9優先", "vp9"), ("H.264優先", "avc"),
                   ("AV1優先", "av1")),
    "premium_override": (("自動判定", "auto"), ("Premium", "premium"),
                         ("非Premium", "non_premium")),
    "subtitle_lang": (("日本語", "ja"), ("英語", "en"),
                      ("韓国語", "ko"), ("中国語", "zh")),
    "continuous_mode": (("自動（リストのみ）", "auto"),
                        ("常時", "always"), ("なし", "never")),
}


def setting_choice_value(key, value):
    """選択式設定の値を選択肢内のものに寄せる（不正値は既定値）。"""
    choices = SETTING_CHOICES.get(key) or ()
    for _label, choice in choices:
        if value == choice:
            return choice
    return DEFAULT_SETTINGS.get(key)


def load_settings(path):
    """設定JSONを読む。壊れていたら既定値に落とす（空で上書きしない）。"""
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for key in DEFAULT_SETTINGS:
                if key in data:
                    settings[key] = data[key]
            # 旧 continuous_playback（真偽値）からの移行
            if "continuous_mode" not in data \
                    and "continuous_playback" in data:
                settings["continuous_mode"] = (
                    "always" if data["continuous_playback"] else "never")
            # 字幕ON/OFFは真偽値だけ受け付ける（壊れた値は既定のON）
            if not isinstance(settings.get("cc_on"), bool):
                settings["cc_on"] = DEFAULT_SETTINGS["cc_on"]
    except (OSError, ValueError):
        pass
    return settings


def save_settings(path, settings):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 履歴

class HistoryStore:
    """視聴履歴（手元保存、JSON）。新しい順に保持する。"""

    MAX_ITEMS = 300

    def __init__(self, path):
        self.path = path
        self.items = []
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                self.items = [d for d in data if isinstance(d, dict) and d.get("id")]
        except (OSError, ValueError):
            self.items = []

    def record(self, video_id, title, channel, url, position=0.0,
               duration=0.0, is_shorts=False, is_live=False, published=""):
        if not video_id:
            return
        # 再記録時に投稿日が取れなければ、前に残したものを消さない。
        # 既存履歴（published無し）もそのまま読める。
        old = self.get(video_id) or {}
        self.items = [d for d in self.items if d.get("id") != video_id]
        self.items.insert(0, {
            "id": video_id,
            "title": title or "",
            "channel": channel or "",
            "url": url or f"https://www.youtube.com/watch?v={video_id}",
            "position": float(position or 0.0),
            "duration": float(duration or 0.0),
            "is_shorts": bool(is_shorts),
            "is_live": bool(is_live),
            "published": published or old.get("published") or "",
        })
        self.items = self.items[: self.MAX_ITEMS]
        self.save()

    def update_position(self, video_id, position, duration=None):
        for d in self.items:
            if d.get("id") == video_id:
                d["position"] = float(position or 0.0)
                if duration:
                    d["duration"] = float(duration)
                break
        self.save()

    def get(self, video_id):
        for d in self.items:
            if d.get("id") == video_id:
                return d
        return None

    def save(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


def resume_position(item):
    """続きから再生の開始位置。ほぼ見終わっていたら0（最初から）。"""
    if not item:
        return 0.0
    pos = float(item.get("position") or 0.0)
    dur = float(item.get("duration") or 0.0)
    if pos < 10:
        return 0.0
    if dur > 0 and pos > dur - 15:
        return 0.0
    return pos


# ---------------------------------------------------------------- Shorts判定

SHORTS_MAX_SECONDS = 180  # 2024年10月以降、Shortsは最長3分


def is_shorts_entry(entry):
    """検索結果・RSS等のエントリがShortsらしいか判定する。

    URLに /shorts/ があれば確定。寸法が分かる場合は
    「3分以内かつ正方形または縦型」で判定する。
    寸法不明で長さだけ分かる場合は判定しない（通常動画を誤判定しない）。
    """
    if not entry:
        return False
    for key in ("url", "webpage_url", "original_url"):
        value = entry.get(key) or ""
        if "/shorts/" in value:
            return True
    duration = entry.get("duration")
    width = entry.get("width")
    height = entry.get("height")
    if duration is not None and width and height:
        return duration <= SHORTS_MAX_SECONDS and height >= width
    return False


def video_id_from_url(url):
    if not url:
        return None
    m = re.search(r"(?:v=|/shorts/|/live/|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


def is_shorts_url(url):
    return bool(url) and "/shorts/" in url


# ---------------------------------------------------------------- チャンネル / RSS

_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


def normalize_channel_id(text):
    """チャンネルID入力を正規化する。URL貼り付けにも対応。だめならNone。"""
    if not text:
        return None
    text = text.strip()
    if _CHANNEL_ID_RE.match(text):
        return text
    m = re.search(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})", text)
    if m:
        return m.group(1)
    return None


def uploads_playlist_id(channel_id, kind="videos"):
    """チャンネルのアップロード系プレイリストIDを作る（非公式）。

    kind: "videos"=通常動画のみ(UULF) / "shorts"=Shortsのみ(UUSH)
          / "live"=ライブのみ(UULV) / "all"=全部(UU)
    """
    if not channel_id or not channel_id.startswith("UC"):
        return None
    prefix = {"videos": "UULF", "shorts": "UUSH", "live": "UULV", "all": "UU"}[kind]
    return prefix + channel_id[2:]


def rss_url_for_channel(channel_id, kind="videos"):
    pid = uploads_playlist_id(channel_id, kind)
    if not pid:
        return None
    return f"https://www.youtube.com/feeds/videos.xml?playlist_id={pid}"


_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_MEDIA = "{http://search.yahoo.com/mrss/}"


def parse_rss(xml_text):
    """YouTubeチャンネルRSS（Atom）をパースして動画リストを返す。"""
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    feed_title = ""
    title_el = root.find(f"{_ATOM}title")
    if title_el is not None and title_el.text:
        feed_title = title_el.text.strip()
    for entry in root.findall(f"{_ATOM}entry"):
        vid_el = entry.find(f"{_YT}videoId")
        title_el = entry.find(f"{_ATOM}title")
        pub_el = entry.find(f"{_ATOM}published")
        author_el = entry.find(f"{_ATOM}author/{_ATOM}name")
        video_id = vid_el.text.strip() if vid_el is not None and vid_el.text else ""
        if not video_id:
            continue
        items.append({
            "id": video_id,
            "title": title_el.text.strip() if title_el is not None and title_el.text else "",
            "channel": (author_el.text.strip()
                        if author_el is not None and author_el.text else feed_title),
            "published": pub_el.text.strip() if pub_el is not None and pub_el.text else "",
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "duration": None,
        })
    return items


# ---------------------------------------------------------------- フォーマット選択

_CODEC_RANK = {
    "vp9": {"vp9": 0, "vp09": 0, "avc1": 1, "av01": 2},
    "avc": {"avc1": 0, "vp9": 1, "vp09": 1, "av01": 2},
    "av1": {"av01": 0, "vp9": 1, "vp09": 1, "avc1": 2},
}


def _codec_family(vcodec):
    v = (vcodec or "").lower()
    for fam in ("vp09", "vp9", "avc1", "av01"):
        if v.startswith(fam):
            return fam
    return v


def is_premium_format(fmt):
    """Premium enhanced bitrate形式かどうか（format_note等から判定）。"""
    note = " ".join(str(fmt.get(k) or "") for k in
                    ("format_note", "format", "quality_label")).lower()
    return "premium" in note


VIDEO_PROTO_ENV = "YT_PLAYER_VIDEO_PROTO"
PREFER_HTTPS_ENV = "YT_PLAYER_PREFER_HTTPS_VIDEO"


def video_proto_pref(env=None):
    """映像プロトコルの明示設定を環境変数から読む。

    YT_PLAYER_VIDEO_PROTO=https / m3u8 で明示指定できる。
    YT_PLAYER_PREFER_HTTPS_VIDEO=1 は https 明示の別名。
    未指定・知らない値のときは "auto"（既定）。
    "auto" では音声候補に合わせて映像のプロトコルを自動で揃える
    （音声に m3u8 があれば m3u8、無ければ https）。
    戻り値は "auto" | "m3u8" | "https"。
    """
    if env is None:
        env = os.environ
    proto = (env.get(VIDEO_PROTO_ENV) or "").strip().lower()
    if proto in ("https", "http", "dash"):
        return "https"
    if proto in ("m3u8", "hls"):
        return "m3u8"
    flag = (env.get(PREFER_HTTPS_ENV) or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return "https"
    return "auto"


def _audio_track_formats(info):
    """プロトコル判定に使う音声側のフォーマットを返す。

    音声単体（acodecあり・vcodecなし）があればそれを使い、
    無ければ音声付きの一体型フォーマットを見る。
    """
    formats = [f for f in (info or {}).get("formats") or []
               if f.get("acodec") not in (None, "none") and f.get("url")]
    audio_only = [f for f in formats if f.get("vcodec") in (None, "none")]
    return audio_only or formats


def audio_has_m3u8(info):
    """音声側の候補に m3u8（HLS）プロトコルのものがあるか。"""
    return any("m3u8" in (f.get("protocol") or "")
               for f in _audio_track_formats(info))


def resolve_video_proto(info, pref=None, env=None):
    """映像プロトコルの優先先と、ログ用の説明を返す。

    pref が "auto"（または None で環境変数も未指定）のときは
    音声側に合わせる: 音声に m3u8 があれば "m3u8"、
    音声候補があって m3u8 が無ければ "https"。
    音声側の候補が分からないときは従来どおり "m3u8"。
    pref / 環境変数の明示指定は "auto" より優先する。
    戻り値は (proto, desc)。proto は "m3u8" | "https"、
    desc は "auto -> https (audio has no m3u8)" や
    "https (env YT_PLAYER_VIDEO_PROTO='https')" のような表示用文字列。
    """
    explicit_arg = pref is not None
    if pref is None:
        pref = video_proto_pref(env)
    p = str(pref).strip().lower()
    if p in ("https", "http", "dash"):
        proto = "https"
    elif p in ("m3u8", "hls"):
        proto = "m3u8"
    else:
        audio_formats = _audio_track_formats(info)
        if not audio_formats:
            return "m3u8", "auto -> m3u8 (no audio candidates)"
        if any("m3u8" in (f.get("protocol") or "") for f in audio_formats):
            return "m3u8", "auto -> m3u8"
        return "https", "auto -> https (audio has no m3u8)"
    if explicit_arg:
        source = "explicit"
    else:
        if env is None:
            env = os.environ
        raw_proto = (env.get(VIDEO_PROTO_ENV) or "").strip()
        raw_flag = (env.get(PREFER_HTTPS_ENV) or "").strip()
        if raw_proto:
            source = f"env {VIDEO_PROTO_ENV}={raw_proto!r}"
        elif raw_flag:
            source = f"env {PREFER_HTTPS_ENV}={raw_flag!r}"
        else:
            source = "explicit"
    return proto, f"{proto} ({source})"


PLAYER_CLIENT_ENV = "YT_PLAYER_CLIENT"
# 通常再生で使う youtube:player_client の既定値。
# tv_downgraded 単体だと yt-dlp の既定（複数クライアント）より deno の
# 実行が1回で済み、取得候補（画質・形式）は実機比較で同一だった。
DEFAULT_PLAYER_CLIENTS = ("tv_downgraded",)


def player_clients_pref(env=None):
    """yt-dlp の youtube:player_client を環境変数から読む。

    YT_PLAYER_CLIENT が未設定なら DEFAULT_PLAYER_CLIENTS（tv_downgraded）を返す。
    YT_PLAYER_CLIENT=tv_downgraded のように1つ、または
    YT_PLAYER_CLIENT=web,tv のようにカンマ区切りで複数指定できる。
    各項目は前後の空白を除き、空の項目は捨てる。
    "default" / "auto"（大文字小文字不問）または空文字・空白のみなら
    []（yt-dlp の既定のままにする逃げ道）。
    """
    if env is None:
        env = os.environ
    if PLAYER_CLIENT_ENV not in env:
        return list(DEFAULT_PLAYER_CLIENTS)
    raw = env.get(PLAYER_CLIENT_ENV) or ""
    text = str(raw).strip()
    if text.lower() in ("", "default", "auto"):
        return []
    return [c.strip() for c in text.split(",") if c.strip()]


# ---- PO Token provider（bgutil-ytdlp-pot-provider、scriptモード） ----
#
# yt-dlp公式PO Token Guideの要点:
# - GVS PO Tokenが要求されるのは web / web_safari / mweb / web_music /
#   web_creator 等のWeb系クライアント。tv 系・android_vr は要求されない。
# - 推奨構成は「mweb クライアントへ GVS PO Token を供給する」形。
#   web は SABR 形式のみのため使わない。
# つまり既定の tv_downgraded のままプラグインを入れても、トークンは
# 要求されず生成もされない（ログに Generating 行が出ない）。
# POT有効時は player_client を mweb 単体へ切り替える。複数クライアント
# 混在だと、形式選択がトークンの付いていない側のURLを掴みうるため。
# なお実機（2027-01-01）では mweb でも SABR-only 実験に当たり、
# トークン生成成功でも 360p 一体形式しか残らなかった。Guide 上
# GVS トークンが効く代替は web_safari（HLS はトークン不要で
# SABR-only の web と同系）・web_music 等で、web_embedded / tv 系は
# トークン自体が要求されず帯域制限対策にならない。よってクライアントは
# mweb のまま、結果が不十分なら従来経路へ戻す（pot_fallback_reason）。
POT_ENV = "YT_PLAYER_POT"
POT_HOME_ENV = "YT_PLAYER_POT_HOME"
POT_CLIENTS = ("mweb",)
# tools/fetch_pot_provider.py が取得する生成スクリプトの置き場所
# （アプリフォルダからの相対。リポジトリには入れない）。
POT_SERVER_REL = os.path.join(
    "tools", "bgutil-ytdlp-pot-provider", "server")


def pot_enabled_pref(setting=True, env=None):
    """POTを使うかどうか。環境変数 YT_PLAYER_POT が設定値より優先。

    "0"/"false"/"off"/"no" で無効、"1"/"true"/"on"/"yes" で有効。
    それ以外・未設定なら設定値（既定 True）に従う。
    実際に効くのは生成スクリプトが取得済みのときだけ
    （pot_server_home が None なら従来経路のまま）。
    """
    if env is None:
        env = os.environ
    raw = str(env.get(POT_ENV) or "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "on", "yes"):
        return True
    return bool(setting)


def pot_server_home(base_dir, env=None, exists=os.path.exists):
    """bgutil生成スクリプトの server フォルダを返す。無ければ None。

    YT_PLAYER_POT_HOME で明示指定できる（server フォルダそのものを指す）。
    既定は <base_dir>/tools/bgutil-ytdlp-pot-provider/server。
    src/generate_once.ts と node_modules の両方があるときだけ有効とみなす
    （取得途中の半端な状態で有効化しないため）。
    """
    if env is None:
        env = os.environ
    override = str(env.get(POT_HOME_ENV) or "").strip()
    home = (os.path.expanduser(override) if override
            else os.path.join(base_dir, POT_SERVER_REL))
    if (exists(os.path.join(home, "src", "generate_once.ts"))
            and exists(os.path.join(home, "node_modules"))):
        return home
    return None


def pot_player_clients(player_clients):
    """POT有効時に使う player_client を決める。

    既定（tv_downgraded単体）または yt-dlp既定（[]）のときは
    mweb 単体へ切り替える。環境変数等で明示指定された組み合わせは
    そのまま尊重する（Web系を含まなければトークンは要求されない）。
    """
    clients = list(player_clients or [])
    if not clients or clients == list(DEFAULT_PLAYER_CLIENTS):
        return list(POT_CLIENTS)
    return clients


def build_extractor_args(use_ad_context=False, player_clients=None,
                         pot_home=None):
    """yt-dlp の extractor_args を組み立てる。空なら None。

    pot_home があるときは youtubepot-bgutilscript:server_home を付ける
    （プラグイン側のキー名。READMEの旧表記 youtube-bgutilscript ではない）。
    """
    args = {}
    youtube = {}
    if use_ad_context:
        youtube["use_ad_playback_context"] = ["true"]
    if player_clients:
        youtube["player_client"] = list(player_clients)
    if youtube:
        args["youtube"] = youtube
    if pot_home:
        args["youtubepot-bgutilscript"] = {"server_home": [pot_home]}
        # プラグインは http provider も登録し、優先度が script より高い
        # ため、常駐サーバーが無くてもまず 127.0.0.1:4416 へ ping して
        # 失敗を待ってから script へ回る（実機で約2秒）。
        # 2.0.2 には http provider を無効化する extractor arg が無いので、
        # base_url を閉じている discard ポートへ向けて即座に失敗させる。
        # 本アプリは script モード専用で、http サーバーは使わない。
        args["youtubepot-bgutilhttp"] = {
            "base_url": ["http://127.0.0.1:9"]}
    return args or None


# POT/mweb 経路の結果がこの画質（縦ピクセル）に届かなければ、
# SABR-only 実験等で形式が削られたとみなして従来経路へ戻す。
# 設定の画質上限がこれより低い場合は上限までで十分とする。
POT_MIN_HEIGHT = 720


def pot_fallback_reason(info, quality_cap=1080):
    """POT/mweb 経路の取得結果が不十分なら理由コード、十分なら None。

    実機では mweb + PO Token 生成成功でも SABR-only 実験により
    https 形式がほぼスキップされ、360p 一体形式（format 18）だけが
    残った。その場合は従来 tv_downgraded 経路の方が画質が良いので、
    次のいずれかで不十分と判定する。

    - 再生できる形式が無い: "no_formats"
    - 最高画質が min(quality_cap, 720) 未満: "low_height"
      （画質上限を 360p 等に設定している場合は誤判定しない）
    - 映像のみ形式しか無く音声が付かない: "no_audio"
      （一体形式で画質が足りていれば音声込みなので十分とする）

    ライブ配信は HLS が正規経路で画質判定に合わないため対象外。
    画質（height）が読めない形式だけのときは、誤って戻さないよう
    十分とみなす（音声なし判定だけは行う）。
    """
    if not info or not isinstance(info, dict):
        return "no_formats"
    entries = info.get("entries") or [info]
    entry = next((e for e in entries
                  if e and isinstance(e, dict)), None)
    if entry is None:
        return "no_formats"
    if entry.get("is_live"):
        return None
    formats = [f for f in entry.get("formats") or []
               if isinstance(f, dict) and f.get("url")]
    videos = [f for f in formats
              if f.get("vcodec") not in (None, "none")]
    if not videos:
        return "no_formats"
    try:
        cap = int(quality_cap)
    except (TypeError, ValueError):
        cap = 1080
    required = min(cap, POT_MIN_HEIGHT) if cap > 0 else POT_MIN_HEIGHT
    heights = []
    for f in videos:
        try:
            h = int(float(f.get("height")))
        except (TypeError, ValueError):
            continue
        if h > 0:
            heights.append(h)
    if heights and max(heights) < required:
        return "low_height"
    has_audio_only = any(
        f.get("acodec") not in (None, "none")
        and f.get("vcodec") in (None, "none") for f in formats)
    has_combined = any(
        f.get("acodec") not in (None, "none") for f in videos)
    if not has_audio_only and not has_combined:
        return "no_audio"
    return None


def pot_result_insufficient(info, quality_cap=1080):
    """POT/mweb 経路の結果を捨てて従来経路へ戻すべきか。"""
    return pot_fallback_reason(info, quality_cap) is not None


def _exclude_format_ids(items, exclude_ids):
    """format_id が exclude_ids に含まれる候補を除く。

    除いた結果が0件になる場合は、再生不能を防ぐ安全弁として
    除外せず元の候補をそのまま返す。
    """
    if not exclude_ids:
        return items
    excluded = {str(x) for x in exclude_ids}
    kept = [f for f in items if str(f.get("format_id")) not in excluded]
    return kept if kept else items


# ---- SABR中継（Denoサイドカー、tools/sabr-relay/） ----
#
# 実機で確定した事実（2027-01-01）:
# - WEBクライアント＋Cookie（youtube.com分のみ重複排除）でSABR成功。
#   401.4MB/26.8s（119.9Mbps）、h264/mp4 1080p + aac、60秒壁なし。
# - ANDROID_VR＋Cookieは400、Cookieなしはボット確認
#   （LOGIN_REQUIRED）が続くことがある。
# - 直接URL経路（tv_downgraded）は約13.7KB/sまで絞られ、
#   mweb+POTはSABR-only実験で360pしか残らなかった。
# よってVOD/ShortsはSABR中継を優先し、失敗したら取得済みの
# yt-dlp形式（従来経路）へ自動で戻す。ライブは従来経路のまま。
# メタデータ・字幕等は従来どおりyt-dlp取得のinfoを使うため、
# player取得は yt-dlp 1回＋サイドカー1回の計2回になる。
# 繰り返し取得はボット確認の引き金になるため、サイドカー側は
# 失敗時にリトライで叩き続けず即座に諦める作りにしてある。
SABR_ENV = "YT_PLAYER_SABR"
SABR_RELAY_REL = os.path.join("tools", "sabr-relay")
# tools/fetch_sabr_relay.py が依存取得後に置く目印。
# main.ts自体はリポジトリに入るため、これが無い間は未取得とみなす。
SABR_FETCHED_MARKER = ".deps-fetched"
# 明示シークで中継を張り替える距離（秒）。これ以内はmpvの
# キャッシュ内シークに任せる（SABRは実時間の20倍超で引けるため
# 前方キャッシュは厚い。張り替えはplayer再取得を伴うので多用しない）。
SABR_SEEK_RESTART_FORWARD = 60.0
SABR_SEEK_RESTART_BACKWARD = 30.0


def sabr_enabled_pref(setting=True, env=None):
    """SABR中継を使うかどうか。環境変数 YT_PLAYER_SABR が優先。

    "0"/"false"/"off"/"no" で無効、"1"/"true"/"on"/"yes" で有効。
    それ以外・未設定なら設定値（既定 True）に従う。
    """
    if env is None:
        env = os.environ
    raw = str(env.get(SABR_ENV) or "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "on", "yes"):
        return True
    return bool(setting)


def sabr_relay_dir(base_dir, exists=os.path.exists):
    """依存取得済みのサイドカーフォルダを返す。未取得なら None。"""
    home = os.path.join(base_dir, SABR_RELAY_REL)
    if (exists(os.path.join(home, "main.ts"))
            and exists(os.path.join(home, SABR_FETCHED_MARKER))):
        return home
    return None


# exe版で依存キャッシュを同梱するフォルダ（tools/sabr-relay/deno-cache）。
# ビルド時（tools/build_release.py）に DENO_DIR をここへ向けて
# `deno cache` し、実行時も同じ場所を指すことで、利用者の
# ユーザープロファイル側キャッシュに依存せずオフラインで起動できる。
SABR_DENO_CACHE_REL = "deno-cache"


def sabr_deno_env(relay_dir, environ=None, exists=os.path.isdir):
    """サイドカー起動用の環境変数。同梱キャッシュが無ければ None。

    None のときは親プロセスの環境をそのまま継承する（ソース実行で
    fetch_sabr_relay.py がユーザープロファイル側へ取得した形）。
    """
    cache = os.path.join(relay_dir, SABR_DENO_CACHE_REL)
    if not exists(cache):
        return None
    env = dict(os.environ if environ is None else environ)
    env["DENO_DIR"] = cache
    return env


def sabr_skip_reason(info, *, enabled, relay_ready, logged_in):
    """SABR中継を使わない理由コード。使う場合は None。

    - "disabled": 設定/環境変数でOFF
    - "not_fetched": サイドカー依存が未取得
    - "not_logged_in": Cookieなしはボット確認で弾かれるため試さない
    - "live": ライブは従来経路（HLS）のまま
    - "no_video_id": 動画IDが取れない
    """
    if not enabled:
        return "disabled"
    if not relay_ready:
        return "not_fetched"
    if not logged_in:
        return "not_logged_in"
    if not info or not isinstance(info, dict):
        return "no_video_id"
    if info.get("is_live"):
        return "live"
    if not info.get("id"):
        return "no_video_id"
    return None


def sabr_prestart_skip_reason(entry, *, enabled, relay_ready, logged_in):
    """yt-dlp取得と並行してサイドカーを先行起動しない理由。

    先行起動は entry の動画IDが確定していて、ライブでないと
    分かっている場合だけ行う。ID不明・プレイリストURL・
    /live/ URL・ライブ表示のあるエントリでは、取得後の
    sabr_skip_reason 判定に回す（無駄なplayer取得を増やさない）。
    開始位置は呼び出し側が履歴から決めた pending_seek をそのまま
    渡すため、続きから再生でも並行化で位置は変わらない。
    """
    if not enabled:
        return "disabled"
    if not relay_ready:
        return "not_fetched"
    if not logged_in:
        return "not_logged_in"
    if not entry or not isinstance(entry, dict) or not entry.get("id"):
        return "no_video_id"
    url = str(entry.get("url") or entry.get("webpage_url") or "")
    if entry.get("is_live") or "/live/" in url:
        return "live"
    if "list=" in url:
        return "playlist"
    return None


def sabr_shorts_loop_due(*, sabr_active, restarting, is_shorts,
                         loop_enabled, eof_reached):
    """SABR中継中のShortsがEOFで張り替えループすべきか。"""
    return bool(sabr_active and not restarting and is_shorts
                and loop_enabled and eof_reached)


def sabr_attempts(quality_cap=1080):
    """サイドカー側の形式試行順（ラベル, 高さ上限）。

    h264/mp4 は実機で成功が確認できているため最優先。
    vp9/webm は未確認なので次点。コーデック優先設定は従来経路側の
    選択に効くもので、SABR側は確認済み経路を優先する。
    """
    try:
        cap = int(quality_cap)
    except (TypeError, ValueError):
        cap = 1080
    if cap <= 0:
        cap = 1080
    attempts = [("h264/mp4", cap), ("vp9/webm", cap)]
    if cap > 720:
        attempts += [("h264/mp4", 720), ("vp9/webm", 720)]
    return attempts


def sabr_seek_needs_restart(current_pos, target_pos):
    """明示シークで中継を張り替えるべきか。

    近距離はmpvキャッシュ内シークに任せ、遠距離だけ
    SabrStreamを作り直す（startTimeMs指定で張り替え）。
    """
    try:
        diff = float(target_pos) - float(current_pos)
    except (TypeError, ValueError):
        return False
    if diff > SABR_SEEK_RESTART_FORWARD:
        return True
    if diff < -SABR_SEEK_RESTART_BACKWARD:
        return True
    return False


def sabr_position(raw_pos, start_offset, rebased):
    """mpvの再生位置を動画の絶対位置へ直す。

    中継を途中から始めた場合、mpvが断片のタイムスタンプどおり
    絶対位置を返すか、0起点に直して返すかは未確認。rebased は
    最初の位置観測で決めた判定（Trueなら0起点）で、None の間は
    そのまま返す。
    """
    try:
        pos = float(raw_pos or 0.0)
        offset = float(start_offset or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if rebased and offset > 0:
        return pos + offset
    return pos


def sabr_detect_rebased(raw_pos, start_offset):
    """最初の位置観測から0起点かどうかを判定する。判定不能なら None。"""
    try:
        pos = float(raw_pos or 0.0)
        offset = float(start_offset or 0.0)
    except (TypeError, ValueError):
        return None
    if offset <= 5.0 or pos <= 0:
        return None
    return pos < offset / 2.0


def sabr_actual_offset(ready, requested_start):
    """位置補正に使う開始オフセットを決める。

    サイドカーが先頭セグメントの実時刻（actualStart）を返した場合は
    それを正とし、無ければ要求位置を使う。要求位置を無条件に信じると、
    開始指定が効かず先頭から配信されたときに表示だけシーク位置へ
    ずれる（2027-01-01実機: startAtMs誤記で発生）。
    """
    try:
        requested = float(requested_start or 0.0)
    except (TypeError, ValueError):
        requested = 0.0
    actual = (ready or {}).get("actualStart")
    try:
        if actual is not None:
            return max(0.0, float(actual))
    except (TypeError, ValueError):
        pass
    return max(0.0, requested)


def sabr_start_mismatch(requested_start, actual_start, tolerance=30.0):
    """要求位置と実配信開始位置が大きくずれているか。判定不能は False。"""
    try:
        requested = float(requested_start or 0.0)
        if actual_start is None:
            return False
        actual = float(actual_start)
    except (TypeError, ValueError):
        return False
    return requested > 15.0 and abs(actual - requested) > tolerance


def parse_sabr_event(line):
    """サイドカーstdoutのJSON行を読む。JSONでなければ None。

    ready: {"event":"ready","port":N,...}
    error: {"event":"error","message":"..."}
    Cookie値・署名URL等はサイドカー側で出さない約束。
    """
    if not line:
        return None
    text = str(line).strip()
    if not text.startswith("{"):
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if isinstance(obj, dict) and obj.get("event") in ("ready", "error"):
        return obj
    return None


def build_sabr_command(deno_path, relay_dir, video_id, cookies_path,
                       quality_cap=1080, start_seconds=0.0):
    """サイドカー起動コマンド（引数リスト）を組み立てる。"""
    try:
        cap = int(quality_cap)
    except (TypeError, ValueError):
        cap = 1080
    if cap <= 0:
        cap = 1080
    try:
        start = max(0.0, float(start_seconds or 0.0))
    except (TypeError, ValueError):
        start = 0.0
    return [
        deno_path, "run",
        # import map（deno.json）はカレントフォルダ任せにせず明示する。
        # exe版はショートカット等で作業フォルダが不定なため。
        f"--config={os.path.join(relay_dir, 'deno.json')}",
        # node_modules（symlink の塊）を作らず、deno キャッシュから
        # 直接解決する。exe版の同梱キャッシュでも同じ形で動く。
        "--node-modules-dir=none",
        "--allow-net",
        f"--allow-read={cookies_path}",
        os.path.join(relay_dir, "main.ts"),
        "--video-id", str(video_id),
        "--cookies", str(cookies_path),
        "--height", str(cap),
        "--start", f"{start:.3f}",
        "--port", "0",
    ]

def select_formats(info, quality_cap=1080, codec_pref="vp9", video_proto=None,
                   exclude_video_ids=None, exclude_audio_ids=None):
    """yt-dlpのinfoから映像・音声フォーマットを選ぶ。

    戻り値: (video_format, audio_format) 。一体型しかなければ
    (combined_format, None)。ライブ等でformatsが無い場合は (None, None)
    で、呼び出し側は info["url"] をそのまま使う。
    video_proto は映像のプロトコル優先（"m3u8" | "https" | "auto"）。
    None なら環境変数から決める。既定（"auto"）は音声候補に合わせて
    映像と音声のプロトコルを揃える（音声が https のみなら映像も https）。
    指定したプロトコルの映像が無ければ、もう一方のプロトコルも許容する。
    exclude_video_ids / exclude_audio_ids は低速スロットリングで詰まった
    フォーマットID（文字列比較）を候補から外すための任意引数。
    既定の None では従来と完全に同じ選択になる。除外した結果その側の
    候補が0件になる場合は、安全弁として除外せず元の候補から選ぶ。
    """
    formats = info.get("formats") or []
    rank = _CODEC_RANK.get(codec_pref, _CODEC_RANK["vp9"])
    video_proto_eff, _proto_desc = resolve_video_proto(info, video_proto)
    prefer_https = video_proto_eff == "https"

    videos = [f for f in formats
              if f.get("vcodec") not in (None, "none") and f.get("url")]
    videos = _exclude_format_ids(videos, exclude_video_ids)
    audios = [f for f in formats
              if f.get("acodec") not in (None, "none")
              and f.get("vcodec") in (None, "none") and f.get("url")]
    audios = _exclude_format_ids(audios, exclude_audio_ids)
    combined = [f for f in videos if f.get("acodec") not in (None, "none")]
    video_only = [f for f in videos if f.get("acodec") in (None, "none")]

    def video_key(f):
        height = f.get("height") or 0
        over = 1 if height > quality_cap else 0
        # 上限以下では高い方、上限超えしかなければ低い方を優先
        height_score = -height if not over else height
        # 優先プロトコル側を0、もう一方を1にする（もう一方も候補に残る）。
        # 自動（auto）では音声側に合わせ、音声にm3u8があればm3u8優先、
        # 音声がhttpsのみならhttps優先になる。
        is_m3u8 = "m3u8" in (f.get("protocol") or "")
        proto = (1 if is_m3u8 else 0) if prefer_https else (0 if is_m3u8 else 1)
        return (over, height_score,
                0 if is_premium_format(f) else 1,
                proto,
                rank.get(_codec_family(f.get("vcodec")), 9),
                -(f.get("fps") or 0), -(f.get("tbr") or 0))

    if video_only and audios:
        video = min(video_only, key=video_key)
        # 音声は原語トラック優先（吹き替え回避）、m3u8優先、
        # Opus優先、次にAAC。ビットレートの高い方
        def audio_key(f):
            ac = (f.get("acodec") or "").lower()
            fam = 0 if ac.startswith("opus") else 1 if ac.startswith("mp4a") else 2
            note = " ".join(str(f.get(k) or "") for k in
                            ("format_note", "format")).lower()
            dubbed = 1 if "dubbed" in note else 0
            original = 0 if "original" in note else 1
            proto = 0 if "m3u8" in (f.get("protocol") or "") else 1
            # https音声は403で開けないことがあるため、m3u8を最優先する。
            # DRC版（-drc）は通常版より後回しにする
            drc = 1 if str(f.get("format_id") or "").endswith("-drc") else 0
            return (proto, drc, dubbed, original, fam,
                    -(f.get("abr") or f.get("tbr") or 0))
        return video, min(audios, key=audio_key)
    if combined:
        return min(combined, key=video_key), None
    if videos:
        return min(videos, key=video_key), None
    return None, None


def audio_candidates(info):
    """音声形式を試す順に並べる。

    先頭は通常の選択と同じ。次点以降はコーデック系統を交互にし、
    Opusが開けないときに低ビットレートOpusを何度も試す前に
    AACへ切り替えられるようにする。
    """
    audios = [f for f in info.get("formats") or []
              if f.get("acodec") not in (None, "none")
              and f.get("vcodec") in (None, "none") and f.get("url")]

    def audio_key(f):
        ac = (f.get("acodec") or "").lower()
        fam = 0 if ac.startswith("opus") else 1 if ac.startswith("mp4a") else 2
        note = " ".join(str(f.get(k) or "") for k in
                        ("format_note", "format")).lower()
        dubbed = 1 if "dubbed" in note else 0
        original = 0 if "original" in note else 1
        proto = 0 if "m3u8" in (f.get("protocol") or "") else 1
        drc = 1 if str(f.get("format_id") or "").endswith("-drc") else 0
        return (proto, drc, dubbed, original, fam,
                -(f.get("abr") or f.get("tbr") or 0))

    ordered = sorted(audios, key=audio_key)
    result = []
    seen_families = []
    remaining = list(ordered)
    while remaining:
        pick = None
        for f in remaining:
            fam = (f.get("acodec") or "").split(".")[0].lower()
            if fam not in seen_families:
                pick = f
                break
        if pick is None:
            seen_families = []
            pick = remaining[0]
        remaining.remove(pick)
        result.append(pick)
        seen_families.append((pick.get("acodec") or "").split(".")[0].lower())
    return result


# ---- ダウンロード保存（nico-playerの⬇ボタン式） ----
#
# 画質は押すときに選ばせず、再生の画質上限設定（quality_cap）と
# コーデック優先（codec_pref）をそのまま使う。YouTubeの高画質形式は
# 映像と音声が別々（DASH）なので、1ファイルに結合するには ffmpeg が
# 要る。ffmpeg が無い場合は結合不要な一体型形式（多くは360p程度まで）
# しか保存できないため、その旨と取得手順を表示してから選ばせる。
# SABR中継からの保存は採らない: 中継も映像・音声が別ストリームで
# 結合には結局 ffmpeg が要り、1回だけ消費できる再生用セッションを
# 保存用にもう1本張ることになる（ログイン必須・ボット確認の危険も
# 増える）。保存は既存の yt-dlp 取得経路（Cookie・player_client・
# PO Token設定込み）をそのまま使う。

DOWNLOAD_DIRNAME = "downloads"


def normalize_quality_cap(value, default=1080):
    """画質上限設定を正の整数に寄せる（不正値は既定値）。"""
    try:
        cap = int(value)
    except (TypeError, ValueError):
        return default
    return cap if cap > 0 else default


def download_target_url(url_text, url_edited, current_entry=None,
                        current_info=None):
    """保存対象の動画URLを決める。単体動画でなければ None。

    URL枠を手で編集した直後（url_edited）で動画IDが読める場合は
    そのURLを優先する（貼ってすぐ保存できるnico式）。そうでなければ
    再生中の動画を対象にする。一覧から再生したときURL枠に古いURLが
    残っていても、そちらを誤って保存しないため。プレイリストや
    チャンネルのURLは、まるごと保存しないよう対象外にする。
    """
    text = str(url_text or "").strip()
    if url_edited and video_id_from_url(text):
        return text
    video_id = None
    if isinstance(current_info, dict):
        video_id = current_info.get("id")
    if not video_id:
        video_id = entry_video_id(current_entry)
    if video_id and _VIDEO_ID_RE.match(str(video_id)):
        return f"https://www.youtube.com/watch?v={video_id}"
    if video_id_from_url(text):
        return text
    return None


# ---------------------------------------------------------------- 共有
# 公式の共有ボタン相当。URL欄表示と共有ダイアログで同じ正規URLを使う。
# Shortsは /shorts/ID、Musicの曲・通常動画・ライブは watch?v=ID。
# 開始位置は公式と同じ &t=秒s（Shortsは ?t=秒s）。

def _share_start_seconds(start_seconds):
    try:
        seconds = int(float(start_seconds))
    except (TypeError, ValueError):
        return 0
    return seconds if seconds > 0 else 0


def canonical_video_url(video_id, is_shorts=False, start_seconds=None):
    """動画IDから正規URLを作る。不正なIDなら None。"""
    if not video_id or not _VIDEO_ID_RE.match(str(video_id)):
        return None
    seconds = _share_start_seconds(start_seconds)
    if is_shorts:
        url = f"https://www.youtube.com/shorts/{video_id}"
        return f"{url}?t={seconds}s" if seconds else url
    url = f"https://www.youtube.com/watch?v={video_id}"
    return f"{url}&t={seconds}s" if seconds else url


def share_url(video_id=None, entry=None, info=None, is_shorts=None,
              start_seconds=None):
    """再生中動画の共有用正規URLを決める。対象が無ければ None。

    IDは info（取得結果）→ entry → 明示指定の順。Shorts判定は
    明示指定が無ければ entry / info の形から推定するが、Musicの
    曲・動画は縦長でも watch 形式にする（公式Musicの共有と同じ）。
    """
    resolved_id = None
    if isinstance(info, dict) and info.get("id"):
        resolved_id = info.get("id")
    if not resolved_id:
        resolved_id = entry_video_id(entry)
    if not resolved_id:
        resolved_id = video_id
    if is_shorts is None:
        is_shorts = False
        kind = (entry or {}).get("kind") if isinstance(entry, dict) else None
        if kind not in ("song", "video"):
            if isinstance(entry, dict) and (
                    entry.get("is_shorts")
                    or is_shorts_url(entry.get("url") or "")):
                is_shorts = True
            elif isinstance(info, dict) and (
                    is_shorts_entry(info)
                    or is_shorts_url(info.get("webpage_url") or "")):
                is_shorts = True
    return canonical_video_url(resolved_id, is_shorts=is_shorts,
                               start_seconds=start_seconds)


def embed_code(video_id, start_seconds=None, title=None):
    """公式の「埋め込む」と同じ iframe コード。不正なIDなら None。"""
    if not video_id or not _VIDEO_ID_RE.match(str(video_id)):
        return None
    src = f"https://www.youtube.com/embed/{video_id}"
    seconds = _share_start_seconds(start_seconds)
    if seconds:
        src += f"?start={seconds}"
    title_attr = html.escape(str(title or "YouTube video player"),
                             quote=True)
    return (f'<iframe width="560" height="315" src="{src}" '
            f'title="{title_attr}" frameborder="0" '
            'allow="accelerometer; autoplay; clipboard-write; '
            'encrypted-media; gyroscope; picture-in-picture; '
            'web-share" referrerpolicy="strict-origin-when-cross-origin" '
            'allowfullscreen></iframe>')


def share_destination_url(service, url, title=""):
    """X / LINE / メールで共有するURLを作る。未知の宛先は None。"""
    if not url:
        return None
    title = str(title or "").strip()
    if service == "x":
        params = {"url": url}
        if title:
            params["text"] = title
        return ("https://twitter.com/intent/tweet?"
                + urllib.parse.urlencode(params))
    if service == "line":
        return ("https://social-plugins.line.me/lineit/share?"
                + urllib.parse.urlencode({"url": url}))
    if service == "email":
        body = f"{title}\n{url}" if title else url
        return "mailto:?" + urllib.parse.urlencode(
            {"subject": title or "YouTube", "body": body})
    return None


# コーデック優先 → (映像vcodecの前方一致, 音声acodecの前方一致,
# 結合後のコンテナ)。VP9/AV1+OpusはMP4に入れると再生できない
# プレイヤーが多いためMKV、H.264+AACはMP4にする。
_DOWNLOAD_CODECS = {
    "vp9": ("vp", "opus", "mkv"),
    "avc": ("avc", "mp4a", "mp4"),
    "av1": ("av01", "opus", "mkv"),
}


def download_format_selector(quality_cap=1080, codec_pref="vp9",
                             merge=True):
    """yt-dlpのformat選択文字列を作る（画質上限は再生設定と同じ）。

    merge=True（ffmpegあり）: 上限以下の映像のみ形式＋音声のみ形式を
    コーデック優先で選び、無ければコーデックを問わず上限以下、
    最後に一体型へ落とす。上限を超える形式は選ばない。
    merge=False（ffmpegなし）: 結合不要な一体型だけを選ぶ
    （MP4優先。多くは360p程度までしか無い）。
    HLS（m3u8）形式がある場合はそちらを先に試す（再生側の
    プロトコル整合と同じ考え方で、https直接形式の帯域制限や
    403を避けやすくする）。
    """
    cap = normalize_quality_cap(quality_cap)
    if not merge:
        return f"b[height<={cap}][ext=mp4]/b[height<={cap}]"
    vcodec, acodec, _ext = _DOWNLOAD_CODECS.get(
        codec_pref, _DOWNLOAD_CODECS["vp9"])
    return "/".join((
        f"bv[height<={cap}][vcodec^={vcodec}][protocol^=m3u8]"
        f"+ba[acodec^={acodec}][protocol^=m3u8]",
        f"bv[height<={cap}][vcodec^={vcodec}]+ba[acodec^={acodec}]",
        f"bv[height<={cap}]+ba",
        f"b[height<={cap}]",
    ))


def download_merge_output_format(codec_pref="vp9"):
    """結合後のコンテナ拡張子（merge_output_format）。"""
    return _DOWNLOAD_CODECS.get(
        codec_pref, _DOWNLOAD_CODECS["vp9"])[2]


def select_combined_format(info, quality_cap=1080):
    """ffmpegなしで保存できる一体型形式（上限以下で最高画質）。

    無ければ None。呼び出し側は ffmpeg の取得手順を表示する。
    """
    cap = normalize_quality_cap(quality_cap)
    combined = [
        f for f in (info or {}).get("formats") or []
        if isinstance(f, dict)
        and f.get("vcodec") not in (None, "none")
        and f.get("acodec") not in (None, "none")
        and f.get("url")
        and (f.get("height") or 0) <= cap
    ]
    if not combined:
        return None
    return min(combined, key=lambda f: (
        -(f.get("height") or 0),
        0 if (f.get("ext") or "") == "mp4" else 1,
        -(f.get("tbr") or 0),
    ))


def download_progress_percent(progress, last_pct=-1):
    """yt-dlp進捗フックの辞書から表示用%（0〜99）を作る。

    nico-playerの一括読込再生と同じ割り当て: 映像のみ形式は0〜85%、
    音声のみ形式は85〜99%に割り当てて2段階でも自然に見せる。
    一体型は1段階なので0〜99%全体を使う。表示が逆行しないよう
    last_pct 未満には戻さない。割合が分からなければ None。
    """
    if not isinstance(progress, dict):
        return None
    if progress.get("status") != "downloading":
        return None
    info = progress.get("info_dict") or {}
    vcodec, acodec = info.get("vcodec"), info.get("acodec")
    has_video = vcodec not in (None, "none")
    has_audio = acodec not in (None, "none")
    if has_video and has_audio:
        base, span = 0.0, 99.0
    elif has_audio:
        base, span = 85.0, 14.0
    else:
        base, span = 0.0, 85.0
    frac = None
    total = (progress.get("total_bytes")
             or progress.get("total_bytes_estimate"))
    done = progress.get("downloaded_bytes") or 0
    try:
        if total:
            frac = float(done) / float(total)
    except (TypeError, ValueError, ZeroDivisionError):
        frac = None
    if frac is None:
        fi, fc = (progress.get("fragment_index"),
                  progress.get("fragment_count"))
        try:
            if fi and fc:
                frac = float(fi) / float(fc)
        except (TypeError, ValueError, ZeroDivisionError):
            frac = None
    if frac is None:
        return None
    pct = int(base + span * max(0.0, min(1.0, frac)))
    try:
        last = int(last_pct)
    except (TypeError, ValueError):
        last = -1
    return max(0, min(99, max(pct, last)))


def ffmpeg_missing_message(quality_cap=1080):
    """ffmpegが無いときに表示する説明と取得手順。"""
    cap = normalize_quality_cap(quality_cap)
    return (
        "ffmpeg が見つかりませんでした。\n\n"
        f"画質上限（{cap}p）の形式は映像と音声が別々のため、"
        "1つのファイルに結合するには ffmpeg が必要です。\n\n"
        "取得手順（どれか1つ）:\n"
        "1. ターミナルで次を実行する（nico-playerと同じ方法。"
        "requirements.txt にも入っています）\n"
        "   py -m pip install imageio-ffmpeg\n"
        "2. ffmpeg.exe を youtube_player.py と同じフォルダに置く\n"
        "3. ffmpeg を PATH の通った場所に入れる\n\n"
        "ffmpeg が無くても、結合不要な一体型形式（多くは360p程度"
        "まで）ならそのまま保存できます。"
    )


def download_failure_text(message, quality_cap=1080):
    """保存失敗の表示文。ffmpeg不足が原因なら取得手順を添える。"""
    text = str(message or "不明なエラー").strip()
    if "取得手順" in text:
        # 既に手順込みの文（ffmpeg_missing_message等）は重ねない
        return f"保存に失敗しました: {text}"
    if "ffmpeg" in text.lower():
        return f"保存に失敗しました: {text}\n\n" + \
            ffmpeg_missing_message(quality_cap)
    return f"保存に失敗しました: {text}"


def saved_file_from_info(info, exists=os.path.exists):
    """yt-dlpの結果から実際に出来上がったファイルのパスを拾う。

    見つからなければ空文字（保存先フォルダだけ案内する）。
    """
    candidates = []
    if isinstance(info, dict):
        for req in info.get("requested_downloads") or []:
            if isinstance(req, dict):
                for key in ("filepath", "_filename"):
                    if req.get(key):
                        candidates.append(req[key])
        for key in ("filepath", "_filename"):
            if info.get(key):
                candidates.append(info[key])
    for path in candidates:
        if (path and exists(path)
                and not str(path).endswith((".part", ".ytdl"))):
            return str(path)
    return ""


def playback_wait_seconds(video, audio, info=None, now=None,
                          margin=0.25, max_wait=30.0):
    """フォーマットの available_at（Unix秒）まで待つべき秒数を返す。

    TVHTML5等では広告スキップ待ちとしてフォーマットに available_at が
    入ってくることがあり、その時刻より前にmpvで開くとHTTP 403になる
    （mpv-player/mpv#18192）。video / audio / info のうち数値として読める
    available_at の最大値を使い、未来なら (最大値 - now) + margin を
    max_wait で頭打ちにして返す。過去・未設定・不正値なら 0.0。
    """
    values = []
    for src in (video, audio, info):
        if not isinstance(src, dict):
            continue
        raw = src.get("available_at")
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        values.append(value)
    if not values:
        return 0.0
    if now is None:
        now = time.time()
    latest = max(values)
    if latest <= now:
        return 0.0
    return min(float(max_wait), (latest - now) + float(margin))


def remaining_wait_seconds(deadline, now=None):
    """available_at の期限（Unix秒）までの残り待ち秒数。

    SABR中継の起動を試みている間も壁時計は進むので、失敗して
    直接URL経路へフォールバックするときは、最初に計算した待ちを
    そのまま待たず、期限までの残りだけを待つ。
    """
    try:
        deadline = float(deadline)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(deadline):
        return 0.0
    if now is None:
        now = time.time()
    return max(0.0, deadline - float(now))


def effective_ad_wait(wait, use_sabr):
    """実際に適用する広告待ち秒数。SABR経路では待たない。"""
    if use_sabr:
        return 0.0
    try:
        return max(0.0, float(wait))
    except (TypeError, ValueError):
        return 0.0


def has_playable_formats(info):
    """再生に使える形式（url があり vcodec が none でないもの）が
    1つでもあるか。youtube_player._has_playable_formats と同じ判定。
    プレイリスト等で entries を持つ辞書は各エントリーを見る。
    """
    if not info or not isinstance(info, dict):
        return False
    entries = info.get("entries") or [info]
    for entry in entries:
        if not entry or not isinstance(entry, dict):
            continue
        for fmt in entry.get("formats") or []:
            if not isinstance(fmt, dict):
                continue
            if fmt.get("url") and fmt.get("vcodec") not in (None, "none"):
                return True
    return False


def needs_cookieless_retry(info):
    """Cookie付きの取得結果を、Cookieなしで取り直す必要があるか。

    取得自体が失敗して info が None のとき、またはストーリーボードだけ等で
    再生できる形式が1つも無いときに True。HLS（m3u8）映像が無いだけなら
    取り直さない（音声に合わせたプロトコル自動揃えと available_at 待機が
    入った現在、403の原因は available_at 待ちで、https のみでも再生できる）。
    """
    return not has_playable_formats(info)


# 極低速スロットリング判定のしきい値（バイト/秒）。
# 実機ログで 14875 / 19831 B/s まで絞られていたため、50 KB/s 未満を
# 「音声URLの差し替えでは直らない極低速」とみなす。
THROTTLE_SPEED_BPS = 50_000


def is_throttled(cache_speed=None, raw_input_rate=None,
                 threshold_bps=THROTTLE_SPEED_BPS):
    """mpvの通信速度から、極低速スロットリング状態かを判定する。

    cache_speed と raw_input_rate のうち、bool でない有限の数値
    （0 以上）だけを使う。有効な値が1つも無ければ False（不明時は誤判定しない）。
    有効な値がすべて threshold_bps 未満なら True、1つでも以上なら False。
    例: 14875 / 19831 は True（両方50KB/s未満）、0 も超低速として True。
    """
    valid = []
    for value in (cache_speed, raw_input_rate):
        if isinstance(value, bool):
            continue
        if not isinstance(value, (int, float)):
            continue
        if not math.isfinite(value) or value < 0:
            continue
        valid.append(value)
    if not valid:
        return False
    try:
        threshold = float(threshold_bps)
    except (TypeError, ValueError):
        threshold = float(THROTTLE_SPEED_BPS)
    return all(value < threshold for value in valid)


def is_audio_stalled(elapsed, paused=False, paused_for_cache=False,
                     stall_secs=6.0, cache_stall_secs=20.0):
    """再生位置が進まない時間から、音声URLが死んだとみなすか判定する。

    - paused（一時停止）中は止まっていても切り替えない。
    - paused_for_cache（バッファリング待ち）中は、単なる読み込み待ちを
      音声URLの死亡と誤判定しないよう、cache_stall_secs（既定20秒）を
      超えて進まない場合だけ True にする。
    - それ以外は従来どおり stall_secs（既定6秒）を超えたら True。
    時間は秒（float可）。数値として読めない elapsed は False 扱い。
    """
    try:
        elapsed = float(elapsed)
    except (TypeError, ValueError):
        return False
    if paused:
        return False
    if paused_for_cache:
        return elapsed > cache_stall_secs
    return elapsed > stall_secs


def min_available_at_seconds(info, now=None):
    """再生可能な全フォーマットの中で最も早い available_at が今から何秒後か。

    対象は url を持ち、vcodec / acodec のどちらも none（欠落を含む）では
    ない形式。戻り値は (seconds, count)。seconds は最も早い available_at
    から now を引いた秒数（過去なら負の値）、数値の available_at を持つ
    対象形式が無ければ None。count は比較に使った対象形式の件数。
    待ち時間が短い別の形式を選べば速くなるかを判断するための診断用。
    """
    if not isinstance(info, dict):
        return None, 0
    if now is None:
        now = time.time()
    earliest = None
    count = 0
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        if (fmt.get("vcodec") in (None, "none")
                and fmt.get("acodec") in (None, "none")):
            continue
        raw = fmt.get("available_at")
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        count += 1
        if earliest is None or value < earliest:
            earliest = value
    if earliest is None:
        return None, 0
    return earliest - now, count


# ---------------------------------------------------------------- yt-dlp工程ログ

YTDL_TIMING_ENV = "YT_PLAYER_DEBUG_YTDLP_TIMING"
VERBOSE_LOG_ENV = "YT_PLAYER_VERBOSE_LOG"

_TRUTHY = ("1", "true", "on", "yes")
_FALSY = ("0", "false", "off", "no")


def _parse_bool_env(value):
    """環境変数の真偽を返す。未設定・空・不明なら None。"""
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in _TRUTHY:
        return True
    if text in _FALSY:
        return False
    return None


def verbose_log_enabled(settings=None, env=None):
    """切り分け用詳細ログを出すか。

    環境変数 YT_PLAYER_VERBOSE_LOG が真偽として読める場合はそれを
    優先し、無ければ設定 verbose_log（既定OFF）に従う。
    settings は辞書でも真偽値そのものでもよい。
    """
    if env is None:
        env = os.environ
    from_env = _parse_bool_env(env.get(VERBOSE_LOG_ENV))
    if from_env is not None:
        return from_env
    if isinstance(settings, dict):
        return bool(settings.get("verbose_log", False))
    return bool(settings)

# ログ行から消す機密・長大な値。
# URLは全体を <url> に置き換える（クエリの q= や署名、プロキシの
# user:pass@ もまとめて消える）。
_YTDL_LOG_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_YTDL_LOG_PROXY_CRED_RE = re.compile(r"//[^/\s:@]+:[^/\s@]+@")
# Cookie / Authorization 等のヘッダは行の残りを丸ごと隠す
_YTDL_LOG_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(set-cookie|cookie|authorization)\s*:\s*.*$")
_YTDL_LOG_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"(sig|signature|lsig|sigfunc|n|token|access_token|refresh_token|"
    r"id_token|pot|po_token|cookie|authorization|set-cookie|"
    r"cpn|sts|sid|hsid|ssid|apisid|sapisid|__secure-[13]psid|"
    r"__secure-[13]papisid|visitor_data|visitordata|authuser|"
    r"sparams|password|passwd)"
    r"\s*[=:]\s*([^\s&;'\"]+)")
# 長い不透明トークン（署名・nチャレンジ等の値）は種類を問わず隠す
_YTDL_LOG_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]{64,}={0,2}")

# 工程ログとして出さないノイズ（環境ダンプやtraceback等）
_YTDL_LOG_NOISE_RES = (
    re.compile(r"\[debug\]\s*params:", re.IGNORECASE),
    re.compile(r"\[debug\]\s*Proxy map:", re.IGNORECASE),
    re.compile(r"\[debug\]\s*(Encodings|Python \d|exe versions|Optional "
               r"libraries|Request Handlers|Plugin directories|"
               r"Loaded \d+ extractors|yt-dlp version)", re.IGNORECASE),
    re.compile(r'^\s*File "'),
    re.compile(r"^(Traceback\b|During handling\b|The above exception\b)"),
    re.compile(r"^[\s\^~]+$"),
)

# 工程が分かる行を拾うキーワード（debug/info向け）
_YTDL_LOG_INTEREST_RE = re.compile(
    r"(?i)(\[youtube\]|downloading|extracting|solving|deno|decrypt|"
    r"cache|player|challenge|js runtime|\[jsc\]|\[pot\]|po token|"
    r"webpage|api json|manifest|signature|nsig)")


def ytdl_timing_enabled(value=None, verbose=False):
    """yt-dlp工程別タイムスタンプログを出すか。

    既定は詳細ログ（verbose）に従う。環境変数
    YT_PLAYER_DEBUG_YTDLP_TIMING が真偽として読める場合は、
    詳細ログの設定よりそちらを優先する（単独で戻せる）。
    value を渡すと環境変数の代わりにその値で判定する（テスト用）。
    """
    if value is None:
        value = os.environ.get(YTDL_TIMING_ENV)
    parsed = _parse_bool_env(value)
    if parsed is not None:
        return parsed
    return bool(verbose)


def mask_ytdl_log_text(text, max_len=200):
    """yt-dlpのログ1行からURL・署名・Cookie等の機密値を隠して短くする。

    失敗しても例外は出さず、空文字か伏せ字を返す（ログで処理を落とさない）。
    """
    try:
        s = str(text).replace("\r", " ").replace("\n", " ")
    except Exception:  # noqa: BLE001
        return ""
    try:
        s = _YTDL_LOG_URL_RE.sub("<url>", s)
        s = _YTDL_LOG_PROXY_CRED_RE.sub("//<redacted>@", s)
        s = _YTDL_LOG_HEADER_SECRET_RE.sub(
            lambda m: f"{m.group(1)}: <redacted>", s)
        s = _YTDL_LOG_KV_SECRET_RE.sub(
            lambda m: f"{m.group(1)}=<redacted>", s)
        s = _YTDL_LOG_LONG_TOKEN_RE.sub("<redacted>", s)
    except Exception:  # noqa: BLE001
        return "<log>"
    s = re.sub(r"\s+", " ", s).strip()
    max_len = max(16, int(max_len))
    if len(s) > max_len:
        s = s[:max_len - 1] + "…"
    return s


def should_log_ytdl_line(level, line):
    """yt-dlpのloggerに届いた1行を、工程ログとして出すか判定する。

    warning / error は残す（ただしtracebackの行は除く）。
    debug / info は extract の工程が分かる行だけ残し、
    パラメータダンプ等のノイズは落とす。
    """
    try:
        raw = str(line or "")
    except Exception:  # noqa: BLE001
        return False
    if not raw.strip():
        return False
    lv = str(level or "").lower()
    if lv in ("warning", "error"):
        # verbose時のtracebackは行頭が空白（File "..." やソース行）。
        # メッセージ本体（ERROR: ... / [youtube] ...）は行頭が空白でない。
        if raw[0].isspace():
            return False
        text = raw.strip()
        for pat in _YTDL_LOG_NOISE_RES:
            if pat.search(text):
                return False
        return True
    text = raw.strip()
    for pat in _YTDL_LOG_NOISE_RES:
        if pat.search(text):
            return False
    return bool(_YTDL_LOG_INTEREST_RE.search(text))


def format_ytdl_log_line(elapsed, delta, level, message, max_len=200):
    """工程ログ1行を組み立てる。

    例: ``[yt-player] ydl 0.42s (+0.41s): [youtube] Downloading webpage``
    warning / error は経過の後ろに WARN / ERROR を付ける。
    メッセージは mask_ytdl_log_text で機密を隠し切り詰める。
    """
    text = mask_ytdl_log_text(message, max_len=max_len)
    if not text:
        return ""
    try:
        elapsed = float(elapsed)
        delta = float(delta)
    except (TypeError, ValueError):
        elapsed = 0.0
        delta = 0.0
    lv = str(level or "debug").lower()
    if lv == "error" and text.upper().startswith("ERROR:"):
        text = text[len("ERROR:"):].lstrip()
    elif lv == "warning" and text.upper().startswith("WARNING:"):
        text = text[len("WARNING:"):].lstrip()
    tag = "" if lv in ("debug", "info") else f" {lv.upper()}"
    return (f"[yt-player] ydl {elapsed:.2f}s (+{delta:.2f}s){tag}: {text}")


# ------------------------------------------------------------ mpv診断ログ

MPV_LOGLEVEL_ENV = "YT_PLAYER_MPV_LOGLEVEL"

# demuxer_cache_state から抜く項目（出力名, mpv側のキー）。
# 数値・bool のみを出し、URL・Cookie等の文字列は絶対に出さない。
_MPV_CACHE_DIAG_KEYS = (
    ("raw_input_rate", "raw-input-rate"),
    ("fw_bytes", "fw-bytes"),
    ("underrun", "underrun"),
    ("eof", "eof"),
    ("cache_end", "cache-end"),
    ("reader_pts", "reader-pts"),
)


def mpv_loglevel(env=None, verbose=False):
    """mpv の loglevel を決める。

    環境変数 YT_PLAYER_MPV_LOGLEVEL の指定があれば（例: "v"）
    その値をそのまま使う。無ければ詳細ログONで "info"、
    既定（OFF）では警告以上だけの "warn"。
    """
    if env is None:
        env = os.environ
    raw = env.get(MPV_LOGLEVEL_ENV)
    text = str(raw).strip() if raw is not None else ""
    if text:
        return text
    return "info" if verbose else "warn"


def extract_mpv_cache_diag(state):
    """mpv の demuxer_cache_state から数値・bool のみを安全に抜き出す。

    返り値は固定キーの辞書。読めない項目・辞書でない場合は None。
    文字列（URLやCookieを含みうる）は値の型で弾き、絶対に返さない。
    """
    out = {key: None for key, _ in _MPV_CACHE_DIAG_KEYS}
    if not isinstance(state, dict):
        return out
    for key, src in _MPV_CACHE_DIAG_KEYS:
        try:
            val = state.get(src)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(val, bool):
            out[key] = val
        elif isinstance(val, (int, float)) and math.isfinite(val):
            out[key] = val
    return out


def build_edl(video_url, audio_url):
    """映像・音声別ストリームをmpvへ渡すEDL URLを組み立てる。

    mpvのytdl_hookが使うのと同じ形式。
    """
    def seg(url, media_type):
        return (f"!new_stream;!no_clip;!delay_open,media_type={media_type};"
                f"%{len(url)}%{url}")
    return "edl://" + seg(video_url, "video") + ";" + seg(audio_url, "audio")


# ---------------------------------------------------------------- 字幕

@dataclass
class Cue:
    start: float
    end: float
    text: str


def parse_json3(text):
    """YouTube字幕json3形式をCueリストにする。"""
    cues = []
    try:
        data = json.loads(text)
    except ValueError:
        return cues
    for event in data.get("events") or []:
        segs = event.get("segs")
        if not segs:
            continue
        body = "".join(s.get("utf8", "") for s in segs).strip()
        if not body:
            continue
        start = (event.get("tStartMs") or 0) / 1000.0
        dur = (event.get("dDurationMs") or 0) / 1000.0
        cues.append(Cue(start, start + max(dur, 0.5), body.replace("\n", " ")))
    cues.sort(key=lambda c: c.start)
    return cues


_VTT_TIME_RE = re.compile(
    r"(\d+):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d+):(\d{2}):(\d{2})[.,](\d{3})")
_TAG_RE = re.compile(r"<[^>]+>")


def _vtt_seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_vtt(text):
    cues = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = _VTT_TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        start = _vtt_seconds(*m.groups()[:4])
        end = _vtt_seconds(*m.groups()[4:])
        i += 1
        body_lines = []
        while i < len(lines) and lines[i].strip():
            body_lines.append(_TAG_RE.sub("", lines[i]).strip())
            i += 1
        body = " ".join(x for x in body_lines if x).strip()
        if body:
            cues.append(Cue(start, end, body))
    cues.sort(key=lambda c: c.start)
    return cues


def parse_subtitle_text(text, ext):
    if ext == "json3":
        return parse_json3(text)
    return parse_vtt(text)


def _last_started_cue_index(cues, position):
    """positionまでに始まっている直近の字幕の添字（なければNone）。"""
    if not cues or position is None:
        return None
    lo, hi = 0, len(cues) - 1
    found = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if cues[mid].start <= position:
            found = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return found


def cue_index_at(cues, position):
    """再生位置に対応する字幕の添字（なければNone）。"""
    found = _last_started_cue_index(cues, position)
    if found is not None and position <= cues[found].end + 0.3:
        return found
    return None


def cue_row_at(cues, position):
    """すでに始まっている直近の字幕の添字（なければNone）。

    字幕と字幕の間では直前の字幕を指す。字幕一覧の現在行用
    （字幕ラベルは間で空にするcue_atのまま）。
    """
    return _last_started_cue_index(cues, position)


def subtitle_scroll_value(current, minimum, maximum, item_top,
                         viewport_height):
    """字幕一覧の現在行を上から約8割に置くスクロールバー値（ピクセル）。

    すでに目標位置にいる（ずれ4px以内）ときはNoneを返す。
    """
    desired_top = int(viewport_height * 0.8)
    if abs(item_top - desired_top) <= 4:
        return None
    target = current + (item_top - desired_top)
    return max(minimum, min(maximum, target))


def cue_at(cues, position):
    """再生位置に対応する字幕テキスト（なければ空文字）。"""
    idx = cue_index_at(cues, position)
    return cues[idx].text if idx is not None else ""


@dataclass
class SubtitleTrack:
    lang: str
    label: str
    url: str
    ext: str
    auto: bool = False


def list_subtitle_tracks(info):
    """infoから字幕トラック一覧を作る（投稿者字幕→自動生成の順）。"""
    tracks = []
    for source, auto in ((info.get("subtitles") or {}, False),
                         (info.get("automatic_captions") or {}, True)):
        for lang, formats in source.items():
            if lang == "live_chat":
                continue
            chosen = None
            for want in ("json3", "vtt", "srv3", "ttml"):
                for fmt in formats or []:
                    if fmt.get("ext") == want and fmt.get("url"):
                        chosen = fmt
                        break
                if chosen:
                    break
            if not chosen:
                continue
            name = chosen.get("name") or lang
            label = f"{name}（自動生成）" if auto else name
            tracks.append(SubtitleTrack(lang=lang, label=label,
                                        url=chosen["url"], ext=chosen["ext"],
                                        auto=auto))
    return tracks


def choose_subtitle_track(tracks, preferred_lang="ja", original_lang=None):
    """優先順位: 優先言語の投稿者字幕 ＞ 優先言語の自動生成 ＞
    原語の自動生成 ＞ 先頭。"""
    if not tracks:
        return None
    for pred in (
        lambda t: t.lang == preferred_lang and not t.auto,
        lambda t: t.lang.startswith(preferred_lang) and not t.auto,
        lambda t: t.lang == preferred_lang and t.auto,
        lambda t: original_lang and t.lang == original_lang and t.auto,
        lambda t: t.auto,
    ):
        for t in tracks:
            if pred(t):
                return t
    return tracks[0]


FULLSCREEN_OVERLAY_IDLE_SECONDS = 2.5


def fullscreen_overlay_visible(*, fullscreen=False, idle_seconds=0.0,
                               threshold=FULLSCREEN_OVERLAY_IDLE_SECONDS):
    """全画面オーバーレイ（戻す／CC／タイトル）を出すか。

    マウスが threshold 秒以上止まったら隠す（カーソルも一緒に隠す）。
    全画面でなければ常に出さない。
    """
    if not fullscreen:
        return False
    try:
        idle = float(idle_seconds or 0.0)
    except (TypeError, ValueError):
        idle = 0.0
    return idle < float(threshold)


def title_overlay_should_show(*, fullscreen=False, has_title=False,
                              cursor_in_video=False, idle_seconds=0.0):
    """動画左上のタイトルオーバーレイを出してよいか（nico-player寄せ）。

    全画面で、マウスが動画エリアに乗っていて、止まっておらず、
    表示するタイトルがあるときだけ True。
    """
    return bool(has_title and cursor_in_video
                and fullscreen_overlay_visible(
                    fullscreen=fullscreen, idle_seconds=idle_seconds))


# 字幕欄に「字幕なし」を出しておく時間（ミリ秒）。過ぎたら空欄にする
SUBTITLE_NONE_STATUS_MS = 3000


def subtitle_control_state(*, has_video=False, loading=False,
                           track_count=0, cue_count=0,
                           live_waiting=False):
    """字幕バーの有効/無効と表示文言を決める。

    字幕データが無い動画では言語選択・CC・一覧をすべて無効化し、
    「字幕なし」と明示する。トラックはあるが本文が取れなかった
    場合は、別の言語を選び直せるよう言語選択だけ有効に残す。
    取得中は誤操作と競合を避けるため一時的にすべて無効化する。
    ライブで字幕の到着を待っている間（live_waiting）も同様に
    CC・一覧は無効のまま、到着したら呼び直して有効化する。
    """
    track_count = max(int(track_count or 0), 0)
    cue_count = max(int(cue_count or 0), 0)
    if loading:
        return {
            "lang_enabled": False,
            "cc_enabled": False,
            "list_enabled": False,
            "placeholder": "字幕取得中…",
            "status": "字幕取得中…",
            "tooltip": "字幕を取得しています",
        }
    if cue_count > 0:
        return {
            "lang_enabled": track_count > 0,
            "cc_enabled": True,
            "list_enabled": True,
            "placeholder": None,
            "status": "",
            "tooltip": "",
        }
    if live_waiting and track_count > 0:
        return {
            "lang_enabled": True,
            "cc_enabled": False,
            "list_enabled": False,
            "placeholder": None,
            "status": "字幕取得中…",
            "tooltip": "ライブ字幕の到着を待っています",
        }
    if has_video and track_count > 0:
        return {
            "lang_enabled": True,
            "cc_enabled": False,
            "list_enabled": False,
            "placeholder": None,
            "status": "字幕を取得できません",
            "tooltip": "字幕データを取得できませんでした。"
                       "別の言語を選んでください",
        }
    if has_video:
        return {
            "lang_enabled": False,
            "cc_enabled": False,
            "list_enabled": False,
            "placeholder": "字幕なし",
            "status": "字幕なし",
            # 字幕欄の「字幕なし」は数秒だけ出して消す（言語欄の表示と
            # ボタン無効化は残る）。ずっと出続けると邪魔なため。
            "status_transient": True,
            "tooltip": "この動画には字幕データがありません",
        }
    return {
        "lang_enabled": False,
        "cc_enabled": False,
        "list_enabled": False,
        "placeholder": "字幕なし",
        "status": "",
        "tooltip": "動画を再生すると字幕の有無を表示します",
    }


# ---------------------------------------------------------------- 表示整形

def format_time(seconds):
    if seconds is None or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


# ライブ遅れ表示のヒステリシス。ライブ端からの遅れ（duration - pos）は
# セグメント到着のたびに数秒揺れるため、単一閾値（旧: 5秒超で表示）だと
# 通常遅延がちょうど閾値付近の配信で表示/非表示がちらつく。
# 表示開始は7秒超、消去は5秒以下に分け、値自体も指数移動平均で均す。
LIVE_BEHIND_SHOW_SECONDS = 7.0
LIVE_BEHIND_HIDE_SECONDS = 5.0


def update_live_behind(state, behind):
    """ライブ遅れ表示の状態遷移（純関数）。

    state: 前回の状態 dict（{"shown": bool, "smoothed": float}）または None。
    behind: ライブ端からの遅れ秒数。
    戻り値: (表示する遅れ秒数 or None, 新しい状態)。
    None のときは「ライブ」だけを表示する。
    """
    try:
        behind = max(0.0, float(behind))
    except (TypeError, ValueError):
        behind = 0.0
    if state is None:
        smoothed = behind
        shown = False
    else:
        # tick は約250ms間隔。alpha=0.25 で時定数約1秒。
        smoothed = state["smoothed"] + 0.25 * (behind - state["smoothed"])
        shown = bool(state["shown"])
    if shown:
        if smoothed <= LIVE_BEHIND_HIDE_SECONDS:
            shown = False
    elif smoothed > LIVE_BEHIND_SHOW_SECONDS:
        shown = True
    new_state = {"shown": shown, "smoothed": smoothed}
    return (smoothed if shown else None), new_state


def _parse_published_datetime(value):
    """投稿日時として解釈できる値だけ aware datetime にする。

    ISO日時（RSS）/ YYYY-MM-DD / YYYYMMDD（yt-dlp）/ epoch秒に対応。
    「3日前」のような相対表記は解釈せずNone（表示はそのまま使う）。
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if re.fullmatch(r"\d{8}", text):
        try:
            return datetime.strptime(text, "%Y%m%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return datetime.strptime(text, "%Y-%m-%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def format_published(value, now=None):
    """投稿日の短い表示。相対表記はそのまま、日時は相対へ直す。

    InnerTubeは「3日前」等の相対表記しかくれないのでそのまま出し、
    RSS（ISO日時）や履歴（日付）は表示時点で相対に直す。
    1年以上前・未来（プレミア公開等）は日付表示にする。
    """
    if value is None or value == "":
        return ""
    dt = _parse_published_datetime(value)
    if dt is None:
        # 相対表記など。長すぎるものは一覧を圧迫するので出さない
        text = str(value).strip()
        return text if len(text) <= 20 else ""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    delta = (now - dt).total_seconds()
    if delta < 0:
        return dt.astimezone().strftime("%Y/%m/%d")
    if delta < 60:
        return "たった今"
    if delta < 3600:
        return f"{int(delta // 60)}分前"
    if delta < 86400:
        return f"{int(delta // 3600)}時間前"
    days = int(delta // 86400)
    if days < 30:
        return f"{days}日前"
    if days < 365:
        return f"{max(1, days // 30)}か月前"
    return dt.astimezone().strftime("%Y/%m/%d")


def published_from_info(info, entry=None):
    """yt-dlp情報（と元エントリ）から保存用の投稿日を取り出す。

    履歴に残すので「3日前」のような相対表記は保存しない
    （表示時点でずれるため）。日時として解釈できるものだけ返す。
    """
    info = info or {}
    for key in ("timestamp", "release_timestamp"):
        dt = _parse_published_datetime(info.get(key))
        if dt is not None:
            return dt.isoformat()
    for key in ("upload_date", "release_date"):
        dt = _parse_published_datetime(info.get(key))
        if dt is not None:
            return dt.strftime("%Y-%m-%d")
    if entry:
        value = entry.get("published")
        if _parse_published_datetime(value) is not None:
            return str(value)
    return ""


def entry_label(entry):
    """動画一覧の1行表示テキスト。"""
    title = entry.get("title") or "(無題)"
    parts = []
    if entry.get("is_shorts") or is_shorts_entry(entry):
        parts.append("[Shorts]")
    parts.append(title)
    meta = []
    if entry.get("channel"):
        meta.append(entry["channel"])
    if entry.get("duration"):
        meta.append(format_time(entry["duration"]))
    published = format_published(entry.get("published"))
    if published:
        meta.append(published)
    if entry.get("is_live"):
        meta.append("ライブ")
    if meta:
        parts.append(" — " + " / ".join(meta))
    return "".join(parts)


# ---------------------------------------------------------------- サムネイル
# エントリ（ホーム/検索/履歴/RSS等）はサムネイルURLを持たず video_id だけ
# 持つ形なので、i.ytimg.com の固定URLから補う。エントリがURLを直接
# 持っている場合（yt-dlp由来等）はそちらを優先する。

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

# ディスクキャッシュの上限（data/thumbnails）。mqdefaultは1枚10〜30KB程度
# なので、1000枚でも数十MBに収まる。
THUMBNAIL_CACHE_MAX_FILES = 1000
THUMBNAIL_CACHE_MAX_BYTES = 50 * 1024 * 1024


def thumbnail_url(entry):
    """エントリのサムネイルURL。取れなければNone。

    通常動画は mqdefault（320x180、16:9で黒帯なし）。
    Shortsは oardefault（縦長）があればそちら。無い動画では404に
    なるので、呼び出し側は thumbnail_fallback_url へ落とすこと。
    """
    if not entry:
        return None
    for key in ("thumbnail", "thumbnail_url"):
        value = entry.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    video_id = entry.get("id") or video_id_from_url(entry.get("url") or "")
    if not video_id or not _VIDEO_ID_RE.match(str(video_id)):
        return None
    if entry.get("is_shorts") or is_shorts_entry(entry):
        return f"https://i.ytimg.com/vi/{video_id}/oardefault.jpg"
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def thumbnail_fallback_url(entry):
    """主URLが404等のときに試す予備URL。hqdefaultはほぼ全動画にある。"""
    if not entry:
        return None
    video_id = entry.get("id") or video_id_from_url(entry.get("url") or "")
    if not video_id or not _VIDEO_ID_RE.match(str(video_id)):
        return None
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def thumbnail_cache_filename(url):
    """URLからディスクキャッシュのファイル名を作る（決定的・安全な文字のみ）。"""
    if not url:
        return None
    m = re.search(r"/vi/([A-Za-z0-9_-]{11})/([A-Za-z0-9_]+)\.jpg", url)
    if m:
        return f"{m.group(1)}_{m.group(2)}.jpg"
    import hashlib
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    return f"ext_{digest}.jpg"


def prune_thumbnail_cache(cache_dir,
                          max_files=THUMBNAIL_CACHE_MAX_FILES,
                          max_bytes=THUMBNAIL_CACHE_MAX_BYTES):
    """上限を超えた分を古い順に消す。消した件数を返す。

    cache_dir が無い場合は何もしない。個別の削除失敗は無視する
    （キャッシュ整理で再生や表示を落とさない）。
    """
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return 0
    files = []
    for name in names:
        path = os.path.join(cache_dir, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if os.path.isfile(path):
            files.append((st.st_mtime, st.st_size, path))
    files.sort()  # 古い順
    total = sum(size for _mtime, size, _path in files)
    removed = 0
    while files and (len(files) > max_files or total > max_bytes):
        _mtime, size, path = files.pop(0)
        try:
            os.remove(path)
        except OSError:
            continue
        total -= size
        removed += 1
    return removed


@dataclass
class Chapter:
    start: float
    title: str


def chapters_from_info(info):
    chapters = []
    for ch in info.get("chapters") or []:
        chapters.append(Chapter(start=float(ch.get("start_time") or 0),
                                title=ch.get("title") or ""))
    chapters.sort(key=lambda c: c.start)
    return chapters


def _runs_text(node):
    """InnerTubeの {runs:[{text}]} / {simpleText} 形式から文字列を取り出す。"""
    if not isinstance(node, dict):
        return ""
    if node.get("simpleText"):
        return node["simpleText"]
    if node.get("content"):
        return node["content"]
    return "".join(r.get("text", "") for r in node.get("runs") or [])


def _duration_text_seconds(text):
    parts = (text or "").strip().split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    sec = 0
    for p in parts:
        sec = sec * 60 + int(p)
    return sec


_PUBLISHED_TEXT_RE = re.compile(
    r"(\d+\s*(?:秒|分|時間|日|週間|か月|ヶ月|年)前(?:に配信済み)?"
    r"|たった今|昨日|今日|\d{4}[/-]\d{1,2}[/-]\d{1,2})")


def _published_from_meta_texts(texts):
    """lockup等のメタ文字列群から投稿日の相対表記を拾う。"""
    for text in texts or []:
        m = _PUBLISHED_TEXT_RE.search(text or "")
        if m:
            return m.group(1).replace(" ", "")
    return ""


def _renderer_duration(renderer):
    """videoRenderer等の長さ。lengthTextが無ければサムネイル上の
    時間バッジ（thumbnailOverlayTimeStatusRenderer）も見る。"""
    sec = _duration_text_seconds(_runs_text(renderer.get("lengthText")))
    if sec is not None:
        return sec
    overlays = renderer.get("thumbnailOverlays") or []
    stack = list(overlays)
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            status = node.get("thumbnailOverlayTimeStatusRenderer")
            if isinstance(status, dict):
                sec = _duration_text_seconds(_runs_text(status.get("text")))
                if sec is not None:
                    return sec
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _renderer_published(renderer):
    """videoRenderer等の投稿日（publishedTimeText、相対表記）。"""
    return _runs_text(renderer.get("publishedTimeText")).strip()


def parse_innertube_search(data, limit=30):
    """InnerTube検索応答から動画エントリを取り出す（先頭ページ分だけ）。

    yt-dlpに検索結果URLを渡すと続きを延々と読みに行くため、
    検索だけはInnerTubeを直接叩いて1ページ分で止める。
    """
    entries = []
    seen = set()

    def add(entry):
        if entry["id"] in seen or len(entries) >= limit:
            return
        seen.add(entry["id"])
        entries.append(entry)

    def walk(node):
        if len(entries) >= limit:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict) and vr.get("videoId"):
                badges = str(vr.get("badges") or "")
                add({
                    "id": vr["videoId"],
                    "title": _runs_text(vr.get("title")),
                    "channel": _runs_text(vr.get("ownerText")
                                           or vr.get("longBylineText")),
                    "duration": _renderer_duration(vr),
                    "published": _renderer_published(vr),
                    "width": None, "height": None,
                    "url": f"https://www.youtube.com/watch?v={vr['videoId']}",
                    "is_live": "LIVE" in badges,
                    "is_shorts": False,
                })
                return
            rr = node.get("reelItemRenderer")
            if isinstance(rr, dict) and rr.get("videoId"):
                add({
                    "id": rr["videoId"],
                    "title": _runs_text(rr.get("headline")),
                    "channel": "",
                    "duration": None,
                    "width": None, "height": None,
                    "url": f"https://www.youtube.com/shorts/{rr['videoId']}",
                    "is_live": False,
                    "is_shorts": True,
                })
                return
            sl = node.get("shortsLockupViewModel")
            if isinstance(sl, dict):
                vid = None
                try:
                    vid = (sl["onTap"]["innertubeCommand"]
                           ["reelWatchEndpoint"]["videoId"])
                except (KeyError, TypeError):
                    pass
                if vid:
                    meta = sl.get("overlayMetadata") or {}
                    add({
                        "id": vid,
                        "title": _runs_text(meta.get("primaryText")),
                        "channel": "",
                        "duration": None,
                        "published": _published_from_meta_texts(
                            [_runs_text(meta.get("secondaryText"))]),
                        "width": None, "height": None,
                        "url": f"https://www.youtube.com/shorts/{vid}",
                        "is_live": False,
                        "is_shorts": True,
                    })
                    return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return entries


# ---------------------------------------------------------------- 段階2: ログイン / InnerTube

import hashlib
import secrets
import string
import time

INNERTUBE_API_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
INNERTUBE_ORIGIN = "https://www.youtube.com"

# ログイン判定に使うCookie群（どちらか1つずつあればログイン中とみなす）
LOGIN_COOKIE_GROUPS = (
    ("SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID"),
    ("SID", "__Secure-3PSID", "__Secure-1PSID"),
)


def has_login_cookies(cookies):
    """cookies: {name: value}。必要なCookie群がそろっているか。"""
    names = {k for k, v in (cookies or {}).items() if v}
    return all(any(n in names for n in group) for group in LOGIN_COOKIE_GROUPS)


def sapisid_from_cookies(cookies):
    for name in LOGIN_COOKIE_GROUPS[0]:
        if (cookies or {}).get(name):
            return cookies[name]
    return None


def sapisidhash(sapisid, timestamp=None, origin=INNERTUBE_ORIGIN):
    """SAPISIDHASH認証ヘッダ値を作る。

    Authorization: SAPISIDHASH {ts}_{sha1(ts + ' ' + SAPISID + ' ' + origin)}
    """
    ts = int(timestamp if timestamp is not None else time.time())
    digest = hashlib.sha1(
        f"{ts} {sapisid} {origin}".encode("utf-8")).hexdigest()
    return f"SAPISIDHASH {ts}_{digest}"


def normalize_brand_account_id(value):
    """ブランドアカウントIDとして保存・送信してよい形に整える。

    空・不正な値は空文字（既定チャンネル）へ落とす。IDは
    数字列（21桁程度）が通常だが、将来の形式変更に備えて
    英数字・ハイフン・アンダースコアだけを許す。
    """
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > 64:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return ""
    return value


def innertube_context(on_behalf_of_user=None):
    """InnerTube context。ブランド選択時は user.onBehalfOfUser を付ける。

    Cookie（ログイン）自体は共通で、どのチャンネルとして
    振る舞うかだけをこの値で切り替える。空なら付けない
    （従来どおり既定チャンネル）。
    """
    context = {"client": {
        "clientName": "WEB",
        "clientVersion": "2.20250101.00.00",
        "hl": "ja", "gl": "JP",
    }}
    brand_id = normalize_brand_account_id(on_behalf_of_user)
    if brand_id:
        context["user"] = {"onBehalfOfUser": brand_id}
    return context


def apply_on_behalf_of_user(body, on_behalf_of_user=None):
    """リクエストボディのcontextへブランド選択を反映した複製を返す。

    元のボディは変更しない。brand_idが空なら既存の
    onBehalfOfUserを取り除く（既定チャンネルへ戻す）。
    contextが無いボディにはcontextを作らない（Music側は
    music_contextで組み立てるため、ここでは触らない）。
    """
    if not isinstance(body, dict):
        return body
    context = body.get("context")
    if not isinstance(context, dict):
        return body
    brand_id = normalize_brand_account_id(on_behalf_of_user)
    new_context = dict(context)
    user = dict(new_context.get("user") or {})
    if brand_id:
        user["onBehalfOfUser"] = brand_id
    else:
        user.pop("onBehalfOfUser", None)
    if user:
        new_context["user"] = user
    else:
        new_context.pop("user", None)
    new_body = dict(body)
    new_body["context"] = new_context
    return new_body


def innertube_headers(cookies, timestamp=None, origin=INNERTUBE_ORIGIN):
    """InnerTube POST用ヘッダ。Cookie値はヘッダにだけ入れ、ログには出さない。"""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
        "X-Origin": origin,
        "Origin": origin,
        "X-Goog-AuthUser": "0",
    }
    if cookies:
        headers["Cookie"] = "; ".join(
            f"{k}={v}" for k, v in cookies.items() if v)
        sapisid = sapisid_from_cookies(cookies)
        if sapisid:
            headers["Authorization"] = sapisidhash(
                sapisid, timestamp, origin=origin)
    return headers


def write_cookies_netscape(path, cookie_list):
    """Cookieリストをyt-dlp用Netscape形式で書く。

    cookie_list: [{name, value, domain, path, secure, expires}, ...]
    値はファイルにだけ書き、戻り値やログには出さない。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = ["# Netscape HTTP Cookie File",
             "# YT-player login cookies. Do not share this file."]
    for c in cookie_list:
        domain = c.get("domain") or ".youtube.com"
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if c.get("secure") else "FALSE"
        expires = int(c.get("expires") or 0)
        lines.append("\t".join([
            domain, include_sub, c.get("path") or "/", secure,
            str(expires), c["name"], c.get("value") or "",
        ]))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def parse_cookies_netscape(text):
    """Netscape形式Cookieファイルを {name: value} にする（youtube/google系のみ）。"""
    cookies = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, name, value = parts[0], parts[5], parts[6]
        if "youtube.com" in domain or "google.com" in domain:
            cookies[name] = value
    return cookies


def load_cookies_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return parse_cookies_netscape(f.read())
    except OSError:
        return {}


def should_use_ad_context(logged_in, premium, override="auto"):
    """広告待ち回避（use_ad_playback_context）を付けるかどうか。

    非Premium確定時のみ付ける。Premium時は付けるとPremium形式が
    消えるため付けない。判定不能（premium=None）時は上書き設定に従い、
    autoなら付けない（Premium形式を失うリスクを避ける）。
    未ログイン時はyt-dlp既定に任せるので付けない。
    """
    if not logged_in:
        return False
    if override == "premium":
        return False
    if override == "non_premium":
        return True
    return premium is False


def effective_premium(detected, override="auto"):
    """表示・判定用のPremium状態（True/False/None=判定不能）。"""
    if override == "premium":
        return True
    if override == "non_premium":
        return False
    return detected


# ---- InnerTube応答パーサ（browse / playlist / account / next）

def _channel_id_from_runs(node):
    if not isinstance(node, dict):
        return None
    for run in node.get("runs") or []:
        try:
            return run["navigationEndpoint"]["browseEndpoint"]["browseId"]
        except (KeyError, TypeError):
            continue
    return None


def _lockup_texts(lockup):
    """lockupViewModelからタイトル・メタ文字列・長さ表記を取り出す。"""
    title = ""
    meta = []
    duration = None
    try:
        md = lockup["metadata"]["lockupMetadataViewModel"]
        title = _runs_text(md.get("title"))
        rows = (md.get("metadata") or {}).get(
            "contentMetadataViewModel", {}).get("metadataRows") or []
        for row in rows:
            for part in row.get("metadataParts") or []:
                text = _runs_text(part.get("text"))
                if text:
                    meta.append(text)
    except (KeyError, TypeError, AttributeError):
        pass

    def find_badge(node):
        nonlocal duration
        if duration is not None:
            return
        if isinstance(node, dict):
            badge = node.get("thumbnailBadgeViewModel")
            if isinstance(badge, dict) and badge.get("text"):
                sec = _duration_text_seconds(badge["text"])
                if sec is not None:
                    duration = sec
                    return
            for v in node.values():
                find_badge(v)
        elif isinstance(node, list):
            for v in node:
                find_badge(v)

    find_badge(lockup.get("contentImage") or {})
    return title, meta, duration


def find_set_video_id(node):
    """レンダラ内から削除用setVideoIdを取り出す。

    公式Webは playlistVideoRenderer.setVideoId のほか、
    メニューの playlistEditEndpoint actions や
    watchEndpoint.playlistSetVideoId にも同じ値を入れる。
    lockupViewModel形式では後者しか無いことがあるため、
    メニューの削除アクションを優先して再帰的に探す。
    """
    fallback = []

    def walk(n):
        if isinstance(n, dict):
            ep = n.get("playlistEditEndpoint")
            if isinstance(ep, dict):
                for a in ep.get("actions") or []:
                    if (isinstance(a, dict)
                            and a.get("action") == "ACTION_REMOVE_VIDEO"
                            and isinstance(a.get("setVideoId"), str)
                            and a["setVideoId"]):
                        return a["setVideoId"]
            for key in ("setVideoId", "playlistSetVideoId"):
                v = n.get(key)
                if isinstance(v, str) and v and not fallback:
                    fallback.append(v)
            for v in n.values():
                found = walk(v)
                if found:
                    return found
        elif isinstance(n, list):
            for v in n:
                found = walk(v)
                if found:
                    return found
        return None

    return walk(node) or (fallback[0] if fallback else None)


def parse_innertube_videos(data, limit=60):
    """browse/search/next等の応答から動画エントリを再帰的に取り出す。

    videoRenderer / gridVideoRenderer / playlistVideoRenderer /
    reelItemRenderer / shortsLockupViewModel / lockupViewModel に対応。
    playlistVideoRendererでは削除用setVideoIdも保持する。
    """
    entries = []
    seen = set()

    def add(entry):
        if not entry.get("id") or entry["id"] in seen or len(entries) >= limit:
            return
        seen.add(entry["id"])
        entry.setdefault("url",
                         f"https://www.youtube.com/watch?v={entry['id']}")
        entry.setdefault("is_live", False)
        entry.setdefault("is_shorts", False)
        entry.setdefault("channel", "")
        entry.setdefault("duration", None)
        entry.setdefault("published", "")
        entries.append(entry)

    def walk(node):
        if len(entries) >= limit:
            return
        if isinstance(node, dict):
            for key in ("videoRenderer", "gridVideoRenderer",
                        "playlistVideoRenderer"):
                vr = node.get(key)
                if isinstance(vr, dict) and vr.get("videoId"):
                    badges = str(vr.get("badges") or "")
                    add({
                        "id": vr["videoId"],
                        "title": _runs_text(vr.get("title")),
                        "channel": _runs_text(
                            vr.get("ownerText") or vr.get("shortBylineText")
                            or vr.get("longBylineText")),
                        "channel_id": _channel_id_from_runs(
                            vr.get("ownerText") or vr.get("shortBylineText")
                            or vr.get("longBylineText")),
                        "duration": _renderer_duration(vr),
                        "published": _renderer_published(vr),
                        "is_live": "LIVE" in badges,
                        "set_video_id": vr.get("setVideoId")
                            or find_set_video_id(vr),
                    })
                    return
            rr = node.get("reelItemRenderer")
            if isinstance(rr, dict) and rr.get("videoId"):
                add({
                    "id": rr["videoId"],
                    "title": _runs_text(rr.get("headline")),
                    "url": f"https://www.youtube.com/shorts/{rr['videoId']}",
                    "is_shorts": True,
                })
                return
            sl = node.get("shortsLockupViewModel")
            if isinstance(sl, dict):
                vid = None
                try:
                    vid = (sl["onTap"]["innertubeCommand"]
                           ["reelWatchEndpoint"]["videoId"])
                except (KeyError, TypeError):
                    pass
                if vid:
                    meta = sl.get("overlayMetadata") or {}
                    add({
                        "id": vid,
                        "title": _runs_text(meta.get("primaryText")),
                        "published": _published_from_meta_texts(
                            [_runs_text(meta.get("secondaryText"))]),
                        "url": f"https://www.youtube.com/shorts/{vid}",
                        "is_shorts": True,
                    })
                    return
            lk = node.get("lockupViewModel")
            if isinstance(lk, dict) and lk.get("contentId"):
                ctype = lk.get("contentType") or ""
                if "VIDEO" in ctype:
                    title, meta, duration = _lockup_texts(lk)
                    channel = meta[0] if meta else ""
                    if channel and (_PUBLISHED_TEXT_RE.search(channel)
                                    or "視聴" in channel):
                        channel = ""
                    add({
                        "id": lk["contentId"],
                        "title": title,
                        "channel": channel,
                        "duration": duration,
                        "published": _published_from_meta_texts(meta),
                        "set_video_id": find_set_video_id(lk),
                    })
                    return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return entries


def parse_innertube_playlists(data, limit=100):
    """browse応答から自分の再生リスト一覧を取り出す。"""
    playlists = []
    seen = set()

    def add(pid, title, count_text="", privacy=None):
        if not pid or pid in seen or len(playlists) >= limit:
            return
        seen.add(pid)
        entry = {"id": pid, "title": title or pid,
                 "count_text": count_text}
        # 公開範囲が読み取れた場合だけ保持（編集画面の初期表示用。
        # 不明なものはキー無し＝「現在のまま」と区別する）
        privacy = normalize_playlist_privacy(privacy)
        if privacy:
            entry["privacy"] = privacy
        playlists.append(entry)

    def walk(node):
        if len(playlists) >= limit:
            return
        if isinstance(node, dict):
            for key in ("playlistRenderer", "gridPlaylistRenderer"):
                pr = node.get(key)
                if isinstance(pr, dict) and pr.get("playlistId"):
                    add(pr["playlistId"], _runs_text(pr.get("title")),
                        _runs_text(pr.get("videoCountText")
                                   or pr.get("videoCountShortText")),
                        pr.get("privacy") or pr.get("privacyStatus"))
                    return
            lk = node.get("lockupViewModel")
            if isinstance(lk, dict) and lk.get("contentId"):
                if "PLAYLIST" in (lk.get("contentType") or ""):
                    title, meta, _ = _lockup_texts(lk)
                    privacy = next(
                        (m for m in meta
                         if normalize_playlist_privacy(m)), None)
                    add(lk["contentId"], title, meta[0] if meta else "",
                        privacy)
                    return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return playlists


def _all_texts(node, out=None):
    """応答中の表示文字列を全部集める（Premium判定用）。"""
    if out is None:
        out = []
    if isinstance(node, dict):
        for key in ("simpleText", "content"):
            if isinstance(node.get(key), str):
                out.append(node[key])
        for run in node.get("runs") or []:
            if isinstance(run, dict) and isinstance(run.get("text"), str):
                out.append(run["text"])
        for v in node.values():
            _all_texts(v, out)
    elif isinstance(node, list):
        for v in node:
            _all_texts(v, out)
    return out


_PREMIUM_YES = ("premium の特典", "premiumの特典", "premium benefits",
                "メンバー特典", "premium メンバー", "premium member")
_PREMIUM_NO = ("premium を試す", "premiumを試す", "try premium",
               "premium に登録", "premiumに登録", "get premium",
               "premium を入手", "premiumを入手")


def detect_premium(data):
    """アカウント応答からPremiumかどうかを推定する。不明ならNone。"""
    texts = [t.lower() for t in _all_texts(data)]
    joined = "\n".join(texts)
    if any(marker in joined for marker in _PREMIUM_YES):
        return True
    if any(marker in joined for marker in _PREMIUM_NO):
        return False
    return None


def detect_premium_guide(data):
    """guide応答からPremiumかどうかを推定する。不明ならNone。

    左ナビの「YouTube Premium」は未加入者への案内として出る
    （2026-12-28、非Premiumアカウントで実測）。
    """
    texts = [t.strip() for t in _all_texts(data)]
    if any(t.lower() == "youtube premium" for t in texts):
        return False
    return detect_premium(data)


def _brand_id_candidates(node, found=None):
    """accountItem配下からブランドID候補をキー名ごとに集める。

    応答の形は時期で揺れるため、既知の置き場所を優先順位付きで
    拾う: pageIdToken.pageId（selectActiveIdentityEndpointの
    supportedTokens内）が本命で、次に直接のpageId等、最後に
    datasync系トークン。値はログへ出さない前提の識別子。
    """
    if found is None:
        found = {}
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pageIdToken" and isinstance(value, dict):
                found.setdefault("page_id_token", value.get("pageId"))
            elif key in ("pageId", "brandAccountId", "onBehalfOfUser"):
                found.setdefault("direct", value)
            elif key in ("datasyncIdToken", "dataSyncIdToken"):
                if isinstance(value, dict):
                    found.setdefault(
                        "datasync",
                        value.get("datasyncIdToken")
                        or value.get("dataSyncIdToken")
                        or value.get("datasyncId")
                        or value.get("dataSyncId"))
                else:
                    found.setdefault("datasync", value)
            elif key in ("datasyncId", "dataSyncId", "datasync_id"):
                found.setdefault("datasync", value)
            _brand_id_candidates(value, found)
    elif isinstance(node, list):
        for value in node:
            _brand_id_candidates(value, found)
    return found


def _brand_id_from_datasync(value):
    """datasyncId形式（"主ID||委任ID"）から委任側のIDを取り出す。

    委任側が空（主アカウント自身）なら空文字を返し、既定
    チャンネルとして扱う。"||"が無い単独値はそのまま使う。
    """
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return ""
    if "||" in value:
        parts = [p.strip() for p in value.split("||")]
        delegated = parts[-1] if parts else ""
        if not delegated or delegated == parts[0]:
            return ""
        return normalize_brand_account_id(delegated)
    return normalize_brand_account_id(value)


def _brand_id_from_account_item(item):
    candidates = _brand_id_candidates(item)
    for key in ("page_id_token", "direct"):
        brand_id = normalize_brand_account_id(candidates.get(key))
        if brand_id:
            return brand_id
    return _brand_id_from_datasync(candidates.get("datasync"))


def parse_account_list(data):
    """account/accounts_list応答からチャンネル一覧を取り出す。

    戻り値: [{"name", "handle", "byline", "brand_account_id",
    "is_selected", "has_channel"}, ...]（応答順、重複は除く）。
    brand_account_idが空の項目は既定チャンネル（主アカウント）
    か、IDの置き場所が読めなかった項目。どちらかは
    brand_account_choices側で「選べる形か」として判定する。
    """
    accounts = []
    seen = set()

    def add(item):
        name = _runs_text(item.get("accountName"))
        handle = _runs_text(item.get("channelHandle"))
        if not name and not handle:
            return
        brand_id = _brand_id_from_account_item(item)
        key = (brand_id, name, handle)
        if key in seen:
            return
        seen.add(key)
        accounts.append({
            "name": name or handle,
            "handle": handle,
            "byline": _runs_text(item.get("accountByline")),
            "brand_account_id": brand_id,
            "is_selected": bool(item.get("isSelected")),
            "has_channel": bool(item.get("hasChannel", True)),
        })

    def walk(node):
        if isinstance(node, dict):
            for key in ("accountItemRenderer", "accountItemViewModel"):
                item = node.get(key)
                if isinstance(item, dict):
                    add(item)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return accounts


def brand_account_choices(accounts):
    """選択UIに出してよいチャンネル一覧を返す（純関数）。

    複数チャンネルがあり、かつIDで区別できる場合だけ返す。
    単一チャンネル、またはIDが読めず区別できない場合は
    空リスト（UIを出さない）。同じIDの重複は先勝ちで畳む。
    空ID（既定チャンネル）は1件だけ選択肢として残す。
    """
    choices = []
    seen_ids = set()
    for account in accounts or []:
        if not isinstance(account, dict):
            continue
        brand_id = normalize_brand_account_id(
            account.get("brand_account_id"))
        if brand_id in seen_ids:
            continue
        seen_ids.add(brand_id)
        choice = dict(account)
        choice["brand_account_id"] = brand_id
        choices.append(choice)
    if len(choices) < 2:
        return []
    return choices


def effective_brand_account_id(accounts, saved_id, accounts_known=True):
    """保存済み選択を現在の一覧に照らして有効なIDへ寄せる。

    一覧が取れている（accounts_known）のに保存IDが一覧に無い
    場合は、ログイン切り替え等で別アカウントになったとみて
    空（既定）へ戻す。一覧が取れていない場合は保存値を保持
    する（判定できないときに選択を消さない）。
    """
    saved = normalize_brand_account_id(saved_id)
    if not accounts_known:
        return saved
    ids = {normalize_brand_account_id(a.get("brand_account_id"))
           for a in (accounts or []) if isinstance(a, dict)}
    if saved in ids:
        return saved
    return ""


def account_info_from_list(accounts, saved_id, premium=None,
                           accounts_known=True):
    """チャンネル一覧＋保存選択から表示用アカウント情報を作る。

    名前・ハンドルは選択中チャンネルのもの。PremiumはGoogle
    アカウント単位の判定をそのまま使う（チャンネル切替で
    変えない）。一覧が空ならNone。
    """
    accounts = [a for a in (accounts or []) if isinstance(a, dict)]
    if not accounts:
        return None
    effective = effective_brand_account_id(
        accounts, saved_id, accounts_known=accounts_known)
    selected = None
    for account in accounts:
        if normalize_brand_account_id(
                account.get("brand_account_id")) == effective:
            selected = account
            break
    if selected is None:
        # 全項目にIDがあり保存値が無効だった場合などは、
        # サーバー側で選択中の項目（無ければ先頭）を表示する
        selected = next(
            (a for a in accounts if a.get("is_selected")), accounts[0])
    return {
        "name": selected.get("name") or "ログイン中",
        "handle": selected.get("handle") or "",
        "premium": premium,
        "brand_account_id": effective,
        "accounts": accounts,
        "accounts_known": bool(accounts_known),
    }


def parse_account_info(data):
    """account/accounts_list等の応答からアカウント情報を取り出す。

    戻り値: {"name", "handle", "premium", "brand_account_id",
    "accounts", "accounts_known"} または None（未ログイン等）。
    accountsはaccounts_listで読めたチャンネル一覧（読めなければ
    空）。ここでの名前はサーバー側で選択中のチャンネルのもの
    で、保存済みブランド選択の反映はaccount_info_from_list側。
    """
    accounts = parse_account_list(data)
    found = {}

    def walk(node):
        if found.get("name"):
            return
        if isinstance(node, dict):
            header = node.get("activeAccountHeaderRenderer")
            if isinstance(header, dict):
                found["name"] = _runs_text(header.get("accountName"))
                found["handle"] = _runs_text(header.get("channelHandle"))
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    if not found.get("name"):
        selected = next(
            (a for a in accounts if a.get("is_selected")),
            accounts[0] if accounts else None)
        if selected is None:
            return None
        found = {"name": selected.get("name") or "",
                 "handle": selected.get("handle") or ""}
    if not found.get("name"):
        return None
    return {"name": found["name"], "handle": found.get("handle") or "",
            "premium": detect_premium(data),
            "brand_account_id": "",
            "accounts": accounts,
            "accounts_known": False}


def parse_video_state(data):
    """next応答から高評価・チャンネル登録の現在状態を取り出す。"""
    state = {"liked": None, "subscribed": None, "channel_id": None}

    def walk(node):
        if isinstance(node, dict):
            like = node.get("likeButtonViewModel")
            if isinstance(like, dict):
                # toggleButtonViewModel配下のisToggled等を文字列検索で拾う
                text = json.dumps(like)
                if '"isToggled": true' in text or '"isToggled":true' in text:
                    state["liked"] = True
                elif state["liked"] is None:
                    state["liked"] = False
            toggle = node.get("toggleButtonRenderer")
            if isinstance(toggle, dict):
                target = str(toggle.get("targetId") or "")
                if "like" in target.lower():
                    state["liked"] = bool(toggle.get("isToggled"))
            sub = node.get("subscribeButtonRenderer")
            if isinstance(sub, dict):
                state["subscribed"] = bool(sub.get("subscribed"))
                if sub.get("channelId"):
                    state["channel_id"] = sub["channelId"]
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return state


# ---- 書き込み系ペイロード

def like_body(video_id, remove=False, on_behalf_of_user=None):
    return {"context": innertube_context(on_behalf_of_user),
            "target": {"videoId": video_id}}


def subscribe_body(channel_id, unsubscribe=False,
                   on_behalf_of_user=None):
    return {"context": innertube_context(on_behalf_of_user),
            "channelIds": [channel_id]}


def playlist_edit_body(playlist_id, video_id=None, add=True,
                       set_video_id=None, on_behalf_of_user=None):
    if add:
        action = {"action": "ACTION_ADD_VIDEO", "addedVideoId": video_id}
    elif set_video_id:
        # 公式Web／各実装と同じく setVideoId と removedVideoId の
        # 両方を入れる（片方だけだと Precondition check failed に
        # なることがある）。
        action = {"action": "ACTION_REMOVE_VIDEO",
                  "setVideoId": set_video_id}
        if video_id:
            action["removedVideoId"] = video_id
    else:
        # setVideoIdが取れない場合は動画ID指定の専用アクション。
        # ACTION_REMOVE_VIDEO + removedVideoId の形は公式に無く、
        # HTTP 400 (Precondition check failed) になる。
        action = {"action": "ACTION_REMOVE_VIDEO_BY_VIDEO_ID",
                  "removedVideoId": video_id}
    return {"context": innertube_context(on_behalf_of_user),
            "playlistId": playlist_id, "actions": [action]}


def playlist_edit_status(data):
    """edit_playlist応答の成否。HTTP 200でも STATUS_FAILED が返る。

    (成功か, 理由文) を返す。statusが無い応答は成功扱い
    （従来どおり。形が変わっても成功を失敗にしない）。
    """
    if not isinstance(data, dict):
        return True, ""
    status = data.get("status")
    if not status or status == "STATUS_SUCCEEDED":
        return True, ""
    message = ""
    for key in ("toast", "message"):
        v = data.get(key)
        if isinstance(v, str) and v:
            message = v
            break
    return False, message or str(status)


# 再生リストの公開範囲（playlist/create の privacyStatus）。
# 既定は非公開（公式の新規作成ダイアログと同じく安全側）。
PLAYLIST_PRIVACY_OPTIONS = (
    ("PRIVATE", "非公開"),
    ("UNLISTED", "限定公開"),
    ("PUBLIC", "公開"),
)
# 公式の上限（タイトル150文字）。超えたら送る前に止める。
PLAYLIST_TITLE_MAX = 150
# あとで見る／高評価など、削除対象にしないシステム系リスト
SYSTEM_PLAYLIST_IDS = ("WL", "LL", "LM", "RD", "OLAK")


def playlist_privacy_label(privacy):
    return dict(PLAYLIST_PRIVACY_OPTIONS).get(privacy, "非公開")


def validate_playlist_title(title):
    """再生リスト名を検証する。(整えた名前, エラー文) を返す。

    問題なければエラー文は空文字。名前が空・長すぎる場合は
    名前を空にして理由を返す（送信前にダイアログで止める用）。
    """
    cleaned = " ".join(str(title or "").split())
    if not cleaned:
        return "", "再生リスト名を入力してください。"
    if len(cleaned) > PLAYLIST_TITLE_MAX:
        return "", (f"再生リスト名は{PLAYLIST_TITLE_MAX}文字以内に"
                    f"してください（現在{len(cleaned)}文字）。")
    return cleaned, ""


def playlist_create_body(title, privacy="PRIVATE", video_id=None,
                         description="", on_behalf_of_user=None):
    """playlist/create のペイロード。

    video_id を渡すと、その動画入りで作成される（「再生リストに
    追加」ダイアログ内の新規作成で使う）。公開範囲が不正な値は
    非公開へ落とす（意図せず公開しないため）。
    """
    if privacy not in dict(PLAYLIST_PRIVACY_OPTIONS):
        privacy = "PRIVATE"
    body = {"context": innertube_context(on_behalf_of_user),
            "title": title,
            "description": description or "",
            "privacyStatus": privacy}
    if video_id:
        body["videoIds"] = [video_id]
    return body


def playlist_delete_body(playlist_id, on_behalf_of_user=None):
    """playlist/delete のペイロード。"""
    return {"context": innertube_context(on_behalf_of_user),
            "playlistId": playlist_id}


def parse_created_playlist_id(data):
    """playlist/create 応答から新しい再生リストIDを取り出す。

    通常はトップレベルの playlistId。取れなければ None
    （呼び出し側で失敗として扱う）。
    """
    if not isinstance(data, dict):
        return None
    pid = data.get("playlistId")
    if isinstance(pid, str) and pid:
        return pid
    return None


def is_deletable_playlist(playlist_id):
    """このアプリから削除してよい再生リストか。

    自分で作った再生リスト（PL…）だけを対象にし、あとで見る（WL）・
    高評価（LL）等のシステム系や、保存しただけの他人のリスト・
    Mix（RD…）・アルバム（OLAK…）は対象外にする。
    """
    if not playlist_id or not isinstance(playlist_id, str):
        return False
    if playlist_id in SYSTEM_PLAYLIST_IDS:
        return False
    return playlist_id.startswith("PL")


# 編集も削除と同じ対象だけ（自分のPL…のみ。WL/LLは対象外）。
is_editable_playlist = is_deletable_playlist

# 公式の上限（説明5000文字）。超えたら送る前に止める。
PLAYLIST_DESCRIPTION_MAX = 5000

_PLAYLIST_PRIVACY_ALIASES = {
    "PRIVATE": "PRIVATE", "UNLISTED": "UNLISTED", "PUBLIC": "PUBLIC",
    "非公開": "PRIVATE", "限定公開": "UNLISTED", "公開": "PUBLIC",
    "Private": "PRIVATE", "Unlisted": "UNLISTED", "Public": "PUBLIC",
}


def normalize_playlist_privacy(value):
    """公開範囲の表記ゆれを PRIVATE/UNLISTED/PUBLIC へ寄せる。

    判定できなければ None（勝手に非公開扱いにしない。編集画面で
    「現在のまま」と区別するため）。
    """
    if not isinstance(value, str):
        return None
    return _PLAYLIST_PRIVACY_ALIASES.get(value.strip())


def validate_playlist_description(description):
    """再生リスト説明を検証する。(説明, エラー文) を返す。"""
    text = str(description or "")
    if len(text) > PLAYLIST_DESCRIPTION_MAX:
        return "", (f"説明は{PLAYLIST_DESCRIPTION_MAX}文字以内に"
                    f"してください（現在{len(text)}文字）。")
    return text, ""


def playlist_metadata_edit_body(playlist_id, title=None,
                                description=None, privacy=None,
                                on_behalf_of_user=None):
    """名前・説明・公開範囲の変更ペイロード（browse/edit_playlist）。

    公式Web／ytmusicapiと同じアクション形:
    ACTION_SET_PLAYLIST_NAME（playlistName）／
    ACTION_SET_PLAYLIST_DESCRIPTION（playlistDescription、""で消去）／
    ACTION_SET_PLAYLIST_PRIVACY（playlistPrivacy）。
    Noneの項目は送らない（変わっていない項目で上書きしないため。
    特に説明が読み取れなかったときに空で消さない）。
    変更が1つも無ければ actions は空（呼び出し側で送信を止める）。
    不正な公開範囲は送らない（意図せず公開・非公開化しない）。
    """
    actions = []
    if title is not None:
        actions.append({"action": "ACTION_SET_PLAYLIST_NAME",
                        "playlistName": title})
    if description is not None:
        actions.append({"action": "ACTION_SET_PLAYLIST_DESCRIPTION",
                        "playlistDescription": description})
    privacy = normalize_playlist_privacy(privacy)
    if privacy is not None:
        actions.append({"action": "ACTION_SET_PLAYLIST_PRIVACY",
                        "playlistPrivacy": privacy})
    return {"context": innertube_context(on_behalf_of_user),
            "playlistId": playlist_id, "actions": actions}


def parse_playlist_metadata(data):
    """再生リストページ（VL…）応答から現在の名前・説明・公開範囲。

    取れた項目だけ入れた dict を返す（取れない項目はキー無し。
    編集画面で「不明＝現在のまま」と区別するため）。
    ヘッダ系レンダラを優先し、公開範囲は privacy/privacyStatus
    フィールドと表示ラベル（非公開等）の両方を見る。
    """
    result = {}
    if not isinstance(data, dict):
        return result
    headers = []

    def collect(node):
        if isinstance(node, dict):
            for key in ("playlistHeaderRenderer",
                        "playlistSidebarPrimaryInfoRenderer",
                        "playlistMetadataRenderer",
                        "editablePlaylistHeaderRenderer"):
                header = node.get(key)
                if isinstance(header, dict):
                    headers.append(header)
            for v in node.values():
                collect(v)
        elif isinstance(node, list):
            for v in node:
                collect(v)

    collect(data)

    def text_of(node, keys):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            text = _runs_text(value).strip()
            if text:
                return text
        return ""

    for header in headers:
        if "title" not in result:
            title = text_of(header, ("title",))
            if title:
                result["title"] = title
        if "description" not in result:
            desc = text_of(header, ("description", "descriptionText"))
            if desc:
                result["description"] = desc
        if "privacy" not in result:
            for key in ("privacy", "privacyStatus"):
                privacy = normalize_playlist_privacy(header.get(key))
                if privacy:
                    result["privacy"] = privacy
                    break

    # ヘッダで取れなければ全体から公開範囲らしい値を探す
    # （バッジ等の表示ラベル含む。動画側の値を拾わないよう
    # キー名が privacy 系のものと、単独の表示ラベルだけ見る）
    if "privacy" not in result:
        found = []

        def walk(node):
            if found:
                return
            if isinstance(node, dict):
                for key in ("privacy", "privacyStatus"):
                    privacy = normalize_playlist_privacy(node.get(key))
                    if privacy:
                        found.append(privacy)
                        return
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(data)
        if found:
            result["privacy"] = found[0]
    return result


def parse_playback_tracking_url(data):
    """player応答からvideostatsPlaybackUrlを取り出す。無ければNone。"""
    try:
        url = (data["playbackTracking"]["videostatsPlaybackUrl"]["baseUrl"])
        return url or None
    except (KeyError, TypeError):
        return None


def make_cpn():
    """再生報告用のClient Playback Nonce（16文字）。"""
    alphabet = string.ascii_letters + string.digits + "-_"
    return "".join(secrets.choice(alphabet) for _ in range(16))


# ---------------------------------------------------------------- 段階3前半: SponsorBlock / コメント

SPONSORBLOCK_CATEGORIES = (
    ("sponsor", "スポンサー"),
    ("selfpromo", "自己宣伝"),
    ("interaction", "登録・いいねの呼びかけ"),
    ("intro", "イントロ"),
    ("outro", "アウトロ"),
    ("preview", "予告・まとめ"),
)


def sponsorblock_category_label(category):
    return dict(SPONSORBLOCK_CATEGORIES).get(category, category or "")


@dataclass
class SponsorSegment:
    start: float
    end: float
    category: str
    uuid: str = ""


def sponsorblock_url(video_id, categories):
    """SponsorBlock APIのURL。カテゴリはJSON配列をURLエンコードして渡す。"""
    import urllib.parse
    cats = [c for c, _label in SPONSORBLOCK_CATEGORIES if c in (categories or [])]
    query = urllib.parse.urlencode({
        "videoID": video_id,
        "categories": json.dumps(cats),
    })
    return f"https://sponsor.ajay.app/api/skipSegments?{query}"


def parse_sponsor_segments(data, categories=None):
    """skipSegments応答をSponsorSegmentリストにする。不正な区間は捨てる。"""
    allowed = None
    if categories is not None:
        allowed = {c for c, _label in SPONSORBLOCK_CATEGORIES
                   if c in categories}
    segments = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        category = item.get("category") or ""
        if allowed is not None and category not in allowed:
            continue
        span = item.get("segment") or []
        if len(span) != 2:
            continue
        try:
            start, end = float(span[0]), float(span[1])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            continue
        if start < 0 or end <= start:
            continue
        segments.append(SponsorSegment(
            start, end, category, str(item.get("UUID") or "")))
    segments.sort(key=lambda s: s.start)
    return segments


def sponsor_segment_at(segments, position):
    """再生位置が入っている区間（なければNone）。終端ちょうどは含めない。"""
    if position is None:
        return None
    for seg in segments or []:
        if seg.start <= position < seg.end:
            return seg
    return None


def _comment_continuation_token(data):
    """next応答からコメント継続トークンを取り出す。

    コメント欄（itemSectionRenderer）配下を優先し、並び替えメニューの
    トークンは拾わない。見つからなければNone。
    """
    found = []

    def token_of(node):
        try:
            return (node["continuationItemRenderer"]["continuationEndpoint"]
                    ["continuationCommand"]["token"])
        except (KeyError, TypeError):
            return None

    def walk(node, in_comments):
        if found:
            return
        if isinstance(node, dict):
            section = node.get("itemSectionRenderer")
            if isinstance(section, dict):
                ident = str(section.get("sectionIdentifier")
                            or section.get("targetId") or "")
                if "comment" in ident.lower():
                    in_comments = True
            if in_comments:
                token = token_of(node)
                if token:
                    found.append(token)
                    return
            for key, value in node.items():
                if key == "sortMenu":
                    continue
                walk(value, in_comments)
        elif isinstance(node, list):
            for value in node:
                walk(value, in_comments)

    walk(data, False)
    if found:
        return found[0]
    # コメント欄の目印が無い形では、並び替えメニュー以外から拾う
    def walk_any(node):
        if found:
            return
        if isinstance(node, dict):
            token = token_of(node)
            if token:
                found.append(token)
                return
            for key, value in node.items():
                if key == "sortMenu":
                    continue
                walk_any(value)
        elif isinstance(node, list):
            for value in node:
                walk_any(value)

    walk_any(data)
    return found[0] if found else None


def _comment_from_renderer(renderer):
    text = _runs_text(renderer.get("contentText"))
    if not text:
        return None
    return {
        "author": _runs_text(renderer.get("authorText")),
        "text": text,
        "published": _runs_text(renderer.get("publishedTimeText")),
        "likes": _runs_text(renderer.get("voteCount")),
        "replies": "",
        "pinned": bool(renderer.get("pinnedCommentBadge")),
        "is_creator": bool(renderer.get("authorIsChannelOwner")),
    }


def _comment_from_entity(payload):
    props = payload.get("properties") or {}
    content = props.get("content") or {}
    text = content.get("content") if isinstance(content, dict) else ""
    if not text:
        return None
    author = payload.get("author") or {}
    toolbar = payload.get("toolbar") or {}
    return {
        "author": author.get("displayName") or "",
        "text": text,
        "published": props.get("publishedTime") or "",
        "likes": (toolbar.get("likeCountNotliked")
                  or toolbar.get("likeCountLiked") or ""),
        "replies": toolbar.get("replyCount") or "",
        "pinned": bool((payload.get("pinnedText") or {}).get("content"))
        if isinstance(payload.get("pinnedText"), dict) else False,
        "is_creator": bool(author.get("isCreator")),
    }


def parse_comments(data):
    """InnerTube next応答からコメントと継続トークンを取り出す。

    旧形式（commentRenderer）と新形式（frameworkUpdates内の
    commentEntityPayload）の両方に対応する。
    戻り値: {"comments": [...], "continuation": token or None}
    """
    comments = []
    seen = set()

    def add(comment):
        if not comment:
            return
        key = (comment["author"], comment["text"], comment["published"])
        if key in seen:
            return
        seen.add(key)
        comments.append(comment)

    def walk(node):
        if isinstance(node, dict):
            renderer = node.get("commentRenderer")
            if isinstance(renderer, dict):
                add(_comment_from_renderer(renderer))
            payload = node.get("commentEntityPayload")
            if isinstance(payload, dict):
                add(_comment_from_entity(payload))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    # アーカイブ判定用に、同じnext応答内のチャット入口も返す
    # （追加リクエストなしでチャットリプレイの有無が分かる）
    return {"comments": comments,
            "continuation": _comment_continuation_token(data),
            "live_chat": parse_live_chat_entry(data)}


# ---------------------------------------------------------------- ライブチャット

# continuationを包むキーの種類。ライブは invalidation/timed/reload、
# リプレイは liveChatReplay / playerSeek が来る。
_CHAT_CONTINUATION_KEYS = (
    "invalidationContinuationData",
    "timedContinuationData",
    "reloadContinuationData",
    "liveChatReplayContinuationData",
    "playerSeekContinuationData",
)


def chat_mode_from_info(info):
    """yt-dlp infoからチャット種別を判定する: "live" / "replay" / None。

    アーカイブ判定は live_status / was_live に頼る。取れていない場合は
    next応答の liveChatRenderer.isReplay 側で拾う（parse_live_chat_entry）。
    """
    info = info or {}
    status = str(info.get("live_status") or "")
    if info.get("is_live") or status in ("is_live", "is_upcoming"):
        return "live"
    if info.get("was_live") or status in ("was_live", "post_live"):
        return "replay"
    return None


def _chat_thumbnail_url(image, min_width=48):
    """thumbnails配列から表示に足る最小の画像URLを選ぶ。無ければNone。"""
    thumbs = []
    for thumb in (image or {}).get("thumbnails") or []:
        if isinstance(thumb, dict) and isinstance(thumb.get("url"), str) \
                and thumb["url"].startswith(("http://", "https://")):
            try:
                width = int(thumb.get("width") or 0)
            except (TypeError, ValueError):
                width = 0
            thumbs.append((width, thumb["url"]))
    if not thumbs:
        return None
    thumbs.sort()
    for width, url in thumbs:
        if width >= min_width:
            return url
    return thumbs[-1][1]


def _chat_runs_segments(node):
    """チャット本文のrunsをセグメント列にする。

    各要素は {"text": str}（bold/italics付きの場合あり）か
    {"emoji": ショートカット表記, "url": 画像URL or None,
     "custom": bool}。画像URLが取れた絵文字は表示側で画像にし、
    取れない・読み込み失敗のときはショートカット表記で出す。
    """
    if not isinstance(node, dict):
        return []
    if node.get("simpleText"):
        return [{"text": str(node["simpleText"])}]
    segments = []
    for run in node.get("runs") or []:
        if not isinstance(run, dict):
            continue
        if run.get("text"):
            segment = {"text": str(run["text"])}
            if run.get("bold"):
                segment["bold"] = True
            if run.get("italics"):
                segment["italics"] = True
            segments.append(segment)
            continue
        emoji = run.get("emoji") or {}
        if not isinstance(emoji, dict):
            continue
        shortcuts = emoji.get("shortcuts") or []
        label = str(shortcuts[0]) if shortcuts else str(
            emoji.get("emojiId") or "")
        if not label:
            continue
        segments.append({
            "emoji": label,
            "url": _chat_thumbnail_url(emoji.get("image")),
            "custom": bool(emoji.get("isCustomEmoji")),
        })
    return segments


def _chat_runs_text(node):
    """チャット本文のrunsを文字列にする。カスタム絵文字はショートカット表記。"""
    parts = []
    for segment in _chat_runs_segments(node):
        parts.append(segment.get("text") or segment.get("emoji") or "")
    return "".join(parts)


def _chat_argb_hex(value):
    """rendererの色（ARGB整数）を #rrggbb にする。取れなければNone。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number == 0:
        return None
    return "#{:06x}".format(number & 0xFFFFFF)


def _chat_author_roles(renderer):
    """authorBadgesから配信者/モデレーター/メンバー/認証済みを判定する。

    メンバーバッジは icon ではなく customThumbnail を持つ形で来る。
    """
    roles = {"owner": False, "moderator": False,
             "member": False, "verified": False}
    for entry in renderer.get("authorBadges") or []:
        badge = (entry or {}).get("liveChatAuthorBadgeRenderer") or {}
        icon = ((badge.get("icon") or {}).get("iconType") or "").upper()
        if icon == "OWNER":
            roles["owner"] = True
        elif icon == "MODERATOR":
            roles["moderator"] = True
        elif icon == "VERIFIED":
            roles["verified"] = True
        if badge.get("customThumbnail"):
            roles["member"] = True
    return roles


def _chat_message_from_item(item, offset_ms=None):
    """addChatItemAction の item を表示用メッセージ辞書にする。無ければNone。

    Super Chat等の有料系も「表示」はする（投稿機能は入れない）。
    """
    if not isinstance(item, dict):
        return None
    kind = None
    renderer = None
    for key, name in (
            ("liveChatTextMessageRenderer", "text"),
            ("liveChatPaidMessageRenderer", "paid"),
            ("liveChatPaidStickerRenderer", "paid_sticker"),
            ("liveChatMembershipItemRenderer", "membership")):
        if isinstance(item.get(key), dict):
            kind, renderer = name, item[key]
            break
    if renderer is None:
        return None
    segments = _chat_runs_segments(renderer.get("message"))
    text = "".join(s.get("text") or s.get("emoji") or "" for s in segments)
    if kind == "membership" and not text:
        segments = _chat_runs_segments(renderer.get("headerSubtext")) or \
            _chat_runs_segments(renderer.get("headerPrimaryText"))
        text = "".join(
            s.get("text") or s.get("emoji") or "" for s in segments)
    amount = _runs_text(renderer.get("purchaseAmountText"))
    if not text and not amount and kind != "membership":
        return None
    offset = None
    if offset_ms is not None:
        try:
            offset = float(offset_ms) / 1000.0
        except (TypeError, ValueError):
            offset = None
    return {
        "id": str(renderer.get("id") or ""),
        "author": _runs_text(renderer.get("authorName")),
        "author_id": str(renderer.get("authorExternalChannelId") or ""),
        "text": text,
        "segments": segments,
        "kind": kind,
        "amount": amount,
        # Super Chat/メンバー加入の公式色（ARGB整数→#rrggbb）。
        # 無い配信・通常メッセージではNoneで、表示側の既定色を使う
        "body_bg": _chat_argb_hex(renderer.get("bodyBackgroundColor")),
        "header_bg": _chat_argb_hex(renderer.get("headerBackgroundColor")),
        "body_text_color": _chat_argb_hex(renderer.get("bodyTextColor")),
        "header_text_color": _chat_argb_hex(
            renderer.get("headerTextColor")),
        "author_color": _chat_argb_hex(
            renderer.get("authorNameTextColor")),
        "sticker_url": _chat_thumbnail_url(
            renderer.get("sticker"), min_width=96)
        if kind == "paid_sticker" else None,
        "roles": _chat_author_roles(renderer),
        "timestamp_text": _runs_text(renderer.get("timestampText")),
        "offset": offset,
    }


def _chat_continuation_of(continuations):
    """continuations配列から (token, timeout_ms, 種類) を取り出す。

    リプレイでは liveChatReplay（逐次ページング）と playerSeek
    （位置指定シーク用）の両方が来ることがあるため、逐次用を優先し、
    seek用は parse 側で別に拾う。
    """
    found = {}
    for entry in continuations or []:
        if not isinstance(entry, dict):
            continue
        for key in _CHAT_CONTINUATION_KEYS:
            data = entry.get(key)
            if isinstance(data, dict) and data.get("continuation"):
                found.setdefault(key, data)
    for key in _CHAT_CONTINUATION_KEYS:
        if key == "playerSeekContinuationData":
            continue
        data = found.get(key)
        if data:
            timeout = data.get("timeoutMs")
            try:
                timeout = int(timeout) if timeout is not None else None
            except (TypeError, ValueError):
                timeout = None
            return data["continuation"], timeout, key
    return None, None, None


def _chat_seek_continuation_of(continuations):
    for entry in continuations or []:
        if isinstance(entry, dict):
            data = entry.get("playerSeekContinuationData")
            if isinstance(data, dict) and data.get("continuation"):
                return data["continuation"]
    return None


def _find_first_dict(node, key):
    """入れ子の中から最初に見つかった node[key]（dict）を返す。"""
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, dict):
            return value
        for v in node.values():
            found = _find_first_dict(v, key)
            if found is not None:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_first_dict(v, key)
            if found is not None:
                return found
    return None


def _chat_send_params(data):
    """投稿用params（sendLiveChatMessageEndpoint.params）を探す。

    ログイン済みで投稿可能な場合だけ応答に含まれる。
    """
    endpoint = _find_first_dict(data, "sendLiveChatMessageEndpoint")
    if endpoint and endpoint.get("params"):
        return endpoint["params"]
    return None


def _find_all_dicts(node, key):
    """入れ子の中の node[key]（dict）を出現順に全部返す。"""
    found = []
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, dict):
            found.append(value)
        for v in node.values():
            found.extend(_find_all_dicts(v, key))
    elif isinstance(node, list):
        for v in node:
            found.extend(_find_all_dicts(v, key))
    return found


# チャットの表示切り替え（公式の「トップチャット／すべてのチャット」）。
# 入口の liveChatRenderer.header…viewSelector.sortFilterSubMenuRenderer
# .subMenuItems に、表示ごとの reload continuation が入っている。
# 切り替えはそのトークンで get_live_chat（リプレイは
# get_live_chat_replay）を読み直すだけ。
CHAT_VIEW_TOP = "top"
CHAT_VIEW_ALL = "all"
_CHAT_VIEW_LABELS = {CHAT_VIEW_TOP: "トップチャット",
                     CHAT_VIEW_ALL: "すべてのチャット"}


def chat_view_label(kind):
    """表示種別の公式寄せ表示名。未知なら空文字。"""
    return _CHAT_VIEW_LABELS.get(kind, "")


def _chat_view_kind(title):
    """メニュー項目のタイトルから表示種別を判定する。未知ならNone。

    タイトルはロケール依存（トップチャット／すべてのチャット、
    Top chat／All chat、旧表記ライブチャット等）なので、
    既知の語で寄せる。「トップチャット」は「チャット」を含むため
    トップ側を先に判定する。
    """
    text = str(title or "").strip().lower()
    if not text:
        return None
    if "トップ" in text or "上位" in text or "top" in text:
        return CHAT_VIEW_TOP
    if ("すべて" in text or "all" in text or "ライブチャット" in text
            or "live chat" in text or text == "チャット"):
        return CHAT_VIEW_ALL
    return None


def _continuation_token_of(node):
    """continuation を包む辞書からトークン文字列を取り出す。"""
    if isinstance(node, str):
        return node or None
    if not isinstance(node, dict):
        return None
    if isinstance(node.get("continuation"), str) and node["continuation"]:
        return node["continuation"]
    for key in _CHAT_CONTINUATION_KEYS:
        inner = node.get(key)
        if isinstance(inner, dict) and inner.get("continuation"):
            return inner["continuation"]
    endpoint = node.get("continuationEndpoint")
    if isinstance(endpoint, dict):
        command = endpoint.get("continuationCommand") or {}
        if command.get("token"):
            return command["token"]
    return None


def parse_chat_views(container):
    """チャット表示切り替えの選択肢を取り出す。

    container は liveChatRenderer か liveChatContinuation
    （コメント側の並び替えメニューを拾わないよう、チャットの
    入れ物の中だけを探す）。
    戻り値: [{"kind": "top"/"all", "title", "selected",
              "continuation"}, ...]（トップ→すべての順）。
    選択肢が取れなければ空リスト。
    """
    menu = _find_first_dict(container, "sortFilterSubMenuRenderer")
    if not menu:
        return []
    items = []
    for item in menu.get("subMenuItems") or []:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        if isinstance(title, dict):
            title = _runs_text(title)
        token = _continuation_token_of(item.get("continuation")) or \
            _continuation_token_of(item.get("serviceEndpoint")) or \
            _continuation_token_of(item)
        if not token:
            continue
        items.append({
            "kind": _chat_view_kind(title),
            "title": str(title or ""),
            "selected": bool(item.get("selected")),
            "continuation": token,
        })
    # タイトルで判定できないロケールでも、公式の並び
    # （トップ、すべて）の2件なら順序で割り当てる
    if len(items) == 2 and all(i["kind"] is None for i in items):
        items[0]["kind"] = CHAT_VIEW_TOP
        items[1]["kind"] = CHAT_VIEW_ALL
    views = []
    seen = set()
    for item in items:
        if item["kind"] is None or item["kind"] in seen:
            continue
        seen.add(item["kind"])
        views.append(item)
    views.sort(key=lambda v: 0 if v["kind"] == CHAT_VIEW_TOP else 1)
    return views


def selected_chat_view(views):
    """選択肢の中で選択中（selected）の種別。無ければNone。"""
    for view in views or []:
        if view.get("selected"):
            return view.get("kind")
    return None


def chat_view_continuation(views, kind):
    """指定した表示種別の continuation。無ければNone。"""
    for view in views or []:
        if view.get("kind") == kind and view.get("continuation"):
            return view["continuation"]
    return None


def _chat_banner_from_renderer(banner, offset_ms=None):
    """liveChatBannerRenderer を固定メッセージ表示用に変換する。

    contents がチャットメッセージ（テキスト／Super Chat等）の
    ときだけ返す。アンケート（pollRenderer）等のバナーは
    固定メッセージではないのでNone（表示しない）。
    戻り値: {"action_id", "header", "icon", "message", "offset"}
    """
    if not isinstance(banner, dict):
        return None
    contents = banner.get("contents")
    message = _chat_message_from_item(contents, offset_ms)
    if message is None and isinstance(contents, dict) \
            and contents.get("message") is not None:
        # contents が renderer 本体を直接持つ形
        message = _chat_message_from_item(
            {"liveChatTextMessageRenderer": contents}, offset_ms)
    if message is None:
        return None
    header = _find_first_dict(banner, "liveChatBannerHeaderRenderer") \
        or {}
    header_text = _chat_runs_text(header.get("text")) or \
        _runs_text(header.get("text"))
    icon = ((header.get("icon") or {}).get("iconType") or "")
    return {
        "action_id": str(banner.get("actionId") or ""),
        "header": header_text,
        "icon": str(icon),
        "message": message,
        "offset": message.get("offset"),
    }


def _chat_banners_in(container):
    """入れ物の中の固定メッセージバナーを重複なく取り出す。"""
    banners = []
    seen = set()
    for renderer in _find_all_dicts(container, "liveChatBannerRenderer"):
        banner = _chat_banner_from_renderer(renderer)
        if banner is None:
            continue
        key = banner["action_id"] or banner["message"].get("id") or ""
        if key and key in seen:
            continue
        seen.add(key)
        banners.append(banner)
    return banners


def merge_banner_events(events, new_events):
    """固定バナーの出来事（追加／解除）を履歴へ足す純関数。

    events / new_events の要素:
      {"type": "add", "banner": {...}, "offset": 秒 or None}
      {"type": "remove", "action_id": str, "offset": 秒 or None}
    同じバナーの追加が続けて来たら（表示切り替えや取り直しで
    再送される）2件目は捨てる。解除の後の再追加は通す。
    元のリストは変更しない。
    """
    merged = list(events or [])
    for event in new_events or []:
        if not isinstance(event, dict):
            continue
        if event.get("type") == "add":
            banner = event.get("banner") or {}
            action_id = banner.get("action_id") or ""
            if action_id:
                last = None
                for old in merged:
                    if old.get("type") == "add" and \
                            (old.get("banner") or {}).get(
                                "action_id") == action_id:
                        last = "add"
                    elif old.get("type") == "remove" and \
                            old.get("action_id") == action_id:
                        last = "remove"
                if last == "add":
                    continue
            merged.append(event)
        elif event.get("type") == "remove" and event.get("action_id"):
            merged.append(event)
    return merged


def banners_at(events, position=None):
    """再生位置時点で有効な固定バナーを返す純関数。

    offset が position より先の出来事はまだ起きていないものとして
    除く（DVR巻き戻し／リプレイのシークで、その時点の固定状態に
    戻る）。offset不明（None）の追加は最初から有効、解除は
    位置によらず有効として扱う。positionがNoneなら全部適用。
    """
    active = []
    for event in events or []:
        offset = event.get("offset")
        if position is not None and offset is not None \
                and offset > position:
            continue
        if event.get("type") == "add":
            banner = event.get("banner")
            if not banner:
                continue
            action_id = banner.get("action_id") or ""
            active = [b for b in active
                      if not action_id
                      or b.get("action_id") != action_id]
            active.append(banner)
        elif event.get("type") == "remove":
            action_id = event.get("action_id") or ""
            if action_id:
                active = [b for b in active
                          if b.get("action_id") != action_id]
            else:
                active = []
    return active


def _chat_notice_text(data):
    """制限・低速モード等の案内文を拾う（取れた範囲で）。

    制限参加（メンバー/登録者限定等）のrendererと、バナーの見出しを
    対象にする。形が変わって取れなければ空文字（投稿可否自体は
    send paramsの有無で判定する）。
    """
    restricted = _find_first_dict(
        data, "liveChatRestrictedParticipationRenderer")
    if restricted:
        text = _chat_runs_text(restricted.get("message")) or \
            _runs_text(restricted.get("message"))
        if text:
            return text
    for banner in _find_all_dicts(data, "liveChatBannerRenderer"):
        # 固定メッセージのバナーは案内文ではない（見出しに
        # 「メンバー」等が入っていても投稿制限と誤認しない）
        if _chat_banner_from_renderer(banner) is not None:
            continue
        header = _find_first_dict(banner, "liveChatBannerHeaderRenderer")
        if not header:
            continue
        text = _chat_runs_text(header.get("text")) or \
            _runs_text(header.get("text"))
        # バナーは固定メッセージ等にも使われるため、制限・低速モードに
        # 関する文言のときだけ案内として扱う
        keywords = ("低速", "slow", "制限", "restrict", "メンバー",
                    "member", "登録者", "subscriber")
        if text and any(k in text.lower() for k in keywords):
            return text
    return ""


def parse_live_chat_entry(data):
    """next応答からライブチャットの入口を取り出す。無ければNone。

    戻り値: {"continuation", "is_replay", "send_params", "notice",
             "views", "banners"}
    views はトップ／すべての切り替え選択肢、banners は入口時点で
    固定されているメッセージ（取れた場合のみ）。
    """
    renderer = _find_first_dict(data, "liveChatRenderer")
    if not renderer:
        return None
    token, _timeout, _kind = _chat_continuation_of(
        renderer.get("continuations"))
    if not token:
        return None
    return {
        "continuation": token,
        "is_replay": bool(renderer.get("isReplay")),
        "send_params": _chat_send_params(renderer),
        "notice": _chat_notice_text(renderer),
        "views": parse_chat_views(renderer),
        "banners": _chat_banners_in(renderer),
    }


def parse_live_chat(data):
    """get_live_chat / get_live_chat_replay 応答をパースする。

    戻り値: {"messages", "continuation", "seek_continuation",
             "timeout_ms", "send_params", "notice",
             "removed_ids", "removed_author_ids",
             "views", "banners", "removed_banners"}
    banners は固定メッセージの追加（addBannerToLiveChatCommand）、
    removed_banners は解除（removeBannerForLiveChatCommand）で、
    どちらもリプレイでは offset（秒）付き。
    """
    result = {
        "messages": [], "continuation": None, "seek_continuation": None,
        "timeout_ms": None, "send_params": _chat_send_params(data),
        "notice": _chat_notice_text(data),
        "removed_ids": [], "removed_author_ids": [],
        "views": [], "banners": [], "removed_banners": [],
    }
    continuation = None
    try:
        continuation = data["continuationContents"]["liveChatContinuation"]
    except (KeyError, TypeError):
        continuation = _find_first_dict(data, "liveChatContinuation")
    if not isinstance(continuation, dict):
        return result
    token, timeout, _kind = _chat_continuation_of(
        continuation.get("continuations"))
    result["continuation"] = token
    result["timeout_ms"] = timeout
    result["seek_continuation"] = _chat_seek_continuation_of(
        continuation.get("continuations"))
    # 表示切り替え直後の応答には header（選択肢）が付くことがある
    result["views"] = parse_chat_views(continuation)

    def handle_action(action, offset_ms=None):
        if not isinstance(action, dict):
            return
        add = action.get("addChatItemAction")
        if isinstance(add, dict):
            message = _chat_message_from_item(add.get("item"), offset_ms)
            if message:
                result["messages"].append(message)
            return
        remove = action.get("removeChatItemAction")
        if isinstance(remove, dict) and remove.get("targetItemId"):
            result["removed_ids"].append(str(remove["targetItemId"]))
            return
        remove_author = action.get("removeChatItemByAuthorAction")
        if isinstance(remove_author, dict) and \
                remove_author.get("externalChannelId"):
            result["removed_author_ids"].append(
                str(remove_author["externalChannelId"]))
            return
        add_banner = action.get("addBannerToLiveChatCommand")
        if isinstance(add_banner, dict):
            renderer = _find_first_dict(
                add_banner, "liveChatBannerRenderer")
            banner = _chat_banner_from_renderer(renderer, offset_ms)
            if banner:
                result["banners"].append(banner)
            return
        remove_banner = action.get("removeBannerForLiveChatCommand")
        if isinstance(remove_banner, dict) and \
                remove_banner.get("targetActionId"):
            offset = None
            if offset_ms is not None:
                try:
                    offset = float(offset_ms) / 1000.0
                except (TypeError, ValueError):
                    offset = None
            result["removed_banners"].append({
                "action_id": str(remove_banner["targetActionId"]),
                "offset": offset,
            })

    for action in continuation.get("actions") or []:
        if isinstance(action, dict) and \
                isinstance(action.get("replayChatItemAction"), dict):
            replay = action["replayChatItemAction"]
            for inner in replay.get("actions") or []:
                handle_action(inner, replay.get("videoOffsetTimeMsec"))
        else:
            handle_action(action)
    return result


def live_chat_poll_body(continuation, player_offset_ms=None,
                        on_behalf_of_user=None):
    """get_live_chat / get_live_chat_replay のリクエストボディ。

    リプレイで位置指定するときだけ currentPlayerState を付ける。
    """
    body = {"context": innertube_context(on_behalf_of_user),
            "continuation": continuation}
    if player_offset_ms is not None:
        body["currentPlayerState"] = {
            "playerOffsetMs": str(max(0, int(player_offset_ms)))}
    return body


def live_chat_send_body(params, text, client_message_id=None,
                        on_behalf_of_user=None):
    """live_chat/send_message のリクエストボディ。"""
    if client_message_id is None:
        client_message_id = str(time.time_ns())
    return {
        "context": innertube_context(on_behalf_of_user),
        "params": params,
        "clientMessageId": str(client_message_id),
        "richMessage": {"textSegments": [{"text": text}]},
    }


def parse_live_chat_send_result(data):
    """send_message応答から送信できたメッセージを取り出す（無ければNone）。"""
    parsed = parse_live_chat(data)
    if parsed["messages"]:
        return parsed["messages"][0]
    # actionsがcontinuationContentsの外に来る形にも対応する
    actions = (data or {}).get("actions") if isinstance(data, dict) else None
    for action in actions or []:
        add = (action or {}).get("addChatItemAction") or {}
        message = _chat_message_from_item(add.get("item"))
        if message:
            return message
    return None


def chat_poll_delay_ms(timeout_ms):
    """サーバー指定のポーリング間隔を尊重しつつ上下限で丸める。"""
    try:
        delay = int(timeout_ms)
    except (TypeError, ValueError):
        delay = 5000
    return max(1000, min(15000, delay))


_SLOW_MODE_SECONDS_RE = re.compile(
    r"(\d+)\s*(?:秒|seconds?|secs?)", re.IGNORECASE)


def slow_mode_seconds(notice):
    """案内文から低速モードの間隔（秒）を拾う。無ければNone。"""
    text = notice or ""
    if "低速" not in text and "slow" not in text.lower():
        return None
    match = _SLOW_MODE_SECONDS_RE.search(text)
    if match:
        return int(match.group(1))
    return None


def chat_send_state(logged_in, mode, send_params, notice="",
                    cooldown_remaining=0.0, sending=False):
    """投稿欄の有効/無効と理由を決める。戻り値: (enabled, reason)"""
    if mode == "replay":
        return False, "チャットリプレイでは投稿できません。"
    if mode != "live":
        return False, ""
    if not logged_in:
        return False, "投稿するにはログイン連携が必要です。"
    if sending:
        return False, "送信中…"
    if cooldown_remaining and cooldown_remaining > 0:
        return False, (f"低速モードのため、あと"
                       f"{math.ceil(cooldown_remaining)}秒待ってください。")
    if not send_params:
        if notice:
            return False, notice
        return False, ("この配信では投稿できません"
                       "（メンバー／登録者限定などの可能性があります）。")
    return True, notice or ""


def replay_due_messages(buffer, position, ahead=2.0):
    """リプレイのバッファから再生位置までに表示すべき分を切り出す。

    buffer: offset（秒）付きメッセージのリスト。
    戻り値: (表示する分, 残り)。offset不明のものはすぐ表示する。
    """
    due, rest = [], []
    for message in buffer or []:
        offset = message.get("offset")
        if offset is None or offset <= position + ahead:
            due.append(message)
        else:
            rest.append(message)
    due.sort(key=lambda m: (m.get("offset") is None, m.get("offset") or 0))
    return due, rest


def chat_role_label(roles):
    """役割の短い表示（配信者/モデレーター/メンバー）。無ければ空。"""
    roles = roles or {}
    labels = []
    if roles.get("owner"):
        labels.append("配信者")
    if roles.get("moderator"):
        labels.append("モデレーター")
    if roles.get("member"):
        labels.append("メンバー")
    return "・".join(labels)


# チャット表示の色（公式寄せ）。ダーク/ライト両テーマで読める明度に調整
_CHAT_COLORS = {
    True: {   # ダークテーマ（背景 #2b2b2b、本文 #e8e8e8）
        "author": "#aaaaaa", "member": "#3ecf5a",
        "moderator": "#7aa2ff", "owner_bg": "#ffd600",
        "owner_text": "#111111", "emoji": "#c9a86a",
        "body": "#e8e8e8", "membership_bg": "#0f7a44",
    },
    False: {  # ライトテーマ（背景 #ffffff、本文 #222222）
        "author": "#606060", "member": "#12805c",
        "moderator": "#065fd4", "owner_bg": "#ffd600",
        "owner_text": "#111111", "emoji": "#8a6d3b",
        "body": "#222222", "membership_bg": "#0f7a44",
    },
}


def _hex_luminance(color):
    """#rrggbb の相対輝度（0〜1）。読めなければNone。"""
    if not isinstance(color, str) or len(color) != 7 \
            or not color.startswith("#"):
        return None
    try:
        r, g, b = (int(color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    except ValueError:
        return None
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def chat_message_style(message, dark=True, failed_emoji_urls=()):
    """チャット1件の表示用 (HTML, 背景色 or None) を返す純関数。

    投稿者名は役割で色分けする（一般=灰、メンバー=緑、
    モデレーター=青、配信者=黄背景に黒文字。公式の見分け方）。
    Super Chat/メンバー加入は公式色があればそれを背景にし、
    文字色も公式指定か背景の明度から決める。
    絵文字は画像URLがあれば <img>（表示側がキャッシュから供給）、
    無い・読み込み失敗（failed_emoji_urls）の分は色付き
    ショートカット表記にする。
    """
    message = message or {}
    colors = _CHAT_COLORS[bool(dark)]
    roles = message.get("roles") or {}
    kind = message.get("kind")
    failed = set(failed_emoji_urls or ())

    background = None
    body_color = colors["body"]
    author_color = colors["author"]
    if kind in ("paid", "paid_sticker", "membership"):
        background = message.get("body_bg") or message.get("header_bg")
        if background is None and kind == "membership":
            background = colors["membership_bg"]
        if background is None and kind in ("paid", "paid_sticker"):
            background = "#1565c0" if dark else "#bbdefb"
        text_color = message.get("body_text_color") or \
            message.get("header_text_color")
        if text_color:
            body_color = text_color
        elif (_hex_luminance(background) or 0) > 0.55:
            body_color = "#111111"
        else:
            body_color = "#ffffff"
        author_color = message.get("author_color") or body_color
    elif roles.get("moderator"):
        author_color = colors["moderator"]
    elif roles.get("member"):
        author_color = colors["member"]

    author = html.escape(message.get("author") or "（名前なし）")
    if roles.get("owner") and background is None:
        head = (f'<span style="background-color:{colors["owner_bg"]};'
                f'color:{colors["owner_text"]}"><b>&nbsp;{author}'
                f'&nbsp;</b></span>')
    else:
        head = f'<span style="color:{author_color}"><b>{author}</b></span>'
    role = chat_role_label(roles)
    if role:
        role_color = author_color if background is None else body_color
        head += (f' <span style="color:{role_color}">'
                 f'（{html.escape(role)}）</span>')
    if message.get("amount"):
        head += f' <b>[{html.escape(str(message["amount"]))}]</b>'

    segments = message.get("segments")
    if not segments:
        text = message.get("text") or ""
        if kind == "membership" and not text:
            text = "メンバーになりました"
        segments = [{"text": text}] if text else []
    body_parts = []
    for segment in segments:
        if segment.get("emoji") is not None:
            url = segment.get("url")
            label = html.escape(str(segment["emoji"]))
            if url and url not in failed:
                body_parts.append(
                    f'<img src="{html.escape(url, quote=True)}" '
                    f'width="18" height="18">')
            else:
                emoji_color = colors["emoji"] if background is None \
                    else body_color
                body_parts.append(
                    f'<span style="color:{emoji_color}">{label}</span>')
            continue
        text = html.escape(str(segment.get("text") or ""))
        if segment.get("bold"):
            text = f"<b>{text}</b>"
        if segment.get("italics"):
            text = f"<i>{text}</i>"
        body_parts.append(text)
    sticker = message.get("sticker_url")
    if sticker and sticker not in failed:
        body_parts.append(
            f' <img src="{html.escape(sticker, quote=True)}" '
            f'width="48" height="48">')

    body = "".join(body_parts)
    inner = head + (f'&nbsp;&nbsp;{body}' if body else "")
    page = (f'<p style="margin:0; line-height:135%; '
            f'color:{body_color}">{inner}</p>')
    return page, background


def chat_banner_html(banner, dark=True, failed_emoji_urls=()):
    """固定メッセージバナーの表示用HTMLを返す純関数。

    見出し（「○○さんが固定しました」等。取れなければ
    「固定メッセージ」）＋本文（名前の色分け・絵文字は通常の
    チャット行と同じ chat_message_style）で組み立てる。
    """
    banner = banner or {}
    colors = _CHAT_COLORS[bool(dark)]
    header = banner.get("header") or "固定メッセージ"
    page, _background = chat_message_style(
        banner.get("message") or {}, dark=dark,
        failed_emoji_urls=failed_emoji_urls)
    return (f'<p style="margin:0; line-height:135%; '
            f'color:{colors["author"]}">'
            f'<b>{html.escape(str(header))}</b></p>' + page)


# ---------------------------------------------------------------- 詳細の説明文

_DESC_TOKEN_RE = re.compile(
    r"(?P<url>https?://[^\s<>\"'。、，（）「」『』【】]+)"
    r"|(?P<ts>(?<![\d:/])(?:\d{1,3}:[0-5]\d|[0-5]?\d):[0-5]\d(?![\d:]))"
    r"|(?P<tag>(?<!\S)#[^\s#<>\"'。、，（）「」『』【】]+)")
_DESC_TRAIL = "。、，,.!?！？;；:：)）]」』】〉》"


def _desc_trim_token(token):
    """URL/ハッシュタグ末尾の句読点・閉じ括弧を本文側へ戻す。"""
    trail = ""
    while token and token[-1] in _DESC_TRAIL:
        # URL内の対応する括弧は残す（.../a_(b) の形）
        if token[-1] == ")" and token.count("(") >= token.count(")"):
            break
        trail = token[-1] + trail
        token = token[:-1]
    return token, trail


def _timestamp_seconds(text):
    parts = [int(p) for p in text.split(":")]
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def _desc_line_html(line, link_color, tag_color):
    out = []
    pos = 0
    for m in _DESC_TOKEN_RE.finditer(line):
        out.append(html.escape(line[pos:m.start()]))
        kind = m.lastgroup
        token = m.group()
        if kind == "ts":
            seconds = _timestamp_seconds(token)
            out.append(
                f'<a href="seek:{seconds}" '
                f'style="color:{link_color}; text-decoration:none">'
                f'{html.escape(token)}</a>')
            pos = m.end()
            continue
        token, trail = _desc_trim_token(token)
        if not token or (kind == "tag" and len(token) < 2):
            out.append(html.escape(m.group()))
            pos = m.end()
            continue
        if kind == "url":
            out.append(
                f'<a href="{html.escape(token, quote=True)}" '
                f'style="color:{link_color}; text-decoration:none">'
                f'{html.escape(token)}</a>')
        else:
            out.append(
                f'<span style="color:{tag_color}">'
                f'{html.escape(token)}</span>')
        out.append(html.escape(trail))
        pos = m.end()
    out.append(html.escape(line[pos:]))
    return "".join(out)


def description_html(text, dark=True):
    """説明文を表示用HTMLにする純関数。

    段落（空行）と改行を保持し、URLはリンク、0:00形式の
    タイムスタンプは seek:秒 のリンク（クリックでシーク）、
    ハッシュタグは色分けする。本文はすべてエスケープする。
    """
    link_color = "#6cb2f5" if dark else "#065fd4"
    tag_color = "#8ab4f8" if dark else "#065fd4"
    body_color = "#e8e8e8" if dark else "#222222"
    muted = "#aaaaaa" if dark else "#606060"
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return (f'<p style="margin:0; color:{muted}">'
                f'（説明はありません）</p>')
    paragraphs = []
    current = []
    for line in normalized.split("\n"):
        if line.strip():
            current.append(_desc_line_html(line, link_color, tag_color))
        elif current:
            paragraphs.append(current)
            current = []
    if current:
        paragraphs.append(current)
    body = "".join(
        '<p style="margin:0 0 10px 0">' + "<br>".join(lines) + "</p>"
        for lines in paragraphs)
    return (f'<div style="line-height:155%; color:{body_color}">'
            f'{body}</div>')


def description_display(text, expanded=False, dark=True):
    """説明文の表示用HTMLと省略有無を返す純関数。

    省略される長さで折りたたみ中なら冒頭プレビューだけを控えめな
    色で出し、展開時・短い説明では全文HTMLを出す。表示側は
    内部スクロールしない欄にこれを入れ、タブ全体のスクロールで
    全文を読む形にする（二重スクロール回避）。
    """
    preview, truncated = description_preview(text)
    if truncated and not expanded:
        muted = "#aaaaaa" if dark else "#606060"
        body = html.escape(preview).replace("\n", "<br>")
        return (f'<div style="line-height:155%; color:{muted}">'
                f'{body}</div>'), True
    return description_html(text, dark=dark), truncated


# ---------------------------------------------------------------- 通常コメント表示

COMMENT_PREVIEW_MAX_CHARS = 280
COMMENT_PREVIEW_MAX_LINES = 6


def comment_preview(text, max_chars=COMMENT_PREVIEW_MAX_CHARS,
                    max_lines=COMMENT_PREVIEW_MAX_LINES):
    """長文コメントの折りたたみ表示 (文字列, 省略したか) を返す純関数。

    行数か文字数のどちらかを超えたら冒頭だけを出し、表示側が
    「もっと読む」で全文へ切り替える。短いコメントはそのまま。
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.strip("\n")
    lines = normalized.split("\n") if normalized else []
    truncated = len(lines) > max_lines or len(normalized) > max_chars
    if not truncated:
        return normalized, False
    preview = "\n".join(lines[:max_lines])
    if len(preview) > max_chars:
        preview = preview[:max_chars].rstrip()
    return preview.rstrip() + "…", True


def comment_html(comment, dark=True, expanded=False):
    """通常コメント1件の表示用 (HTML, 省略したか) を返す純関数。

    ライブチャットと同じ作法で、投稿者本人は黄背景に黒文字、
    固定コメントは見出し＋薄い区別、投稿時刻・高評価・返信数は
    控えめな小さい文字にする。本文は段落・改行を保持し、URLは
    リンク、0:00形式のタイムスタンプは seek:秒 のリンク
    （クリックでシーク）、ハッシュタグは色分けする。長文は
    折りたたみ、comment-toggle リンクで開閉する。本文・名前・
    メタはすべてエスケープする。
    """
    comment = comment or {}
    colors = _CHAT_COLORS[bool(dark)]
    body_color = colors["body"]
    muted = colors["author"]
    link_color = "#6cb2f5" if dark else "#065fd4"
    tag_color = "#8ab4f8" if dark else "#065fd4"
    parts = []
    if comment.get("pinned"):
        parts.append(
            f'<p style="margin:0 0 3px 0; color:{muted}; '
            f'font-size:11px"><b>固定されたコメント</b></p>')
    author = html.escape(str(comment.get("author") or "（名前なし）"))
    if comment.get("is_creator"):
        head = (f'<span style="background-color:{colors["owner_bg"]};'
                f'color:{colors["owner_text"]}"><b>&nbsp;{author}'
                f'&nbsp;</b></span>'
                f' <span style="color:{muted}; font-size:11px">投稿者</span>')
    else:
        head = f'<span style="color:{body_color}"><b>{author}</b></span>'
    if comment.get("published"):
        head += (f' <span style="color:{muted}; font-size:11px">'
                 f'{html.escape(str(comment["published"]))}</span>')
    parts.append(f'<p style="margin:0 0 3px 0">{head}</p>')

    text, truncated = comment_preview(comment.get("text") or "")
    if expanded:
        text = (comment.get("text") or "").replace("\r\n", "\n") \
            .replace("\r", "\n").strip("\n")
    paragraphs = []
    current = []
    for line in text.split("\n"):
        if line.strip():
            current.append(_desc_line_html(line, link_color, tag_color))
        elif current:
            paragraphs.append(current)
            current = []
    if current:
        paragraphs.append(current)
    body = "".join(
        '<p style="margin:0 0 6px 0">' + "<br>".join(lines) + "</p>"
        for lines in paragraphs)
    if body:
        parts.append(body)
    if truncated:
        label = "閉じる" if expanded else "もっと読む"
        parts.append(
            f'<p style="margin:0 0 4px 0">'
            f'<a href="comment-toggle" style="color:{muted}; '
            f'text-decoration:none"><b>{label}</b></a></p>')
    meta = []
    if comment.get("likes"):
        meta.append(f'高評価 {html.escape(str(comment["likes"]))}')
    if comment.get("replies"):
        meta.append(f'返信 {html.escape(str(comment["replies"]))}')
    if meta:
        parts.append(
            f'<p style="margin:2px 0 0 0; color:{muted}; '
            f'font-size:11px">{"&nbsp;&nbsp;&nbsp;".join(meta)}</p>')
    page = (f'<div style="line-height:150%; color:{body_color}">'
            f'{"".join(parts)}</div>')
    return page, truncated


def capped_list_height(total_height, cap=210):
    """一覧欄の高さを内容に合わせつつ上限で止める純関数。

    チャプター欄のように件数が少ない一覧は、内容ぴったりの高さに
    して空欄を作らず、多いときだけ内部スクロールにする。
    """
    try:
        total = int(total_height)
    except (TypeError, ValueError):
        return 0
    if total <= 0:
        return 0
    return min(total, max(0, int(cap)))


def description_preview(text, max_chars=160, max_lines=3):
    """折りたたみ時の冒頭プレビュー (文字列, 省略したか) を返す純関数。"""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in normalized.split("\n")
             if line.strip()]
    if not lines:
        return "（説明はありません）", False
    preview = "\n".join(lines[:max_lines])
    truncated = len(lines) > max_lines
    if len(preview) > max_chars:
        preview = preview[:max_chars].rstrip()
        truncated = True
    if truncated:
        preview += "…"
    return preview, truncated


# ---------------------------------------------------------------- Music
# YouTube Music InnerTube（music.youtube.com）。依存は増やさず、
# 既存のCookie認証（SAPISIDHASH、originはmusic側）を流用する。
# 同期歌詞はWEB_REMIXでは通常歌詞しか返らないため、歌詞取得だけ
# Android Musicクライアント名義でも試す（取れなければ通常歌詞）。

MUSIC_ORIGIN = "https://music.youtube.com"
# WEB_REMIXクライアントの公開APIキー（利用者個人の認証情報ではない）
MUSIC_API_KEY = "AIzaSyC9XL3ZjWddXya6X74dJoCTL-WEYFDNX30"

# 検索フィルタ（InnerTubeのparams。カテゴリ絞り込み）
MUSIC_SEARCH_PARAMS = {
    "all": None,
    "songs": "EgWKAQIIAWoKEAkQBRAKEAMQBA==",
    "videos": "EgWKAQIQAWoKEAkQBRAKEAMQBA==",
    "albums": "EgWKAQIYAWoKEAkQBRAKEAMQBA==",
    "artists": "EgWKAQIgAWoKEAkQBRAKEAMQBA==",
    "playlists": "EgWKAQIoAWoKEAkQBRAKEAMQBA==",
}

# ライブラリ各セクションのbrowseId（要ログイン。履歴だけ手元履歴で代替可）
MUSIC_LIBRARY_BROWSE = {
    "liked": "FEmusic_liked_videos",
    "albums": "FEmusic_liked_albums",
    "artists": "FEmusic_library_corpus_track_artists",
    "playlists": "FEmusic_liked_playlists",
    "history": "FEmusic_history",
}

MUSIC_KIND_LABELS = {
    "song": "曲", "video": "動画", "album": "アルバム",
    "artist": "アーティスト", "playlist": "プレイリスト",
    "profile": "プロフィール", "podcast": "ポッドキャスト",
}


def music_context(mobile=False, on_behalf_of_user=None):
    """Music InnerTubeのcontext。mobile=Trueは同期歌詞取得用。

    ブランド選択時は通常InnerTubeと同じく
    user.onBehalfOfUserを付ける（ホーム・ライブラリ・検索が
    選択チャンネルのものになる想定。同期歌詞のAndroid名義
    でも同じ形で付ける）。
    """
    if mobile:
        context = {"client": {
            "clientName": "ANDROID_MUSIC",
            "clientVersion": "7.27.52",
            "androidSdkVersion": 30,
            "osName": "Android",
            "osVersion": "11",
            "hl": "ja", "gl": "JP",
        }}
    else:
        context = {"client": {
            "clientName": "WEB_REMIX",
            "clientVersion": "1.20250101.01.00",
            "hl": "ja", "gl": "JP",
        }}
    brand_id = normalize_brand_account_id(on_behalf_of_user)
    if brand_id:
        context["user"] = {"onBehalfOfUser": brand_id}
    return context


def music_headers(cookies, timestamp=None):
    headers = innertube_headers(cookies, timestamp, origin=MUSIC_ORIGIN)
    headers["Referer"] = MUSIC_ORIGIN + "/"
    return headers


def music_library_status_text(logged_in, loaded=False):
    """ライブラリ初期表示。ログイン済みなのに未ログイン文言を残さない。"""
    if loaded:
        return ""
    if logged_in:
        return "ライブラリを取得します…"
    return ("ライブラリはログイン連携後に表示されます。\n"
            "マイページの「ログイン」から連携してください。")


def music_response_notice(data):
    """Music応答内の案内文（サインイン要求等）を拾う。無ければNone。

    ライブラリが空のときに「空でした」で終わらせず、サーバー側が
    ログインを認識していないのか等の理由を表示するための診断用。
    """
    texts = []

    def walk(node):
        if isinstance(node, dict):
            for key in ("alertRenderer", "alertWithButtonRenderer",
                        "musicAlertRenderer", "messageRenderer",
                        "musicMessageRenderer"):
                renderer = node.get(key)
                if isinstance(renderer, dict):
                    for field in ("text", "title", "subtitle"):
                        value = renderer.get(field)
                        if isinstance(value, dict):
                            runs = value.get("runs") or []
                            text = "".join(
                                r.get("text") or "" for r in runs
                                if isinstance(r, dict)).strip()
                            if not text:
                                text = (value.get("simpleText") or "").strip()
                            if text:
                                texts.append(text)
            if "signInEndpoint" in node or "signInRequired" in node:
                texts.append("サインインが必要です")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    seen = []
    for text in texts:
        if text not in seen:
            seen.append(text)
    return " / ".join(seen) if seen else None


def _music_runs(node):
    """{runs:[...]} / {simpleText} からrun辞書のリストを返す。"""
    if not isinstance(node, dict):
        return []
    if node.get("simpleText"):
        return [{"text": node["simpleText"]}]
    return [r for r in node.get("runs") or [] if isinstance(r, dict)]


def _music_endpoint_info(endpoint):
    """navigationEndpointから (video_id, browse_id, playlist_id, page_type,
    video_type) を取り出す。"""
    if not isinstance(endpoint, dict):
        return None, None, None, None, None
    watch = endpoint.get("watchEndpoint") or {}
    browse = endpoint.get("browseEndpoint") or {}
    page_type = None
    cfg = (browse.get("browseEndpointContextSupportedConfigs") or {})
    music_cfg = cfg.get("browseEndpointContextMusicConfig") or {}
    page_type = music_cfg.get("pageType")
    video_type = None
    wcfg = (watch.get("watchEndpointMusicSupportedConfigs") or {})
    wmusic = wcfg.get("watchEndpointMusicConfig") or {}
    video_type = wmusic.get("musicVideoType")
    return (watch.get("videoId"), browse.get("browseId"),
            watch.get("playlistId"), page_type, video_type)


def _music_kind(video_id, browse_id, playlist_id, page_type, video_type):
    if page_type:
        if "ALBUM" in page_type:
            return "album"
        if "ARTIST" in page_type:
            return "artist"
        if "PLAYLIST" in page_type:
            return "playlist"
        if "PROFILE" in page_type or "USER" in page_type:
            return "profile"
        if "PODCAST" in page_type:
            return "podcast"
    if browse_id:
        if browse_id.startswith("MPRE"):
            return "album"
        if browse_id.startswith(("UC", "MPLAUC")):
            return "artist"
        if browse_id.startswith("MPSP"):
            return "podcast"
        if browse_id.startswith(("VL", "PL", "RD", "OLAK")):
            return "playlist"
    if video_id:
        if video_type and "ATV" not in video_type:
            return "video"
        return "song"
    if playlist_id:
        return "playlist"
    return None


def _music_thumbnail_url(renderer):
    """レンダラー内のサムネイルから最大のURLを取る。"""
    best = None
    best_w = -1
    stack = [renderer]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            thumbs = node.get("thumbnails")
            if isinstance(thumbs, list):
                for t in thumbs:
                    if isinstance(t, dict) and t.get("url"):
                        w = t.get("width") or 0
                        if w >= best_w:
                            best, best_w = t["url"], w
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return best


def _music_entry(title, kind, video_id=None, browse_id=None,
                 playlist_id=None, artist="", album="", duration=None,
                 thumbnail=None, subtitle="", shelf="", explicit=False):
    return {
        "id": video_id or browse_id or playlist_id,
        "video_id": video_id,
        "browse_id": browse_id,
        "playlist_id": playlist_id,
        "kind": kind,
        "title": title or "(無題)",
        "channel": artist,
        "artist": artist,
        "album": album,
        "duration": duration,
        "thumbnail": thumbnail,
        "subtitle": subtitle,
        "shelf": shelf,
        "explicit": bool(explicit),
        "url": (f"https://www.youtube.com/watch?v={video_id}"
                if video_id else ""),
        "is_shorts": False,
        "is_live": False,
    }


def _parse_music_responsive_item(renderer, shelf=""):
    """musicResponsiveListItemRenderer（曲・アルバム等の行）を解釈する。"""
    columns = []
    for col in renderer.get("flexColumns") or []:
        inner = col.get("musicResponsiveListItemFlexColumnRenderer") or {}
        columns.append(_music_runs(inner.get("text")))
    if not columns or not columns[0]:
        return None
    title = "".join(r.get("text", "") for r in columns[0]).strip()
    if not title:
        return None
    video_id = browse_id = playlist_id = page_type = video_type = None

    def absorb(endpoint):
        nonlocal video_id, browse_id, playlist_id, page_type, video_type
        v, b, p, pt, vt = _music_endpoint_info(endpoint)
        video_id = video_id or v
        browse_id = browse_id or b
        playlist_id = playlist_id or p
        page_type = page_type or pt
        video_type = video_type or vt

    absorb(renderer.get("navigationEndpoint"))
    for run in columns[0]:
        absorb(run.get("navigationEndpoint"))
    # サムネイル上の再生ボタン（曲のvideoIdはここにだけある場合がある）
    overlay = renderer.get("overlay") or {}
    stack = [overlay]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if "playNavigationEndpoint" in node:
                absorb(node.get("playNavigationEndpoint"))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)

    artist = ""
    album = ""
    subtitle_parts = []
    duration = None
    for col in columns[1:]:
        for run in col:
            text = run.get("text", "")
            if text.strip():
                subtitle_parts.append(text.strip())
            v, b, _p, pt, _vt = _music_endpoint_info(
                run.get("navigationEndpoint"))
            if b and (pt and "ARTIST" in pt or b.startswith("UC")):
                artist = artist or text.strip()
            elif b and (pt and "ALBUM" in pt or b.startswith("MPRE")):
                album = album or text.strip()
            if duration is None:
                duration = _duration_text_seconds(text.strip())
    for col in renderer.get("fixedColumns") or []:
        inner = col.get("musicResponsiveListItemFixedColumnRenderer") or {}
        text = _runs_text(inner.get("text")).strip()
        if duration is None:
            duration = _duration_text_seconds(text)
    if not artist and len(columns) > 1:
        # アーティストリンクが無い行（ライブラリ等）は副題の先頭を拾う。
        # ただし「曲」「アルバム」等の種別語や年・再生回数は除く。
        for part in subtitle_parts:
            if part in ("曲", "動画", "アルバム", "シングル", "EP",
                        "プレイリスト", "アーティスト", "Song", "Video",
                        "Album", "Single", "Playlist", "Artist"):
                continue
            if re.fullmatch(r"\d{4}", part) or "回視聴" in part \
                    or _duration_text_seconds(part) is not None:
                continue
            artist = part
            break
    explicit = "MUSIC_EXPLICIT_BADGE" in json.dumps(
        renderer.get("badges") or [], ensure_ascii=False)
    kind = _music_kind(video_id, browse_id, playlist_id,
                       page_type, video_type)
    if not kind:
        return None
    return _music_entry(
        title, kind, video_id, browse_id, playlist_id, artist, album,
        duration, _music_thumbnail_url(renderer.get("thumbnail")),
        " • ".join(subtitle_parts), shelf, explicit)


def _parse_music_two_row_item(renderer, shelf=""):
    """musicTwoRowItemRenderer（ホームのカード等）を解釈する。"""
    title = _runs_text(renderer.get("title")).strip()
    if not title:
        return None
    video_id, browse_id, playlist_id, page_type, video_type = \
        _music_endpoint_info(renderer.get("navigationEndpoint"))
    subtitle_runs = _music_runs(renderer.get("subtitle"))
    subtitle = "".join(r.get("text", "") for r in subtitle_runs).strip()
    artist = ""
    for run in subtitle_runs:
        _v, b, _p, pt, _vt = _music_endpoint_info(
            run.get("navigationEndpoint"))
        if b and (pt and "ARTIST" in pt or b.startswith("UC")):
            artist = run.get("text", "").strip()
            break
    if not artist and subtitle:
        parts = [p.strip() for p in re.split(r"[•·]", subtitle)
                 if p.strip()]
        for part in parts:
            if part in ("曲", "動画", "アルバム", "シングル", "EP",
                        "プレイリスト", "Song", "Video", "Album",
                        "Single", "Playlist") \
                    or re.fullmatch(r"\d{4}", part):
                continue
            artist = part
            break
    kind = _music_kind(video_id, browse_id, playlist_id,
                       page_type, video_type)
    if not kind:
        return None
    return _music_entry(
        title, kind, video_id, browse_id, playlist_id, artist, "",
        None, _music_thumbnail_url(renderer.get("thumbnailRenderer")),
        subtitle, shelf)


def music_entry_key(entry):
    """Music項目の重複判定キー（種別＋ID＋タイトル）。

    同じ曲が複数の棚／ページに出るホームの重複排除に使う。
    IDが同じでも種別やタイトルが違えば別項目として残す。
    """
    entry = entry or {}
    return (entry.get("kind"),
            entry.get("video_id") or entry.get("browse_id")
            or entry.get("playlist_id"),
            entry.get("title"))


def parse_music_items(data, limit=100, dedupe=True):
    """Music応答から曲・アルバム・アーティスト・プレイリストを抜き出す。

    棚（shelf）の見出しは entry["shelf"] に入れる。同じ項目が複数の棚に
    出るホーム等では dedupe=True で先勝ちにし、アルバム曲順のような
    重複がありうる一覧では dedupe=False を使う。
    """
    items = []
    seen = set()

    def add(entry):
        if not entry or len(items) >= limit:
            return
        if dedupe:
            key = music_entry_key(entry)
            if key in seen:
                return
            seen.add(key)
        items.append(entry)

    def shelf_title(renderer):
        header = renderer.get("header") or {}
        for key in ("musicCarouselShelfBasicHeaderRenderer",
                    "musicShelfRenderer", "musicCardShelfHeaderBasicRenderer"):
            inner = header.get(key) or {}
            title = _runs_text(inner.get("title")).strip()
            if title:
                return title
        return _runs_text(renderer.get("title")).strip()

    def walk(node, shelf):
        if len(items) >= limit:
            return
        if isinstance(node, dict):
            for key in ("musicCarouselShelfRenderer", "musicShelfRenderer",
                        "musicCardShelfRenderer",
                        "musicPlaylistShelfRenderer"):
                if key in node and isinstance(node[key], dict):
                    renderer = node[key]
                    title = shelf_title(renderer) or shelf
                    walk(renderer.get("contents"), title)
                    return
            if "musicResponsiveListItemRenderer" in node:
                add(_parse_music_responsive_item(
                    node["musicResponsiveListItemRenderer"], shelf))
                return
            if "musicTwoRowItemRenderer" in node:
                add(_parse_music_two_row_item(
                    node["musicTwoRowItemRenderer"], shelf))
                return
            for value in node.values():
                walk(value, shelf)
        elif isinstance(node, list):
            for value in node:
                walk(value, shelf)

    walk(data, "")
    return items


def parse_music_collection(data, limit=200):
    """アルバム／アーティスト／プレイリストのページを解釈する。"""
    title = ""
    subtitle = ""
    thumbnail = None
    stack = [data]
    header_keys = ("musicDetailHeaderRenderer",
                   "musicImmersiveHeaderRenderer",
                   "musicVisualHeaderRenderer",
                   "musicEditablePlaylistDetailHeaderRenderer")
    while stack and not title:
        node = stack.pop()
        if isinstance(node, dict):
            for key in header_keys:
                if key in node and isinstance(node[key], dict):
                    header = node[key]
                    inner = header.get("header") or {}
                    for cand in (header, inner.get(
                            "musicDetailHeaderRenderer") or {}):
                        title = title or _runs_text(
                            cand.get("title")).strip()
                        subtitle = subtitle or _runs_text(
                            cand.get("subtitle")).strip()
                        thumbnail = thumbnail or _music_thumbnail_url(
                            cand.get("thumbnail"))
                    break
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return {
        "title": title,
        "subtitle": subtitle,
        "thumbnail": thumbnail,
        "items": parse_music_items(data, limit=limit, dedupe=False),
    }


# ---- Musicホームの続き読み込み（continuation）

_MUSIC_SHELF_RENDERERS = (
    "musicCarouselShelfRenderer", "musicShelfRenderer",
    "musicCardShelfRenderer", "musicPlaylistShelfRenderer",
)


def music_home_continuation_token(data):
    """Musicホーム応答から次のページのcontinuationトークンを取る。

    形は2通りある:
    - sectionListRenderer / sectionListContinuation の
      continuations[].nextContinuationData.continuation（初回ページ）
    - 棚の外に置かれた continuationItemRenderer の
      continuationEndpoint.continuationCommand.token（続きページの
      appendContinuationItemsAction 等）
    棚（shelf）の内側にあるcontinuationは棚単体の続きなので拾わない。
    無ければNone。
    """
    section_tokens = []
    item_tokens = []

    def continuations_token(renderer):
        for cont in renderer.get("continuations") or []:
            if not isinstance(cont, dict):
                continue
            for key in ("nextContinuationData", "reloadContinuationData"):
                inner = cont.get(key)
                if isinstance(inner, dict) and inner.get("continuation"):
                    return inner["continuation"]
        return None

    def walk(node, in_shelf):
        if isinstance(node, dict):
            for key in ("sectionListRenderer", "sectionListContinuation"):
                inner = node.get(key)
                if isinstance(inner, dict):
                    token = continuations_token(inner)
                    if token:
                        section_tokens.append(token)
            if not in_shelf:
                renderer = node.get("continuationItemRenderer")
                if isinstance(renderer, dict):
                    try:
                        token = (renderer["continuationEndpoint"]
                                 ["continuationCommand"]["token"])
                    except (KeyError, TypeError):
                        token = None
                    if token:
                        item_tokens.append(token)
            child_in_shelf = in_shelf or any(
                key in node for key in _MUSIC_SHELF_RENDERERS)
            for value in node.values():
                walk(value, child_in_shelf)
        elif isinstance(node, list):
            for value in node:
                walk(value, in_shelf)

    walk(data, False)
    if section_tokens:
        return section_tokens[0]
    if item_tokens:
        return item_tokens[0]
    return None


def parse_music_home_page(data, limit=120):
    """Musicホーム1ページ分を {items, continuation} で返す。"""
    return {
        "items": parse_music_items(data, limit=limit),
        "continuation": music_home_continuation_token(data),
    }


def new_music_entries(existing, candidates):
    """candidatesのうちexistingにも候補内にも重複しない分だけ返す。

    続きページを既存リストへ足すときの重複排除（先勝ち）。
    """
    seen = {music_entry_key(entry) for entry in existing or []}
    fresh = []
    for entry in candidates or []:
        key = music_entry_key(entry)
        if key in seen:
            continue
        seen.add(key)
        fresh.append(entry)
    return fresh


def next_music_home_continuation(previous, received):
    """続きページで受け取ったトークンを次回用に確定する。

    同じトークンが返ってきたら、同じページを繰り返し取る無限ループに
    なるため「続きはここまで」としてNoneにする。
    """
    if not received or received == previous:
        return None
    return received


def music_home_should_load_more(value, maximum, page_step,
                                has_continuation, loading, margin=10,
                                now=None, retry_after=0.0):
    """スクロール位置が末尾近くで、続きを自動取得すべきか。

    value / maximum / page_step は縦スクロールバーの値（行単位）。
    表示範囲の下端が末尾からmargin行以内に入ったら取得する。
    リストが画面に収まってスクロールできない（maximum=0）場合は
    自動取得せず「もっと見る」ボタンに任せる。失敗直後の
    クールダウン（retry_after）中も自動取得しない。
    """
    if not has_continuation or loading:
        return False
    if now is not None and now < retry_after:
        return False
    try:
        value = float(value)
        maximum = float(maximum)
        page_step = max(float(page_step), 0.0)
    except (TypeError, ValueError):
        return False
    if maximum <= 0:
        return False
    return value + page_step >= maximum - margin


def music_home_status_text(count, has_continuation, added=None):
    """Musicホームの状態表示（件数＋続きの有無）。"""
    if not count:
        return "Musicホームを取得できませんでした（空の応答）。"
    text = f"おすすめ: {count}件"
    if added is not None:
        text += (f"（+{added}件）" if added
                 else "（新しい項目はありませんでした）")
    text += "（続きあり）" if has_continuation else "（続きはここまで）"
    return text


def music_entry_label(entry):
    """Music一覧の1行表示テキスト。"""
    title = entry.get("title") or "(無題)"
    kind = entry.get("kind")
    prefix = ""
    if kind and kind not in ("song", "video"):
        prefix = f"[{MUSIC_KIND_LABELS.get(kind, kind)}] "
    meta = []
    if entry.get("artist") or entry.get("channel"):
        meta.append(entry.get("artist") or entry.get("channel"))
    if entry.get("album"):
        meta.append(entry["album"])
    if entry.get("duration"):
        meta.append(format_time(entry["duration"]))
    if entry.get("explicit"):
        meta.append("E")
    label = prefix + title
    if meta:
        label += " — " + " / ".join(str(m) for m in meta)
    return label


# ---------------------------------------------------------------- リスト行
# 動画／Musicリストのカスタム行（youtube_player.VideoRowDelegate）が
# 描く部品。1行テキスト（entry_label）とは別に、タイトル2行＋
# チャンネル名1行＋メタ1行へ分けて渡す。描画側はここで作った辞書を
# itemに持たせ、表示中の行だけ描くので大量行でも重くならない。

def entry_video_id(entry):
    """再生中判定に使う動画ID。Musicのアルバム等（browse_id）は除く。"""
    if not entry:
        return None
    video_id = entry.get("video_id") or entry.get("id")
    if video_id and _VIDEO_ID_RE.match(str(video_id)):
        return str(video_id)
    return video_id_from_url(entry.get("url") or "")


def is_now_playing_entry(entry, current_video_id):
    """entryが現在再生中の動画かどうか。"""
    if not current_video_id:
        return False
    return entry_video_id(entry) == str(current_video_id)


def video_row_parts(entry, extra=""):
    """リスト行の表示部品を作る。

    戻り値: {title, channel, meta, badge, duration_text, tooltip}
    - badge: サムネイル左上の小バッジ（"Shorts"／"ライブ"／
      Musicの種別名。曲・通常動画は空）
    - duration_text: サムネイル右下の再生時間（無ければ空）
    - meta: 投稿日・アルバム名・E・extra（履歴の「○○から」等）を
      "・" でつないだ1行
    - tooltip: 全文（タイトル／チャンネル／メタ＋再生時間）
    """
    entry = entry or {}
    title = " ".join(str(entry.get("title") or "(無題)").split())
    kind = entry.get("kind")
    channel = str(entry.get("artist") or entry.get("channel") or "")
    if not channel and kind:
        # アルバム／アーティスト等は歌手名がsubtitle側にしか無いことがある
        channel = str(entry.get("subtitle") or "")
    badge = ""
    if entry.get("is_shorts") or is_shorts_entry(entry):
        badge = "Shorts"
    elif entry.get("is_live"):
        badge = "ライブ"
    elif kind and kind not in ("song", "video"):
        badge = MUSIC_KIND_LABELS.get(kind, str(kind))
    duration = entry.get("duration")
    duration_text = format_time(duration) if duration else ""
    meta = []
    album = entry.get("album")
    if album and str(album) != title:
        meta.append(str(album))
    published = format_published(entry.get("published"))
    if published:
        meta.append(published)
    if entry.get("is_live") and badge != "ライブ":
        meta.append("ライブ")
    if entry.get("explicit"):
        meta.append("E")
    if extra:
        meta.append(str(extra))
    meta_text = "・".join(meta)
    tooltip_lines = [title]
    if channel:
        tooltip_lines.append(channel)
    detail = "・".join(
        part for part in (meta_text, duration_text) if part)
    if detail:
        tooltip_lines.append(detail)
    return {
        "title": title,
        "channel": channel,
        "meta": meta_text,
        "badge": badge,
        "duration_text": duration_text,
        "tooltip": "\n".join(tooltip_lines),
    }


def video_row_height(title_line_h, channel_line_h, meta_line_h,
                     thumb_h=63):
    """リスト行の高さ。タイトル2行＋チャンネル＋メタが収まる最小値。

    サムネイル（112x63）＋上下余白12pxを下限にし、フォントが大きい
    環境では文字側に合わせて伸ばす。nico-playerの82pxより少し詰めて、
    縦1080の右パネルで見える件数を確保する。
    """
    text_h = 6 + int(title_line_h) * 2 + 2 + int(channel_line_h) \
        + 1 + int(meta_line_h) + 6
    return max(int(thumb_h) + 12, text_h)


def parse_music_lyrics_browse_id(data):
    """next応答から歌詞タブのbrowseId（MPLY…）を取り出す。無ければNone。"""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            browse = node.get("browseEndpoint") or {}
            browse_id = browse.get("browseId") or ""
            if isinstance(browse_id, str) and browse_id.startswith("MPLY"):
                return browse_id
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def parse_music_lyrics(data):
    """歌詞browse応答を解釈する。

    同期歌詞（timedLyricsData）があれば行ごとの開始・終了秒付きで、
    無ければ通常歌詞テキストで返す。どちらも無ければNone。
    """
    timed = None
    plain = ""
    source = ""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if timed is None and isinstance(
                    node.get("timedLyricsData"), list):
                timed = node["timedLyricsData"]
            shelf = node.get("musicDescriptionShelfRenderer")
            if isinstance(shelf, dict):
                if not plain:
                    plain = _runs_text(shelf.get("description")).strip()
                if not source:
                    source = _runs_text(shelf.get("footer")).strip()
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    lines = []
    for raw in timed or []:
        if not isinstance(raw, dict):
            continue
        cue = raw.get("cueRange") or {}
        try:
            start = int(cue.get("startTimeMilliseconds")) / 1000.0
            end = int(cue.get("endTimeMilliseconds")) / 1000.0
        except (TypeError, ValueError):
            continue
        text = (raw.get("lyricLine") or "").strip()
        lines.append({"start": start, "end": end, "text": text})
    lines.sort(key=lambda line: line["start"])
    if lines:
        return {"timed": True, "lines": lines,
                "text": "\n".join(line["text"] for line in lines),
                "source": source}
    if plain:
        return {"timed": False,
                "lines": [{"start": None, "end": None, "text": line}
                          for line in plain.split("\n")],
                "text": plain, "source": source}
    return None


def lyric_index_at(lines, position):
    """再生位置に対応する歌詞行の番号。最初の行より前は-1。"""
    if not lines or position is None:
        return -1
    index = -1
    for i, line in enumerate(lines):
        start = line.get("start")
        if start is None:
            return -1
        if start <= position:
            index = i
        else:
            break
    return index


def queue_next_index(length, current, repeat="off", shuffle=False,
                     rand=None, direction=1):
    """キューの次（direction=-1で前）の番号。無ければNone。

    repeat: "off" | "all" | "one"。shuffle時は現在以外から
    rand（0以上1未満の数値）で選ぶ。前へはシャッフルでも単純に前へ。
    """
    if length <= 0:
        return None
    if current is None or current < 0 or current >= length:
        return 0 if direction > 0 else length - 1
    if direction > 0 and repeat == "one":
        return current
    if direction > 0 and shuffle and length > 1:
        r = rand if isinstance(rand, (int, float)) else 0.0
        pick = int(r * (length - 1))
        pick = max(0, min(length - 2, pick))
        return pick if pick < current else pick + 1
    nxt = current + (1 if direction > 0 else -1)
    if 0 <= nxt < length:
        return nxt
    if repeat == "all":
        return 0 if direction > 0 else length - 1
    return None


# ---------------------------------------------------------------------------
# 再生操作（nico-player寄せ）: キーボード・クリック・相対シーク・リピート
# GUI（Qt）に依存しない判定だけをここに置き、単体テストできるようにする。
# ---------------------------------------------------------------------------

PLAYBACK_SEEK_STEP = 10.0     # ← / → と10秒送り/戻しボタンで動かす秒数
PLAYBACK_VOLUME_STEP = 5      # ↑ / ↓ で変える音量の段（0〜100）
CLICK_TOGGLE_DEBOUNCE = 0.25  # 動画クリック／スペースの二重切り替え防止（秒）

# キー名（GUI側でQt.Key_*から変換）→ 動作の名前
PLAYBACK_KEYS = {
    "left": "seek_back",
    "right": "seek_forward",
    "up": "volume_up",
    "down": "volume_down",
    "f": "fullscreen",
    "f11": "fullscreen",
    "space": "toggle_pause",
    "escape": "exit_fullscreen",
}

_ARROW_ACTIONS = ("seek_back", "seek_forward", "volume_up", "volume_down")
# 文字入力として扱うフォーカス種別（スペースやFを奪わない）
_TEXT_FOCUS_KINDS = ("text", "combo", "spin")


def playback_key_action(key_name, *, modifiers=(), focus_kind=None,
                        modal=False, popup=False, window_allowed=True):
    """キーを再生操作として扱うなら動作名を、扱わないならNoneを返す。

    nico-playerの playback_key_action のフォーカス判定を移植したもの。
    focus_kind は GUI 側で判定した種別:
      "text"（文字入力欄）/ "combo" / "spin" / "slider" / "list" / その他None

    * Ctrl / Shift / Alt / Meta が付いているキーは横取りしない
    * ダイアログ・ポップアップ表示中、対象外ウィンドウのキーは対象外
    * 文字入力中は全て対象外（空白やFをそのまま打てるように）
    * スライダー・一覧にフォーカスがある矢印キーは、その部品自身の
      移動・微調整に任せる（10秒送りや音量変更と取り合わない）
    """
    action = PLAYBACK_KEYS.get(key_name)
    if action is None:
        return None
    if modifiers:
        return None
    if modal or popup or not window_allowed:
        return None
    # Escは文字入力中でも全画面を抜けるために通す
    # （ダイアログ表示中は上のmodal判定で弾かれる）
    if focus_kind in _TEXT_FOCUS_KINDS and action != "exit_fullscreen":
        return None
    if action in _ARROW_ACTIONS and focus_kind in ("slider", "list"):
        return None
    return action


def seek_relative_target(position, delta, duration=None):
    """相対シークの到達位置。0〜尺の範囲に丸める（尺不明なら下限のみ）。

    ライブDVRでは duration がライブ端になるため、前送りもそこで止まる。
    位置が読めない場合はNone（シークしない）。
    """
    try:
        pos = float(position)
        step = float(delta)
    except (TypeError, ValueError):
        return None
    target = max(0.0, pos + step)
    try:
        dur = float(duration) if duration else 0.0
    except (TypeError, ValueError):
        dur = 0.0
    if dur > 0:
        target = min(target, dur)
    return target


def volume_nudge_target(current, delta):
    """↑ / ↓ キーでの音量の到達値（0〜100に丸める）。読めなければNone。"""
    try:
        return max(0, min(100, int(current) + int(delta)))
    except (TypeError, ValueError):
        return None


def click_toggle_due(last_at, now, debounce=CLICK_TOGGLE_DEBOUNCE):
    """動画クリック／スペースで再生・停止を切り替えてよい時刻か。

    クリックがmpvとQtの両方から届いても二重に切り替えないための
    デバウンス判定（nico-playerと同じ0.25秒）。
    """
    try:
        return float(now) - float(last_at or 0.0) >= float(debounce)
    except (TypeError, ValueError):
        return True


# ---------------------------------------------------------------------------
# 分離パネルの追従（nico-playerのマグネット）
# 分離中、右パネルをメインウィンドウの右横へ吸着させる判定と配置計算。
# Qtのgeometry/move/resizeはGUI側が行い、ここは数値だけを扱う。
# ---------------------------------------------------------------------------

PANEL_MAGNET_GAP = 8  # メインウィンドウ右端と分離パネルの間隔（nicoと同じ）


def panel_magnet_should_sync(detached, magnet_on, *, fullscreen=False,
                             minimized=False):
    """分離パネルをメインウィンドウ横へ吸着し直してよいか。

    追従OFF・合体中は自由配置なので触らない。全画面中はメインの
    geometryが画面全体になり、吸着させるとパネルが画面外へ飛ぶため
    その場に残す（全画面を抜けたときの移動・リサイズで吸着し直す）。
    最小化中もgeometryが当てにならないので触らない。
    """
    return bool(detached and magnet_on
                and not fullscreen and not minimized)


def detached_panel_geometry(main_x, main_y, main_w, main_h, panel_w,
                            gap=PANEL_MAGNET_GAP):
    """吸着先の分離パネルgeometry (x, y, w, h)。

    nico-playerと同じく、メインウィンドウの右横（gapだけ空ける）に
    上端をそろえ、高さはメインに合わせ、幅はパネルの今の幅を保つ。
    画面端への丸めはしない（nicoと同じで、右端に寄せるとはみ出す）。
    """
    return (int(main_x) + int(main_w) + int(gap), int(main_y),
            max(1, int(panel_w)), max(1, int(main_h)))


def slider_ratio_from_pos(x, groove_x, groove_width, handle_width,
                          inverted=False):
    """シークバーのクリック位置から値の割合（0〜1）を出す。

    ClickSeekSlider（nico-player移植）が使う純粋計算。溝の幅から
    つまみ幅を引いた可動域で割り、両端で丸める。
    """
    try:
        track = float(groove_width) - float(handle_width)
        if track <= 0:
            return None
        pos = float(x) - float(groove_x) - float(handle_width) / 2.0
    except (TypeError, ValueError):
        return None
    ratio = min(1.0, max(0.0, pos / track))
    return 1.0 - ratio if inverted else ratio


# キューの出どころ。明示的なリスト（再生リスト／Musicキュー）は
# 連続再生の対象で、おすすめ・検索・履歴・登録新着などの
# 眺める系リストは「自動」では1本で止まる。
QUEUE_ORIGINS_EXPLICIT = ("playlist", "music")


def continuous_mode_from_settings(settings):
    """設定から連続再生モード（auto/always/never）を出す純関数。"""
    mode = (settings or {}).get("continuous_mode")
    if mode in ("auto", "always", "never"):
        return mode
    return "auto"


def continuous_allowed(mode, queue_origin=None):
    """この出どころのキューで次へ自動で進んでよいか。"""
    if mode == "always":
        return True
    if mode == "never":
        return False
    return queue_origin in QUEUE_ORIGINS_EXPLICIT


def next_continuous_mode(mode):
    """操作バーのトグルで回す順（自動→常時→なし→自動）。"""
    order = ("auto", "always", "never")
    idx = order.index(mode) if mode in order else -1
    return order[(idx + 1) % len(order)]


def eof_repeat_action(*, queue_length=0, repeat="off", is_shorts=False,
                      shorts_loop=False, sabr_active=False,
                      continuous=True):
    """動画終了時（EOF）に何をするか。

    戻り値:
      "shorts_priority" … Shortsループが優先（ここでは何もしない。
                          直接経路はloop-file、SABRは中継張り替え側で回る）
      "queue"           … キューがあるので従来のキュー送りに任せる
                          （リピート全体／1曲もqueue_next_indexで処理）
      "restart_relay"   … キュー無しリピートでSABR中継を先頭から張り替え
      "seek_zero"       … キュー無しリピートで先頭へシークして再生
      None              … 何もしない

    リピートのためにmpvのloop-fileは使わない。SABR中継は1回限りの
    ストリームで、loop-file=infにすると中継のEOFをmpv側で回そうとして
    干渉するため。Shortsループだけが従来どおりloop-file／張り替えを使う。
    キュー無しの「全体」は繰り返す対象が今の1本だけなので1曲と同じ扱い。

    優先順位: Shortsループ ＞ リピート1曲（同じ1本の繰り返し）＞
    連続再生OFFで停止 ＞ キューの次へ（リピート全体の巻き戻しと
    シャッフルも「別の1本へ進む」ので連続再生OFFでは止まる）。
    手動の次へ／前へはこの判定を通らないのでOFFでも効く。
    """
    if is_shorts and shorts_loop:
        return "shorts_priority"
    if queue_length and queue_length > 0:
        if continuous or repeat == "one":
            return "queue"
        return None
    if repeat in ("one", "all"):
        return "restart_relay" if sabr_active else "seek_zero"
    return None


# ---------------------------------------------------------------------------
# 常設検索バー（nico-player式にタブ群の上へ置く）
# ---------------------------------------------------------------------------

def search_bar_route(music_mode=False, subtitle_list_mode=False):
    """常設検索バーの検索先・表示・切り替え先を決める。

    動画モードでは通常検索、MusicモードではMusic検索になる。
    どちらも検索タブは3番目（index 2）。字幕一覧モードは動画モード
    側の表示なので、そこから検索したら字幕一覧を閉じて検索タブへ
    移る（Musicと字幕一覧は排他なのでMusic側では起きない）。
    """
    if music_mode:
        return {
            "kind": "music",
            "placeholder": "曲・アーティストを検索",
            "tooltip": "YouTube Musicを検索（Enterでも検索）",
            "tab_index": 2,
            "close_subtitle_list": False,
        }
    return {
        "kind": "video",
        "placeholder": "キーワード検索",
        "tooltip": "動画を検索（Enterでも検索）",
        "tab_index": 2,
        "close_subtitle_list": bool(subtitle_list_mode),
    }
