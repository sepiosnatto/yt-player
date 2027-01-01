#!/usr/bin/env python3
"""YouTube用簡易再生ツール YT-player（ログイン連携＋字幕一覧等）。

左に再生画面（libmpv埋め込み）、右にホーム／詳細／検索／マイページ。
ログインは別プロセスの login_helper.py（pywebview/WebView2）で行い、
Cookieを data/cookies.txt に保存してyt-dlpとInnerTubeの両方に使う。
字幕一覧モード・SponsorBlock・通常コメント表示・ライブチャット
（表示・投稿・チャットリプレイ）を実装済み。
Musicモード（ホーム／再生中キュー・歌詞／検索／ライブラリ）も実装済み。

起動（Windows）:
    py -m pip install -r requirements.txt
    （libmpv-2.dll をこのファイルと同じフォルダに置く）
    py youtube_player.py
"""
from __future__ import annotations

import json
import math
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import os
import random
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.error
import urllib.request

# exe版（PyInstaller onedir）では __file__ が _internal/ の中を指すため、
# 基準フォルダは exe と同じ場所にする（data/・downloads/・tools/・
# libmpv-2.dll・deno.exe はすべて exe の隣。yt_core.app_base_dir 参照）。
_IS_FROZEN = bool(getattr(sys, "frozen", False))
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)
import yt_core  # noqa: E402
BASE_DIR = yt_core.app_base_dir(sys.executable, __file__, _IS_FROZEN)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
DATA_DIR = os.path.join(BASE_DIR, "data")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
CHANNELS_PATH = os.path.join(DATA_DIR, "channels.json")
COOKIES_PATH = os.path.join(DATA_DIR, "cookies.txt")
ACCOUNT_PATH = os.path.join(DATA_DIR, "account.json")
PROFILE_DIR = os.path.join(DATA_DIR, "webview2_profile")
LOGIN_HELPER = os.path.join(BASE_DIR, "login_helper.py")
# ⬇ 動画の保存先（nico-playerと同じくアプリと同じフォルダの downloads）
DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")

# mpvのログから音声ストリームのHTTP 403を拾うためのパターン
_HTTP_403_RE = re.compile(r"HTTP error 403|403 Forbidden", re.IGNORECASE)
# 403で音声候補を続けざまに切り替えないためのクールダウン（秒）
_AUDIO_403_COOLDOWN = 1.5
# 通信切断に耐えるための ffmpeg(avformat) 再接続オプション（nico-playerと同じ）。
# 403等の4xxは無限リトライせず、音声候補の切り替え側（_switch_audio_candidate）に任せる。
_STREAM_LAVF_RECONNECT = (
    "reconnect=1,reconnect_streamed=1,reconnect_on_network_error=1,"
    "reconnect_delay_max=5"
)

# libmpv-2.dll をアプリフォルダから読めるようにする。PATH の先頭に
# 置くことで、同梱 deno.exe / ffmpeg.exe も yt-dlp 等から見つかる。
os.environ["PATH"] = BASE_DIR + os.pathsep + os.environ.get("PATH", "")
if hasattr(os, "add_dll_directory"):
    try:
        os.add_dll_directory(BASE_DIR)
    except OSError:
        pass

# exe版のログインは同じ exe の再起動で受ける（run_login_helper 参照）。
# Qt（yt_icons / PySide6）を読む前に分岐し、pywebview と競合させない。
if "--login-helper" in sys.argv[1:]:
    import login_helper  # noqa: E402
    raise SystemExit(login_helper.main(
        [a for a in sys.argv[1:] if a != "--login-helper"]))

import yt_icons  # noqa: E402
import yt_updater  # noqa: E402


# ------------------------------------------------------------------ ログ
# 切り分け用詳細ログは既定OFF（設定→基本、または環境変数
# YT_PLAYER_VERBOSE_LOG=1 で有効化）。既定ではエラーと最小限の
# 状態（フォールバック等）だけを出す。詳細ログでも署名付きURL・
# Cookie値・トークンは yt_core.mask_ytdl_log_text で伏せる。
_VERBOSE_LOG = yt_core.verbose_log_enabled(
    yt_core.load_settings(SETTINGS_PATH))


def _masked_log_args(args):
    return " ".join(
        yt_core.mask_ytdl_log_text(a, max_len=2000) for a in args)


def _safe_print(text):
    # --noconsole の exe では stdout が無い場合があるため握る
    try:
        print(text, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _log(*args, **_kwargs):
    """詳細ログ（既定OFF）。"""
    if _VERBOSE_LOG:
        _safe_print(_masked_log_args(args))


def _warn_log(*args, **_kwargs):
    """エラー・フォールバック等の最小限の状態（常時、伏せ字付き）。"""
    _safe_print(_masked_log_args(args))


def _set_verbose_log(settings):
    global _VERBOSE_LOG
    _VERBOSE_LOG = yt_core.verbose_log_enabled(settings)
    return _VERBOSE_LOG

try:
    from PySide6.QtCore import (
        Qt, QTimer, Signal, QObject, QEvent, QPoint, QRect, QSize, QUrl,
    )
    from PySide6.QtGui import (
        QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QIcon,
        QPainter, QPainterPath, QPixmap,
        QTextDocument, QTextLayout, QTextOption,
    )
    from PySide6.QtWidgets import (
        QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QApplication,
        QButtonGroup, QCheckBox, QComboBox, QDialog,
        QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListView,
        QListWidget,
        QListWidgetItem, QMainWindow, QMenu,
        QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
        QScrollArea, QSlider,
        QSpinBox, QSplitter,
        QSizePolicy, QStackedWidget, QStyledItemDelegate, QStyle,
        QStyleOptionSlider, QTabWidget, QTextEdit, QTextBrowser, QVBoxLayout,
        QWidget,
    )
except ImportError:
    print("PySide6 が見つかりません。先に次を実行してください:\n"
          "    py -m pip install -r requirements.txt")
    raise SystemExit(2)

from yt_update_check import UpdateChecker, UpdateNotice  # noqa: E402


def _app_icon():
    """ウィンドウ／タスクバー用アイコン。読めなければ空の QIcon。

    exe のアイコンリソース（spec の icon=）はエクスプローラー表示用で、
    ウィンドウ左上とタスクバーは Qt 側で setWindowIcon しないと
    既定アイコンのままになる。候補の優先順は
    yt_core.app_icon_candidates 参照（exe の隣 → _MEIPASS → ソース隣）。
    """
    for path in yt_core.app_icon_candidates(
            BASE_DIR, script_dir=_SCRIPT_DIR,
            meipass=getattr(sys, "_MEIPASS", None)):
        if os.path.isfile(path):
            icon = QIcon(path)
            if not icon.isNull():
                return icon
    return QIcon()


# ------------------------------------------------------------------ ワーカー

class Worker(QObject):
    """重い処理を別スレッドで回し、結果をシグナルで返す。

    done/failed は (worker自身, 結果) を送る。受け側はメインスレッドの
    スロットで受けるので、コールバックは必ずメインスレッドで実行される。
    """
    done = Signal(object, object)
    failed = Signal(object, str)

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def start(self):
        def run():
            try:
                self.done.emit(self, self._fn())
            except Exception as e:  # noqa: BLE001
                self.failed.emit(self, str(e))
        threading.Thread(target=run, daemon=True).start()


class ClickSeekSlider(QSlider):
    """クリックした位置へ直接ジャンプするシークバー（nico-player移植）。

    標準のQSliderは溝をクリックしてもページステップ分しか動かない。
    押した位置から値を計算してその場でセットし、確定は既存の
    sliderPressed / sliderReleased（_seeking / on_seek_released）に委ねる。
    そのため確定シークは従来通り _seek_to に乗り、SABR遠距離シークの
    中継張り替えやライブチャット追従もそのまま効く。
    ドラッグ中はマウス移動に追随して値を更新する（シークは離した時点）。
    """

    def _set_value_from_pos(self, x):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        groove = style.subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = style.subControlRect(
            QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        ratio = yt_core.slider_ratio_from_pos(
            x, groove.x(), groove.width(), handle.width(),
            inverted=self.invertedAppearance())
        if ratio is None:
            return
        span = self.maximum() - self.minimum()
        self.setValue(self.minimum() + round(ratio * span))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled():
            self._set_value_from_pos(event.position().x())
            self.setSliderDown(True)
            self.sliderPressed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown() and (event.buttons() & Qt.LeftButton):
            self._set_value_from_pos(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)



_FS_OVERLAY_BTN_QSS = """
    QPushButton {
        background-color: rgba(20, 20, 20, 110);
        color: rgba(255, 255, 255, 190);
        border: 1px solid rgba(255, 255, 255, 70);
        border-radius: 6px;
        padding: 5px 10px;
        font-size: 12px;
    }
    QPushButton:hover {
        background-color: rgba(20, 20, 20, 220);
        color: #ffffff;
        border-color: rgba(255, 255, 255, 180);
    }
    QPushButton:checked {
        background-color: rgba(74, 106, 138, 200);
        color: #ffffff;
        border-color: rgba(255, 255, 255, 180);
    }
    QPushButton:disabled {
        color: rgba(255, 255, 255, 90);
        border-color: rgba(255, 255, 255, 35);
    }
"""


class ExitFsOverlay(QWidget):
    """全画面時に右上へ薄く浮かぶ「CC」「戻す」ボタン（nico-player寄せ）。

    字幕バー本体は全画面で隠すため、字幕on/off（CC）だけは
    「戻す」と同じ右上半透明オーバーレイに並べて残す。
    mpvの上に子ウィジェットは重ねられないため独立ツールウィンドウ。
    """
    exit_requested = Signal()
    cc_toggled = Signal(bool)

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.cc_btn = QPushButton("CC")
        self.cc_btn.setStyleSheet(_FS_OVERLAY_BTN_QSS)
        self.cc_btn.setToolTip("字幕の表示 / 非表示")
        self.cc_btn.setCursor(Qt.PointingHandCursor)
        self.cc_btn.setCheckable(True)
        self.cc_btn.setChecked(True)
        self.cc_btn.toggled.connect(self.cc_toggled.emit)
        lay.addWidget(self.cc_btn)
        btn = QPushButton("戻す")
        btn.setStyleSheet(_FS_OVERLAY_BTN_QSS)
        btn.setToolTip("全画面を抜ける（Esc / F / F11）")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self.exit_requested.emit)
        lay.addWidget(btn)
        self.adjustSize()


class _TextOverlay(QWidget):
    """クリック透過の半透明テキストオーバーレイ（タイトル／字幕用）。"""

    def __init__(self, font_size=13, bold=False, wrap=False):
        self._wrap = wrap
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowTransparentForInput
                         | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.label = QLabel("")
        self.label.setTextFormat(Qt.PlainText)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(wrap)
        weight = "bold" if bold else "normal"
        self.label.setStyleSheet(
            "QLabel { background-color: rgba(0, 0, 0, 160);"
            " color: #ffffff; border-radius: 6px;"
            f" padding: 5px 10px; font-size: {font_size}px;"
            f" font-weight: {weight}; }}")
        lay.addWidget(self.label)
        self._text = ""

    def set_text(self, text, max_width=0):
        text = str(text or "").strip()
        if self._wrap and max_width > 0:
            # 字幕は省略せず折り返す（幅だけ上限に合わせる）
            self.label.setFixedWidth(max_width)
        elif max_width > 0:
            fm = QFontMetrics(self.label.font())
            text = fm.elidedText(text, Qt.ElideRight,
                                 max(40, max_width - 20))
        if text != self._text:
            self._text = text
            self.label.setText(text)
            self.adjustSize()
        return bool(text)


# Qtキー → yt_core.playback_key_action 用のキー名
_PLAYBACK_KEY_NAMES = {
    Qt.Key_Left: "left",
    Qt.Key_Right: "right",
    Qt.Key_Up: "up",
    Qt.Key_Down: "down",
    Qt.Key_F: "f",
    Qt.Key_F11: "f11",
    Qt.Key_Space: "space",
    Qt.Key_Escape: "escape",
}


def _focus_kind(widget):
    """フォーカス中ウィジェットの種別（nico-playerの判定を移植）。

    文字入力欄・コンボ・スピンボックスは文字入力として扱い、
    スペースやFを奪わない。スライダー・一覧は矢印キーを自分で使う。
    コンボの編集用入力欄など内部の子ウィジェットも親をたどって拾う。
    """
    if widget is None or not isinstance(widget, QWidget):
        return None
    if isinstance(widget, QComboBox):
        return "combo"
    if isinstance(widget, QAbstractSpinBox):
        return "spin"
    if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
        return "text"
    if isinstance(widget, QAbstractSlider):
        return "slider"
    if isinstance(widget, QAbstractItemView):
        return "list"
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QComboBox):
            return "combo"
        if isinstance(parent, QAbstractSpinBox):
            return "spin"
        if isinstance(parent, (QTextEdit, QPlainTextEdit)):
            return "text"
        parent = parent.parentWidget()
    return None


def _icon_button(tooltip, width, icon_size=20):
    """操作バーのアイコンボタン（ツールチップ＋指カーソル、nico式）。"""
    btn = QPushButton()
    btn.setToolTip(tooltip)
    btn.setFixedWidth(width)
    btn.setFixedHeight(28)
    btn.setIconSize(QSize(icon_size, icon_size))
    btn.setCursor(Qt.PointingHandCursor)
    return btn


# サムネイル表示サイズ（nico-playerと同じ112x63。右パネル400px幅で
# 文字側に約260px残り、行の高さも膨らみすぎない）
THUMB_W, THUMB_H = 112, 63
THUMBNAIL_DIR = os.path.join(DATA_DIR, "thumbnails")


def _placeholder_thumb_icon():
    """読み込み前・失敗時のプレースホルダ（nico-playerの灰色🎞相当）。"""
    pix = QPixmap(THUMB_W, THUMB_H)
    pix.fill(QColor("#444444"))
    painter = QPainter(pix)
    painter.setPen(QColor("#999999"))
    painter.drawText(pix.rect(), Qt.AlignCenter, "▶")
    painter.end()
    return QIcon(pix)


class ThumbnailLoader(QObject):
    """動画リストのサムネイルを非同期で読み込む。

    メモリキャッシュ（URL→QIcon、上限400）＋ディスクキャッシュ
    （data/thumbnails、上限は yt_core.prune_thumbnail_cache）。
    取得はスレッドプール4並行で、結果はシグナルでメインスレッドへ。
    失敗時は予備URL（hqdefault）を1回だけ試し、それでもだめなら
    プレースホルダのままにする。UIは止めない。
    """
    _ready = Signal(str, bytes)

    def __init__(self, cache_dir=THUMBNAIL_DIR):
        super().__init__()
        self._cache_dir = cache_dir
        self._icons = OrderedDict()      # url -> QIcon
        self._inflight = {}              # url -> [QListWidgetItem]
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._placeholder = None
        self._writes_since_prune = 0
        self._ready.connect(self._on_ready)

    def placeholder(self):
        if self._placeholder is None:
            self._placeholder = _placeholder_thumb_icon()
        return self._placeholder

    def queue(self, item, entry):
        """item にサムネイルを付ける（無ければプレースホルダのまま）。"""
        url = yt_core.thumbnail_url(entry)
        if not url:
            return
        icon = self._icons.get(url)
        if icon is not None:
            self._icons.move_to_end(url)
            item.setIcon(icon)
            return
        waiting = self._inflight.get(url)
        if waiting is not None:
            waiting.append(item)
            return
        self._inflight[url] = [item]
        fallback = yt_core.thumbnail_fallback_url(entry)
        self._pool.submit(self._fetch, url, fallback)

    def _fetch(self, url, fallback):
        data = self._read_disk(url)
        if data is None:
            data = self._download(url)
            if data is None and fallback and fallback != url:
                data = self._read_disk(fallback) or self._download(fallback)
            if data is not None:
                self._write_disk(url, data)
        self._ready.emit(url, data or b"")

    def _read_disk(self, url):
        name = yt_core.thumbnail_cache_filename(url)
        if not name:
            return None
        try:
            with open(os.path.join(self._cache_dir, name), "rb") as f:
                return f.read()
        except OSError:
            return None

    def _write_disk(self, url, data):
        name = yt_core.thumbnail_cache_filename(url)
        if not name:
            return
        try:
            os.makedirs(self._cache_dir, exist_ok=True)
            tmp = os.path.join(self._cache_dir, name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(self._cache_dir, name))
        except OSError:
            return
        self._writes_since_prune += 1
        if self._writes_since_prune >= 50:
            self._writes_since_prune = 0
            yt_core.prune_thumbnail_cache(self._cache_dir)

    @staticmethod
    def _download(url):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status != 200:
                    return None
                data = resp.read(512 * 1024)
            return data or None
        except Exception:  # noqa: BLE001 - 失敗はプレースホルダでよい
            return None

    def _on_ready(self, url, data):
        items = self._inflight.pop(url, [])
        if not data:
            return
        pix = QPixmap()
        if not pix.loadFromData(data):
            return
        scaled = pix.scaled(THUMB_W, THUMB_H,
                             Qt.KeepAspectRatioByExpanding,
                             Qt.SmoothTransformation)
        # 中央を切り取って112x63ちょうどにする（Shorts縦長も同じ枠）
        x = max(0, (scaled.width() - THUMB_W) // 2)
        y = max(0, (scaled.height() - THUMB_H) // 2)
        icon = QIcon(scaled.copy(x, y, THUMB_W, THUMB_H))
        self._icons[url] = icon
        while len(self._icons) > 400:
            self._icons.popitem(last=False)
        for item in items:
            try:
                item.setIcon(icon)
            except RuntimeError:
                pass  # リスト再描画で消えたitem


EMOJI_DIR = os.path.join(DATA_DIR, "emoji")


class EmojiLoader(QObject):
    """チャット絵文字・ステッカー画像を非同期で読み込む。

    メモリキャッシュ（URL→QPixmap、上限300）＋ディスクキャッシュ
    （data/emoji、サムネイルと同じ整理）。取得失敗したURLは failed に
    覚えて、表示側がショートカット表記へ落とす。UIは止めない。
    """
    _ready = Signal(str, bytes)
    changed = Signal(str)

    def __init__(self, cache_dir=EMOJI_DIR):
        super().__init__()
        self._cache_dir = cache_dir
        self._pixmaps = OrderedDict()   # url -> QPixmap
        self._inflight = set()
        self.failed = set()
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._writes_since_prune = 0
        self._ready.connect(self._on_ready)

    def pixmap(self, url):
        """読み込み済みならQPixmap、無ければ取得を始めてNone。"""
        pix = self._pixmaps.get(url)
        if pix is not None:
            self._pixmaps.move_to_end(url)
            return pix
        if url not in self.failed and url not in self._inflight:
            self._inflight.add(url)
            self._pool.submit(self._fetch, url)
        return None

    def _fetch(self, url):
        data = self._read_disk(url)
        if data is None:
            data = ThumbnailLoader._download(url)
            if data is not None:
                self._write_disk(url, data)
        self._ready.emit(url, data or b"")

    def _read_disk(self, url):
        name = yt_core.thumbnail_cache_filename(url)
        if not name:
            return None
        try:
            with open(os.path.join(self._cache_dir, name), "rb") as f:
                return f.read()
        except OSError:
            return None

    def _write_disk(self, url, data):
        name = yt_core.thumbnail_cache_filename(url)
        if not name:
            return
        try:
            os.makedirs(self._cache_dir, exist_ok=True)
            tmp = os.path.join(self._cache_dir, name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(self._cache_dir, name))
        except OSError:
            return
        self._writes_since_prune += 1
        if self._writes_since_prune >= 50:
            self._writes_since_prune = 0
            yt_core.prune_thumbnail_cache(self._cache_dir)

    def _on_ready(self, url, data):
        self._inflight.discard(url)
        pix = QPixmap()
        if data and pix.loadFromData(data):
            self._pixmaps[url] = pix
            while len(self._pixmaps) > 300:
                self._pixmaps.popitem(last=False)
        else:
            self.failed.add(url)
        self.changed.emit(url)


class _ChatDocument(QTextDocument):
    """絵文字画像をEmojiLoaderのキャッシュから供給する文書。

    未取得の間は透明のプレースホルダ（18x18の枠はHTML側で固定
    されているので行の高さは変わらない）。取得が終わると
    EmojiLoader.changed で再描画される。
    """
    _placeholder = None

    def __init__(self, loader):
        super().__init__()
        self._loader = loader

    def loadResource(self, type_, name):  # noqa: N802 - Qtの命名
        url = name.toString()
        pix = self._loader.pixmap(url)
        if pix is not None:
            return pix
        if _ChatDocument._placeholder is None:
            placeholder = QPixmap(18, 18)
            placeholder.fill(Qt.transparent)
            _ChatDocument._placeholder = placeholder
        return _ChatDocument._placeholder


class ChatItemDelegate(QStyledItemDelegate):
    """ライブチャット1件をリッチテキストで描く。

    QListWidgetItemの素のテキストでは名前と本文と絵文字の区別が
    付かないため、yt_core.chat_message_style のHTMLを
    QTextDocumentで描く。描画は表示中の行だけ、高さは
    （メッセージ, 幅, テーマ, 失敗絵文字）でキャッシュするので
    500件保持でも重くならない。
    """
    _PAD_X = 6
    _PAD_Y = 3

    def __init__(self, loader, dark_fn, parent=None):
        super().__init__(parent)
        self._loader = loader
        self._dark_fn = dark_fn
        self._height_cache = {}

    def _message(self, index):
        return index.data(Qt.UserRole + 2) or {}

    def _style(self, message):
        return yt_core.chat_message_style(
            message, dark=self._dark_fn(),
            failed_emoji_urls=self._loader.failed)

    def _document(self, message, width, font):
        page, _background = self._style(message)
        doc = _ChatDocument(self._loader)
        doc.setDefaultFont(font)
        doc.setDocumentMargin(0)
        doc.setHtml(page)
        doc.setTextWidth(max(40, width - self._PAD_X * 2))
        return doc

    def sizeHint(self, option, index):  # noqa: N802 - Qtの命名
        message = self._message(index)
        width = option.rect.width() or 360
        failed = tuple(sorted(
            segment["url"] for segment in message.get("segments") or []
            if segment.get("url") in self._loader.failed))
        key = (message.get("id") or "", message.get("author") or "",
               message.get("text") or "", width, self._dark_fn(), failed)
        height = self._height_cache.get(key)
        if height is None:
            doc = self._document(message, width, option.font)
            height = int(doc.size().height()) + self._PAD_Y * 2
            if len(self._height_cache) > 2000:
                self._height_cache.clear()
            self._height_cache[key] = height
        return QSize(width, height)

    def paint(self, painter, option, index):
        message = self._message(index)
        _page, background = self._style(message)
        painter.save()
        if background:
            painter.fillRect(option.rect, QColor(background))
        elif option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
        doc = self._document(message, option.rect.width(), option.font)
        painter.translate(option.rect.topLeft())
        painter.translate(self._PAD_X, self._PAD_Y)
        painter.setClipRect(0, 0, option.rect.width() - self._PAD_X * 2,
                            option.rect.height() - self._PAD_Y * 2)
        doc.drawContents(painter)
        painter.restore()


class CommentItemDelegate(QStyledItemDelegate):
    """通常コメント1件をリッチテキストで描く。

    ライブチャット（ChatItemDelegate）と同じ作法で、表示中の行
    だけを QTextDocument で描き、高さは（内容, 幅, テーマ,
    展開状態）でキャッシュするので、続き読み込みで件数が増えても
    重くならない。本文中のURL・タイムスタンプ（seek:秒）と
    長文の「もっと読む／閉じる」はクリックで効く。
    コメント辞書は Qt.UserRole + 2 に入れる（チャットとは別リスト）。
    """
    _PAD_X = 8
    _PAD_Y = 7

    def __init__(self, dark_fn, anchor_fn, parent=None):
        super().__init__(parent)
        self._dark_fn = dark_fn
        self._anchor_fn = anchor_fn
        self._height_cache = {}

    @staticmethod
    def _comment(index):
        return index.data(Qt.UserRole + 2) or {}

    def _document(self, comment, width, font):
        page, _truncated = yt_core.comment_html(
            comment, dark=self._dark_fn(),
            expanded=bool(comment.get("_expanded")))
        doc = QTextDocument()
        doc.setDefaultFont(font)
        doc.setDocumentMargin(0)
        doc.setHtml(page)
        doc.setTextWidth(max(40, width - self._PAD_X * 2))
        return doc

    def sizeHint(self, option, index):  # noqa: N802 - Qtの命名
        comment = self._comment(index)
        width = option.rect.width() or 360
        key = (comment.get("author") or "", comment.get("text") or "",
               comment.get("published") or "", comment.get("likes") or "",
               comment.get("replies") or "", bool(comment.get("pinned")),
               bool(comment.get("is_creator")),
               bool(comment.get("_expanded")), width, self._dark_fn())
        height = self._height_cache.get(key)
        if height is None:
            doc = self._document(comment, width, option.font)
            height = int(doc.size().height()) + self._PAD_Y * 2
            if len(self._height_cache) > 2000:
                self._height_cache.clear()
            self._height_cache[key] = height
        return QSize(width, height)

    def paint(self, painter, option, index):
        comment = self._comment(index)
        painter.save()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
        elif comment.get("pinned"):
            # 固定コメントは薄い黄の地で区別する（見出しと二重の目印）
            painter.fillRect(
                option.rect,
                QColor(255, 214, 0, 22 if self._dark_fn() else 36))
        doc = self._document(comment, option.rect.width(), option.font)
        painter.translate(option.rect.topLeft())
        painter.translate(self._PAD_X, self._PAD_Y)
        painter.setClipRect(0, 0, option.rect.width() - self._PAD_X * 2,
                            option.rect.height() - self._PAD_Y * 2)
        doc.drawContents(painter)
        painter.restore()
        # コメント同士の区切り線（余白と合わせて境界を見やすく）
        painter.save()
        painter.setPen(QColor("#3d3d3d" if self._dark_fn() else "#e2e2e2"))
        bottom = option.rect.bottom()
        painter.drawLine(option.rect.left() + self._PAD_X, bottom,
                         option.rect.right() - self._PAD_X, bottom)
        painter.restore()

    def _anchor_at(self, option, index, pos):
        doc = self._document(self._comment(index), option.rect.width(),
                             option.font)
        point = pos - option.rect.topLeft()
        point.setX(point.x() - self._PAD_X)
        point.setY(point.y() - self._PAD_Y)
        return doc.documentLayout().anchorAt(point)

    def editorEvent(self, event, model, option, index):  # noqa: N802
        if event.type() == QEvent.MouseMove:
            view = self.parent()
            if view is not None and hasattr(view, "viewport"):
                anchor = self._anchor_at(option, index, event.pos())
                view.viewport().setCursor(
                    Qt.PointingHandCursor if anchor else Qt.ArrowCursor)
            return False
        if event.type() != QEvent.MouseButtonRelease \
                or event.button() != Qt.LeftButton:
            return False
        anchor = self._anchor_at(option, index, event.pos())
        if not anchor:
            return False
        if anchor == "comment-toggle":
            comment = self._comment(index)
            comment["_expanded"] = not comment.get("_expanded")
            view = self.parent()
            if view is not None and hasattr(view, "doItemsLayout"):
                view.doItemsLayout()
                view.viewport().update()
            return True
        self._anchor_fn(anchor)
        return True


# リスト行のitemデータ役割。UserRole=エントリ、+1=キュー内位置（既存）、
# +2=チャット用（別リスト）なので、行部品と再生中フラグは+3/+4を使う。
ROW_PARTS_ROLE = Qt.UserRole + 3
ROW_NOW_PLAYING_ROLE = Qt.UserRole + 4


class VideoRowDelegate(QStyledItemDelegate):
    """動画／Musicリストの1行を描くデリゲート。

    行ウィジェット（setItemWidget）は大量行で重くなるため使わず、
    表示中の行だけを描く。構成は nico-player の行（82px）に寄せつつ
    少し詰めた形:
      [サムネイル112x63] タイトル（最大2行、超過は…）
                         チャンネル名／アーティスト（1行、超過は…）
                         投稿日・アルバム等メタ（1行、超過は…）
    再生時間はサムネイル右下、Shorts／ライブ／Music種別は左上の
    バッジ、現在再生中は左端のアクセント帯＋▶＋薄い背景で示す。
    エントリを持たない行（棚見出し・取得中メッセージ）は素の
    テキスト行として描く。クリック・右クリックは QListWidget 側の
    既存処理（itemClicked／customContextMenuRequested）がそのまま効く。
    """
    _PAD_X = 6
    _PAD_Y = 6
    _GAP = 8

    def __init__(self, dark_fn, current_id_fn, parent=None):
        super().__init__(parent)
        self._dark_fn = dark_fn
        self._current_id_fn = current_id_fn
        self._height_cache = {}
        self._title_lines_cache = {}

    # ---- フォント（nicoの12/11/10pxに合わせ、タイトルだけ少し大きく）
    @staticmethod
    def _fonts(base):
        title = QFont(base)
        title.setPixelSize(13)
        title.setWeight(QFont.DemiBold)
        channel = QFont(base)
        channel.setPixelSize(11)
        meta = QFont(base)
        meta.setPixelSize(10)
        badge = QFont(base)
        badge.setPixelSize(10)
        badge.setWeight(QFont.DemiBold)
        return title, channel, meta, badge

    def _row_height(self, base_font):
        key = (base_font.family(), base_font.pixelSize(),
               base_font.pointSize())
        height = self._height_cache.get(key)
        if height is None:
            title, channel, meta, _badge = self._fonts(base_font)
            height = yt_core.video_row_height(
                QFontMetrics(title).lineSpacing(),
                QFontMetrics(channel).lineSpacing(),
                QFontMetrics(meta).lineSpacing(),
                thumb_h=THUMB_H)
            self._height_cache[key] = height
        return height

    def _parts(self, index):
        parts = index.data(ROW_PARTS_ROLE)
        if isinstance(parts, dict):
            return parts
        entry = index.data(Qt.UserRole)
        if isinstance(entry, dict):
            return yt_core.video_row_parts(entry)
        return None

    def _is_now_playing(self, index):
        flag = index.data(ROW_NOW_PLAYING_ROLE)
        if flag is not None:
            # キューは同じ動画が複数あっても現在位置だけ光らせる
            return bool(flag)
        return yt_core.is_now_playing_entry(
            index.data(Qt.UserRole), self._current_id_fn())

    def sizeHint(self, option, index):  # noqa: N802 - Qtの命名
        if self._parts(index) is None:
            hint = index.data(Qt.SizeHintRole)
            height = hint.height() if hint is not None else 24
            return QSize(option.rect.width() or 360, height)
        return QSize(option.rect.width() or 360,
                     self._row_height(option.font))

    def _title_lines(self, title, font, width):
        """タイトルを最大2行に折り、3行目以降は2行目末尾を…にする。"""
        key = (title, width, font.family(), font.pixelSize())
        lines = self._title_lines_cache.get(key)
        if lines is not None:
            return lines
        layout = QTextLayout(title, font)
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(text_option)
        layout.beginLayout()
        first = layout.createLine()
        if not first.isValid():
            lines = [title]
        else:
            first.setLineWidth(width)
            first_text = title[first.textStart():
                               first.textStart() + first.textLength()]
            second = layout.createLine()
            if not second.isValid():
                lines = [first_text]
            else:
                second.setLineWidth(width)
                rest_start = second.textStart()
                third = layout.createLine()
                if third.isValid():
                    second_text = QFontMetrics(font).elidedText(
                        title[rest_start:], Qt.ElideRight, width)
                else:
                    second_text = title[
                        rest_start:rest_start + second.textLength()]
                lines = [first_text, second_text]
        layout.endLayout()
        if len(self._title_lines_cache) > 500:
            self._title_lines_cache.clear()
        self._title_lines_cache[key] = lines
        return lines

    @staticmethod
    def _draw_badge(painter, font, text, x, y, bg, fg="#ffffff",
                    align_right=False):
        fm = QFontMetrics(font)
        w = fm.horizontalAdvance(text) + 8
        h = fm.lineSpacing() + 2
        if align_right:
            x -= w
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(QRect(x, y, w, h), 3, 3)
        painter.setFont(font)
        painter.setPen(QColor(fg))
        painter.drawText(QRect(x, y, w, h), Qt.AlignCenter, text)
        painter.restore()
        return w, h

    def paint(self, painter, option, index):
        dark = self._dark_fn()
        rect = option.rect
        parts = self._parts(index)
        selected = bool(option.state & QStyle.State_Selected)
        painter.save()
        painter.setClipRect(rect)
        if parts is None:
            self._paint_plain(painter, option, index, dark, selected)
            painter.restore()
            return
        now_playing = self._is_now_playing(index)
        # 背景: 選択＞再生中＞ホバー
        if selected:
            painter.fillRect(rect, QColor("#33475c" if dark else "#cfe0f2"))
        elif now_playing:
            painter.fillRect(rect, QColor("#263645" if dark else "#e3edf7"))
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(rect, QColor("#333333" if dark else "#ececec"))
        if now_playing:
            painter.fillRect(QRect(rect.left(), rect.top(), 3,
                                   rect.height()),
                             QColor("#4ea1ff" if dark else "#0066cc"))
        title_font, channel_font, meta_font, badge_font = \
            self._fonts(option.font)
        # サムネイル（112x63固定、角丸）
        thumb = QRect(rect.left() + self._PAD_X,
                      rect.top() + (rect.height() - THUMB_H) // 2,
                      THUMB_W, THUMB_H)
        icon = index.data(Qt.DecorationRole)
        if icon is not None:
            path = QPainterPath()
            path.addRoundedRect(thumb, 4, 4)
            painter.save()
            painter.setClipPath(path)
            painter.drawPixmap(thumb, icon.pixmap(THUMB_W, THUMB_H))
            painter.restore()
        else:
            painter.fillRect(thumb, QColor("#444444"))
        if parts["badge"]:
            badge_bg = "#cc0000" if parts["badge"] in ("Shorts", "ライブ") \
                else "#b3000000"
            self._draw_badge(painter, badge_font, parts["badge"],
                             thumb.left() + 3, thumb.top() + 3, badge_bg)
        if now_playing:
            badge_h = QFontMetrics(badge_font).lineSpacing() + 2
            self._draw_badge(painter, badge_font, "▶",
                             thumb.left() + 3,
                             thumb.bottom() - badge_h - 2, "#0066cc")
        if parts["duration_text"]:
            fm = QFontMetrics(badge_font)
            badge_h = fm.lineSpacing() + 2
            self._draw_badge(painter, badge_font, parts["duration_text"],
                             thumb.right() - 2,
                             thumb.bottom() - badge_h - 2,
                             "#b3000000", align_right=True)
        # 文字側
        text_x = thumb.right() + 1 + self._GAP
        text_w = max(40, rect.right() - self._PAD_X - text_x + 1)
        title_color = "#e8e8e8" if dark else "#1a1a1a"
        if now_playing:
            title_color = "#7db8ff" if dark else "#0055aa"
        y = rect.top() + self._PAD_Y
        title_lh = QFontMetrics(title_font).lineSpacing()
        painter.setFont(title_font)
        painter.setPen(QColor(title_color))
        for line in self._title_lines(parts["title"], title_font, text_w):
            painter.drawText(QRect(text_x, y, text_w, title_lh),
                             Qt.AlignLeft | Qt.AlignVCenter, line)
            y += title_lh
        # タイトルが1行でもチャンネル・メタの位置は揃える
        y = rect.top() + self._PAD_Y + title_lh * 2 + 2
        channel_lh = QFontMetrics(channel_font).lineSpacing()
        if parts["channel"]:
            painter.setFont(channel_font)
            painter.setPen(QColor("#b8b8b8" if dark else "#555555"))
            painter.drawText(
                QRect(text_x, y, text_w, channel_lh),
                Qt.AlignLeft | Qt.AlignVCenter,
                QFontMetrics(channel_font).elidedText(
                    parts["channel"], Qt.ElideRight, text_w))
        y += channel_lh + 1
        meta_lh = QFontMetrics(meta_font).lineSpacing()
        if parts["meta"]:
            painter.setFont(meta_font)
            painter.setPen(QColor("#9aa0a6" if dark else "#777777"))
            painter.drawText(
                QRect(text_x, y, text_w, meta_lh),
                Qt.AlignLeft | Qt.AlignVCenter,
                QFontMetrics(meta_font).elidedText(
                    parts["meta"], Qt.ElideRight, text_w))
        # 区切り線
        painter.setPen(QColor("#3a3a3a" if dark else "#dddddd"))
        painter.drawLine(rect.left() + self._PAD_X, rect.bottom(),
                         rect.right() - self._PAD_X, rect.bottom())
        painter.restore()

    def _paint_plain(self, painter, option, index, dark, selected):
        """棚見出し・取得中メッセージ等の素のテキスト行。"""
        rect = option.rect
        if selected:
            painter.fillRect(rect, QColor("#33475c" if dark else "#cfe0f2"))
        text = index.data(Qt.DisplayRole) or ""
        font = QFont(option.font)
        item_font = index.data(Qt.FontRole)
        if item_font is not None:
            font = QFont(item_font)
        painter.setFont(font)
        painter.setPen(QColor("#e8e8e8" if dark else "#222222"))
        text_w = max(40, rect.width() - self._PAD_X * 2)
        painter.drawText(
            QRect(rect.left() + self._PAD_X, rect.top(), text_w,
                  rect.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(font).elidedText(text, Qt.ElideRight, text_w))


class YtdlTimingLogger:
    """yt-dlpの各メッセージを、extract開始からの経過秒つきで1行ずつ出す。

    選別と機密のマスクは yt_core.should_log_ytdl_line /
    yt_core.format_ytdl_log_line に任せる。ここで起きた例外は握りつぶし、
    yt-dlp の取得を絶対に落とさない。
    """

    def __init__(self, t0, verbose=False):
        self._t0 = t0
        self._last = t0
        self._verbose = verbose

    def _emit(self, level, message):
        if level in ("debug", "info") and not self._verbose:
            return
        try:
            now = time.perf_counter()
            elapsed = now - self._t0
            delta = now - self._last
            self._last = now
            for line in str(message).splitlines():
                if not yt_core.should_log_ytdl_line(level, line):
                    continue
                text = yt_core.format_ytdl_log_line(
                    elapsed, delta, level, line)
                if text:
                    print(text, flush=True)
        except Exception:  # noqa: BLE001
            pass

    def debug(self, message):
        self._emit("debug", message)

    def info(self, message):
        self._emit("info", message)

    def warning(self, message):
        self._emit("warning", message)

    def error(self, message):
        self._emit("error", message)


def ydl_extract(url, flat=False, playlistend=None, cookiefile=None,
                use_ad_context=False, player_clients=None,
                pot_enabled=None, quality_cap=1080):
    import yt_dlp
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist" if flat else False,
        "socket_timeout": 30,
    }
    if playlistend:
        opts["playlistend"] = playlistend
        opts["lazy_playlist"] = True
    if cookiefile and os.path.exists(cookiefile):
        opts["cookiefile"] = cookiefile
    # PO Token provider（bgutil script）。設定ONかつ生成スクリプトが
    # 取得済みのときだけ有効。tv_downgraded ではトークンが要求されない
    # ため、既定クライアントのときは mweb へ切り替える（yt_core参照）。
    # 失敗・再生可能形式なしのときは下で従来経路へフォールバックする。
    pot_home = None
    if not flat and yt_core.pot_enabled_pref(
            True if pot_enabled is None else pot_enabled):
        pot_home = yt_core.pot_server_home(BASE_DIR)
    if not flat:
        # 通常再生は youtube:player_client を既定で tv_downgraded に絞る
        # （use_ad_playback_context とは同居させる）。
        # 環境変数 YT_PLAYER_CLIENT=default/auto/空文字で yt-dlp 既定に戻せる。
        # 引数 player_clients が None なら環境変数／既定値に従う。
        # [] を渡すと player_client を付けず yt-dlp 既定で取得する
        # （スロットリング時の再取得フォールバック用）。
        if player_clients is None:
            player_clients = yt_core.player_clients_pref()
        if pot_home:
            player_clients = yt_core.pot_player_clients(player_clients)
        if player_clients:
            _log("[yt-player] player_client:",
                  ",".join(player_clients), flush=True)
    else:
        player_clients = []
    extractor_args = yt_core.build_extractor_args(
        use_ad_context=use_ad_context,
        player_clients=player_clients, pot_home=pot_home)
    if extractor_args:
        opts["extractor_args"] = extractor_args
    if pot_home:
        _log("[yt-player] po token: bgutil script (server_home set)",
              flush=True)

    def _attach_timing(obj, elapsed, retried, retry_elapsed, retry_failed):
        """計測用の所要秒数を返す辞書へ添える（型は辞書のまま）。

        キーは診断用で、on_resolved が読んだら pop する。
        値に URL・Cookie・署名などは入れない。
        """
        try:
            if isinstance(obj, dict):
                obj["_yt_player_extract_timing"] = {
                    "elapsed": elapsed,
                    "retried": retried,
                    "retry_elapsed": retry_elapsed,
                    "retry_failed": retry_failed,
                }
        except Exception:  # noqa: BLE001
            pass
        return obj

    t0 = time.perf_counter()
    if not flat:
        # warning / error は常時、工程別の debug は詳細ログ有効時のみ。
        # verbose が無いと yt-dlp の debug 行が logger に届かないため、
        # 詳細ログ有効時だけ付ける。機密は logger 側で伏せる。
        timing = yt_core.ytdl_timing_enabled(verbose=_VERBOSE_LOG)
        opts["logger"] = YtdlTimingLogger(t0, verbose=timing)
        if timing:
            opts["verbose"] = True
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:
        if not ((cookiefile or pot_home) and not flat):
            raise
        info = None
    first_elapsed = time.perf_counter() - t0
    if cookiefile and not flat and yt_core.needs_cookieless_retry(info):
        # Cookie付きの取得で再生できる形式が1つも無いとき
        # （取得失敗で info が None、または SABR-only 実験等で
        # ストーリーボードだけになったとき）は Cookie なしで取り直し、
        # 再生できる形式が取れたらそちらを使う。
        # HLS（m3u8）映像が無いだけでは取り直さない。以前は m3u8 が無いと
        # mpv で 403 になると観察していたが、403 の原因は広告待ちの
        # available_at で、待機処理と「音声に合わせて映像のプロトコルを
        # 自動で揃える」処理が入って以来 https のみでも再生できる。
        # 再取得は再生可能な形式が1つも無いときの保険に留める。
        # 年齢制限・メンバー限定等で Cookie なしが失敗したら元の結果を優先する。
        retry_opts = dict(opts)
        retry_opts.pop("cookiefile", None)
        if pot_home:
            # Cookieなしでも mweb + POT のまま取り直す
            # （広告待ち回避の引数だけ落とす）。
            retry_opts["extractor_args"] = yt_core.build_extractor_args(
                player_clients=player_clients, pot_home=pot_home)
        else:
            retry_opts.pop("extractor_args", None)
        t1 = time.perf_counter()
        try:
            with yt_dlp.YoutubeDL(retry_opts) as ydl:
                retry_info = ydl.extract_info(url, download=False)
        except Exception:
            retry_elapsed = time.perf_counter() - t1
            total = first_elapsed + retry_elapsed
            if info is None and not pot_home:
                raise
            if not pot_home:
                return _attach_timing(
                    info, total, True, retry_elapsed, True)
            first_elapsed = total
        else:
            retry_elapsed = time.perf_counter() - t1
            total = first_elapsed + retry_elapsed
            if yt_core.has_playable_formats(retry_info) and not (
                    pot_home and yt_core.pot_result_insufficient(
                        retry_info, quality_cap)):
                return _attach_timing(
                    retry_info, total, True, retry_elapsed, False)
            if not pot_home:
                if info is None:
                    return _attach_timing(
                        retry_info, total, True, retry_elapsed, False)
                return _attach_timing(
                    info, total, True, retry_elapsed, False)
            # POT経路でも再生可能形式が無い／不十分。従来経路へ落とす（下）。
            # 取り直し側に再生可能形式があれば、そちらを保険として保持する。
            if info is None or yt_core.has_playable_formats(retry_info):
                info = retry_info
            first_elapsed = total
    pot_reason = (yt_core.pot_fallback_reason(info, quality_cap)
                  if pot_home else None)
    if pot_home and pot_reason:
        # mweb + POT で失敗／形式なし／SABR-only で低画質のみ等。
        # 従来の tv_downgraded 経路で取り直す。取り直しも失敗したら、
        # POT側に再生可能形式があればそちらで再生し、無ければ例外を
        # そのまま上げて呼び出し側で取得失敗として表示する。
        _warn_log("[yt-player] po token path insufficient "
              f"({pot_reason}); falling back to tv_downgraded",
              flush=True)
        fallback_opts = dict(opts)
        fallback_args = yt_core.build_extractor_args(
            use_ad_context=use_ad_context,
            player_clients=list(yt_core.DEFAULT_PLAYER_CLIENTS))
        if fallback_args:
            fallback_opts["extractor_args"] = fallback_args
        else:
            fallback_opts.pop("extractor_args", None)
        t1 = time.perf_counter()
        try:
            with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                fallback_info = ydl.extract_info(url, download=False)
        except Exception:
            retry_elapsed = time.perf_counter() - t1
            if yt_core.has_playable_formats(info):
                _warn_log("[yt-player] tv_downgraded fallback failed; "
                      "using po token path result", flush=True)
                return _attach_timing(
                    info, first_elapsed + retry_elapsed,
                    True, retry_elapsed, True)
            raise
        retry_elapsed = time.perf_counter() - t1
        return _attach_timing(
            fallback_info, first_elapsed + retry_elapsed,
            True, retry_elapsed, False)
    return _attach_timing(info, first_elapsed, False, None, False)


def _preload_yt_dlp():
    """初回クリック時のモジュール読み込み待ちを減らすため、裏で import だけ済ませる。

    daemon スレッドで動かし、失敗しても黙って続行する。
    """
    try:
        import yt_dlp  # noqa: F401
    except Exception:  # noqa: BLE001
        pass


def _has_playable_formats(info):
    if not info:
        return False
    entries = info.get("entries") or [info]
    for entry in entries:
        if not entry:
            continue
        for fmt in entry.get("formats") or []:
            if fmt.get("url") and fmt.get("vcodec") not in (None, "none"):
                return True
    return False


def _has_m3u8_video(info):
    if not info:
        return False
    entries = info.get("entries") or [info]
    for entry in entries:
        if not entry:
            continue
        for fmt in entry.get("formats") or []:
            if (fmt.get("url")
                    and fmt.get("vcodec") not in (None, "none")
                    and "m3u8" in (fmt.get("protocol") or "")):
                return True
    return False


def search_videos(query, include_shorts, cookies=None,
                  brand_account_id=None):
    """キーワード検索。InnerTubeを直接叩いて先頭ページ分だけ取る。

    yt-dlpに検索結果URLを渡すと、件数上限を付けても続きを
    延々と読みに行って数百件取得してしまう（実機で540件）。
    Shortsを含めない場合は公式タイプ絞り込み（動画のみ）の
    paramsを付ける。失敗したらytsearch30へ落とす。
    """
    body = {
        "context": yt_core.innertube_context(brand_account_id),
        "query": query,
    }
    if not include_shorts:
        body["params"] = "EgIQAQ=="  # タイプ: 動画のみ
    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/search"
        "?key=AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8&prettyPrint=false",
        data=json.dumps(body).encode("utf-8"),
        headers=yt_core.innertube_headers(cookies),
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        entries = yt_core.parse_innertube_search(data, limit=30)
        if entries:
            if not include_shorts:
                entries = [e for e in entries if not e["is_shorts"]]
            return entries
    except Exception:
        pass
    # フォールバック: ytsearch30（こちらは件数が効く）
    info = ydl_extract(f"ytsearch30:{query}", flat=True,
                       cookiefile=COOKIES_PATH if cookies else None)
    entries = []
    for e in info.get("entries") or []:
        if not e or not e.get("id"):
            continue
        entry = {
            "id": e["id"],
            "title": e.get("title") or "",
            "channel": e.get("channel") or e.get("uploader") or "",
            "duration": e.get("duration"),
            "published": yt_core.published_from_info(e),
            "width": e.get("width"),
            "height": e.get("height"),
            "url": e.get("url") or e.get("webpage_url")
                   or f"https://www.youtube.com/watch?v={e['id']}",
            "is_live": bool(e.get("is_live")),
        }
        entry["is_shorts"] = yt_core.is_shorts_entry(entry) or \
            yt_core.is_shorts_url(entry["url"])
        if not include_shorts and entry["is_shorts"]:
            continue
        entries.append(entry)
    return entries

class InnerTubeError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def innertube_post(endpoint, body, cookies, timeout=20,
                   brand_account_id=None):
    """InnerTubeへPOSTする。失敗時はInnerTubeError（握りつぶさない）。

    ブランドアカウント選択の単一の注入点: brand_account_idが
    あればcontext.user.onBehalfOfUserへ入れる。ただし
    account/*（一覧取得そのもの）には付けない。一覧は
    Googleアカウント全体のチャンネルを取るためのもので、
    Premium判定もアカウント単位のため既定のまま取る。
    再生取得（yt-dlp/SABR）はこの経路を通らないので対象外。
    """
    if brand_account_id and not endpoint.startswith("account/"):
        body = yt_core.apply_on_behalf_of_user(body, brand_account_id)
    url = (f"https://www.youtube.com/youtubei/v1/{endpoint}"
           f"?key={yt_core.INNERTUBE_API_KEY}&prettyPrint=false")
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers=yt_core.innertube_headers(cookies))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
            detail = (payload.get("error") or {}).get("message") or ""
        except Exception:  # noqa: BLE001
            pass
        raise InnerTubeError(
            e.code, f"InnerTube {endpoint} がHTTP {e.code}を返しました"
            + (f": {detail}" if detail else "")) from e
    except OSError as e:
        raise InnerTubeError(0, f"通信に失敗しました: {e}") from e


def innertube_browse(cookies, browse_id=None, params=None,
                     brand_account_id=None):
    body = {"context": yt_core.innertube_context()}
    if browse_id:
        body["browseId"] = browse_id
    if params:
        body["params"] = params
    return innertube_post("browse", body, cookies,
                          brand_account_id=brand_account_id)


def fetch_account(cookies, saved_brand_account_id=""):
    """アカウント名・Premium判定・チャンネル一覧。

    accounts_list → account_menu の順に試し、どちらも読めなければ
    「ログイン中」表示へフォールバックする（期限切れ判定は
    起動時checkと401/403で行う。ここで誤判定して再ログインを
    迫らないため）。

    ブランド選択: accounts_listが読めた場合だけ一覧を確定
    （accounts_known=True）とし、保存済みIDが一覧に無ければ
    既定へ戻した値を brand_account_id に入れる。名前・
    ハンドルは選択中チャンネルのもの。PremiumはGoogle
    アカウント単位のため、選択によらず同じ判定を使う。
    account_menuだけ読めた／どちらも読めない場合は一覧不明
    として保存済み選択を保持する（accounts_known=False）。
    一覧取得自体にはonBehalfOfUserを付けない。
    """
    saved = yt_core.normalize_brand_account_id(saved_brand_account_id)
    premium = None
    for endpoint in ("account/accounts_list", "account/account_menu"):
        try:
            data = innertube_post(
                endpoint, {"context": yt_core.innertube_context()},
                cookies)
        except InnerTubeError:
            continue
        account = yt_core.parse_account_info(data)
        if account:
            if account.get("premium") is None:
                account["premium"] = _premium_from_guide(cookies)
            if endpoint == "account/accounts_list":
                accounts = account.get("accounts") or []
                if accounts:
                    selected = yt_core.account_info_from_list(
                        accounts, saved,
                        premium=account.get("premium"),
                        accounts_known=True)
                    if selected:
                        return selected
                # 一覧項目が無い＝単一チャンネル。保存済み選択は
                # 無効なので既定へ戻す（UIも出ない）。
                account["accounts"] = []
                account["accounts_known"] = True
                account["brand_account_id"] = ""
                return account
            account["accounts"] = account.get("accounts") or []
            account["accounts_known"] = False
            account["brand_account_id"] = saved
            return account
        if premium is None:
            premium = yt_core.detect_premium(data)
    if premium is None:
        premium = _premium_from_guide(cookies)
    return {"name": "ログイン中", "handle": "", "premium": premium,
            "brand_account_id": saved, "accounts": [],
            "accounts_known": False}


def _premium_from_guide(cookies):
    # PremiumはGoogleアカウント単位のためブランドIDは付けない
    try:
        data = innertube_post(
            "guide", {"context": yt_core.innertube_context()}, cookies)
    except InnerTubeError:
        return None
    return yt_core.detect_premium_guide(data)


def fetch_home(cookies, shorts=False, brand_account_id=None):
    """ホームのおすすめ。通常とShortsは混ぜない。"""
    if shorts:
        # FEshortsはWEBクライアントではHTTP 400になる（2026-12-28実測）。
        # ホーム応答内のShorts棚から抜き出す。
        data = innertube_browse(cookies, "FEwhat_to_watch",
                                brand_account_id=brand_account_id)
        return [e for e in yt_core.parse_innertube_videos(data, limit=120)
                if e["is_shorts"]]
    data = innertube_browse(cookies, "FEwhat_to_watch",
                            brand_account_id=brand_account_id)
    return [e for e in yt_core.parse_innertube_videos(data)
            if not e["is_shorts"]]


def fetch_subscriptions_feed(cookies, brand_account_id=None):
    data = innertube_browse(cookies, "FEsubscriptions",
                            brand_account_id=brand_account_id)
    return yt_core.parse_innertube_videos(data)


def fetch_my_playlists(cookies, brand_account_id=None):
    data = innertube_browse(cookies, "FElibrary",
                            brand_account_id=brand_account_id)
    playlists = yt_core.parse_innertube_playlists(data)
    # あとで見る/高評価は常に先頭に置く
    head = [{"id": "WL", "title": "あとで見る", "count_text": ""},
            {"id": "LL", "title": "高評価した動画", "count_text": ""}]
    rest = [p for p in playlists if p["id"] not in ("WL", "LL")]
    return head + rest


def fetch_playlist_videos(cookies, playlist_id,
                          brand_account_id=None):
    data = innertube_browse(cookies, f"VL{playlist_id}",
                            brand_account_id=brand_account_id)
    return yt_core.parse_innertube_videos(data, limit=200)


def edit_watch_later(cookies, entry, remove,
                     brand_account_id=None):
    """あとで見るの追加／削除。

    削除時は、古い一覧に残ったsetVideoId（削除・再追加で
    無効化される）を使わないよう、WLを取り直して現在の
    setVideoIdで送る。失敗したら再取得して1回だけ再試行し、
    その時点でWLに無ければ削除済みとして成功扱いにする
    （Precondition check failed の主因はこのずれ）。
    ブランド選択（onBehalfOfUser）は取得・編集とも同じ値を
    使い、再試行でも外さない（別チャンネルを編集しない）。
    """
    video_id = entry["id"]

    def post(set_video_id):
        body = yt_core.playlist_edit_body(
            "WL", video_id=video_id, add=not remove,
            set_video_id=set_video_id)
        data = innertube_post("browse/edit_playlist", body, cookies,
                              brand_account_id=brand_account_id)
        ok, reason = yt_core.playlist_edit_status(data)
        if not ok:
            raise InnerTubeError(
                400, "InnerTube browse/edit_playlist が"
                f"失敗を返しました: {reason}")
        return data

    if not remove:
        return post(None)

    def fresh_set_video_id():
        entries = fetch_playlist_videos(
            cookies, "WL", brand_account_id=brand_account_id)
        for e in entries:
            if e["id"] == video_id:
                return e.get("set_video_id"), True, len(entries)
        return None, False, len(entries)

    set_video_id = entry.get("set_video_id")
    try:
        fresh, present, _count = fresh_set_video_id()
        if present:
            set_video_id = fresh
    except InnerTubeError:
        pass  # 取得失敗時は手元の値でまず試す
    try:
        return post(set_video_id)
    except InnerTubeError:
        fresh, present, count = fresh_set_video_id()
        if not present and count < 200:
            return {"status": "STATUS_SUCCEEDED",
                    "already_removed": True}
        if present and fresh == set_video_id and set_video_id:
            # 同じ値で再送しても結果は同じ。動画ID指定へ落とす
            fresh = None
        return post(fresh)


def create_playlist(cookies, title, privacy="PRIVATE", video_id=None,
                    brand_account_id=None):
    """再生リストを新規作成し、新しいIDを返す。

    video_id 指定時はその動画入りで作る。HTTP成功でもIDが返らなければ
    失敗として InnerTubeError を投げる（成功したことにしない）。
    """
    body = yt_core.playlist_create_body(title, privacy, video_id=video_id)
    data = innertube_post("playlist/create", body, cookies,
                          brand_account_id=brand_account_id)
    playlist_id = yt_core.parse_created_playlist_id(data)
    if not playlist_id:
        raise InnerTubeError(
            0, "作成応答に再生リストIDが含まれていませんでした。")
    return playlist_id


def delete_playlist(cookies, playlist_id, brand_account_id=None):
    """自分の再生リストを削除する（playlist/delete）。"""
    body = yt_core.playlist_delete_body(playlist_id)
    return innertube_post("playlist/delete", body, cookies,
                          brand_account_id=brand_account_id)


def fetch_playlist_metadata(cookies, playlist_id,
                            brand_account_id=None):
    """再生リストの現在の名前・説明・公開範囲（取れた分だけ）。"""
    data = innertube_browse(cookies, f"VL{playlist_id}",
                            brand_account_id=brand_account_id)
    return yt_core.parse_playlist_metadata(data)


def edit_playlist_metadata(cookies, playlist_id, title=None,
                           description=None, privacy=None,
                           brand_account_id=None):
    """名前・説明・公開範囲を変更する（browse/edit_playlist）。

    Noneの項目は送らない。HTTP 200でも STATUS_FAILED なら失敗。
    """
    body = yt_core.playlist_metadata_edit_body(
        playlist_id, title=title, description=description,
        privacy=privacy)
    if not body["actions"]:
        raise InnerTubeError(0, "変更する項目がありません。")
    data = innertube_post("browse/edit_playlist", body, cookies,
                          brand_account_id=brand_account_id)
    ok, reason = yt_core.playlist_edit_status(data)
    if not ok:
        raise InnerTubeError(
            400, "InnerTube browse/edit_playlist が"
            f"失敗を返しました: {reason}")
    return data


def fetch_video_state(cookies, video_id, brand_account_id=None):
    data = innertube_post(
        "next", {"context": yt_core.innertube_context(),
                 "videoId": video_id}, cookies,
        brand_account_id=brand_account_id)
    return yt_core.parse_video_state(data)


def fetch_sponsor_segments(video_id, categories):
    """SponsorBlockからスキップ区間を取る。404・失敗時は空（静かに無効）。"""
    if not video_id or not categories:
        return []
    req = urllib.request.Request(
        yt_core.sponsorblock_url(video_id, categories),
        headers={"User-Agent": "YT-player"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - 404（区間なし）含め静かに無効化
        return []
    return yt_core.parse_sponsor_segments(data, categories)


def fetch_comments(cookies, video_id, continuation=None,
                   brand_account_id=None):
    """通常コメントを取る（ログイン不要。あればCookieも使う）。

    continuationが無ければnext応答から継続トークンを取り、
    続けてコメント本体を取得する。
    """
    if continuation:
        data = innertube_post(
            "next", {"context": yt_core.innertube_context(),
                     "continuation": continuation}, cookies,
            brand_account_id=brand_account_id)
        return yt_core.parse_comments(data)
    data = innertube_post(
        "next", {"context": yt_core.innertube_context(),
                 "videoId": video_id}, cookies,
        brand_account_id=brand_account_id)
    result = yt_core.parse_comments(data)
    if result["comments"] or not result["continuation"]:
        return result
    entry = result.get("live_chat")
    data = innertube_post(
        "next", {"context": yt_core.innertube_context(),
                 "continuation": result["continuation"]}, cookies,
        brand_account_id=brand_account_id)
    result = yt_core.parse_comments(data)
    if entry and not result.get("live_chat"):
        result["live_chat"] = entry
    return result


def fetch_live_chat_entry(cookies, video_id, brand_account_id=None):
    """next応答からライブチャットの入口（continuation等）を取る。

    投稿用paramsはこの応答で決まるため、入口取得の時点で
    選択チャンネルを付ける（投稿だけ付け替えても効かない）。
    """
    data = innertube_post(
        "next", {"context": yt_core.innertube_context(),
                 "videoId": video_id}, cookies,
        brand_account_id=brand_account_id)
    return yt_core.parse_live_chat_entry(data)


def fetch_live_chat(cookies, continuation, replay=False,
                    player_offset_ms=None, brand_account_id=None):
    """ライブチャット／チャットリプレイを1ページ取る。"""
    endpoint = ("live_chat/get_live_chat_replay" if replay
                else "live_chat/get_live_chat")
    data = innertube_post(
        endpoint,
        yt_core.live_chat_poll_body(continuation, player_offset_ms),
        cookies, brand_account_id=brand_account_id)
    return yt_core.parse_live_chat(data)


def send_live_chat(cookies, params, text, brand_account_id=None):
    """ライブチャットへ投稿する。送信できたメッセージを返す（無ければNone）。"""
    data = innertube_post(
        "live_chat/send_message",
        yt_core.live_chat_send_body(params, text), cookies,
        brand_account_id=brand_account_id)
    return yt_core.parse_live_chat_send_result(data)


def music_post(endpoint, body, cookies, mobile=False, timeout=20,
               brand_account_id=None):
    """YouTube Music InnerTubeへPOSTする。失敗時はInnerTubeError。"""
    url = (f"{yt_core.MUSIC_ORIGIN}/youtubei/v1/{endpoint}"
           f"?key={yt_core.MUSIC_API_KEY}&prettyPrint=false")
    payload = dict(body)
    payload["context"] = yt_core.music_context(
        mobile=mobile, on_behalf_of_user=brand_account_id)
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers=yt_core.music_headers(cookies))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            data = json.loads(e.read().decode("utf-8", "replace"))
            detail = (data.get("error") or {}).get("message") or ""
        except Exception:  # noqa: BLE001
            pass
        raise InnerTubeError(
            e.code, f"Music {endpoint} がHTTP {e.code}を返しました"
            + (f": {detail}" if detail else "")) from e
    except OSError as e:
        raise InnerTubeError(0, f"通信に失敗しました: {e}") from e


def fetch_music_home(cookies, continuation=None,
                     brand_account_id=None):
    """Musicホーム1ページ分 {items, continuation} を取る。

    continuationがあれば続きページ、無ければ初回ページ。
    トークンそのものはログに出さない（有無と件数だけ）。
    """
    if continuation:
        data = music_post("browse", {"continuation": continuation},
                          cookies, brand_account_id=brand_account_id)
    else:
        data = music_post("browse", {"browseId": "FEmusic_home"}, cookies,
                          brand_account_id=brand_account_id)
    page = yt_core.parse_music_home_page(data, limit=120)
    _log(f"[yt-player] music home: "
         f"page={'more' if continuation else 'first'} "
         f"entries={len(page['items'])} "
         f"continuation={'yes' if page['continuation'] else 'no'}",
         flush=True)
    return page


def fetch_music_search(cookies, query, filter_key="all",
                       brand_account_id=None):
    body = {"query": query}
    params = yt_core.MUSIC_SEARCH_PARAMS.get(filter_key)
    if params:
        body["params"] = params
    data = music_post("search", body, cookies,
                      brand_account_id=brand_account_id)
    entries = yt_core.parse_music_items(data, limit=60)
    if entries:
        return entries, None
    # Music検索が空なら通常YouTube検索へ落とす（理由は表示側へ返す）
    fallback = search_videos(query, False, cookies,
                             brand_account_id=brand_account_id)
    for entry in fallback:
        entry.setdefault("kind", "video")
    return fallback, "Music検索が空だったため通常検索の結果を表示しています。"


def fetch_music_library(cookies, section, brand_account_id=None):
    browse_id = yt_core.MUSIC_LIBRARY_BROWSE[section]
    data = music_post("browse", {"browseId": browse_id}, cookies,
                      brand_account_id=brand_account_id)
    entries = yt_core.parse_music_items(data, limit=200)
    notice = yt_core.music_response_notice(data)
    # 値そのものは出さず、認証が付いたかと件数・案内文だけ残す
    _log(f"[yt-player] music library: section={section} "
          f"auth={'yes' if cookies else 'no'} entries={len(entries)} "
          f"notice={notice or '-'}", flush=True)
    return entries, notice


def fetch_music_collection(cookies, browse_id,
                           brand_account_id=None):
    data = music_post("browse", {"browseId": browse_id}, cookies,
                      brand_account_id=brand_account_id)
    return yt_core.parse_music_collection(data, limit=300)


def fetch_music_lyrics(cookies, video_id, brand_account_id=None):
    """歌詞を取る。同期歌詞（Android名義）→通常歌詞の順に試す。

    歌詞タブ自体が無い曲はNone。取得失敗もNoneに落とし、
    表示側で「歌詞がありません」と出す（再生は止めない）。
    """
    if not video_id:
        return None
    try:
        data = music_post("next", {"videoId": video_id}, cookies,
                          brand_account_id=brand_account_id)
    except InnerTubeError:
        return None
    browse_id = yt_core.parse_music_lyrics_browse_id(data)
    if not browse_id:
        return None
    for mobile in (True, False):
        try:
            data = music_post("browse", {"browseId": browse_id},
                              cookies, mobile=mobile,
                              brand_account_id=brand_account_id)
        except InnerTubeError:
            continue
        lyrics = yt_core.parse_music_lyrics(data)
        if lyrics and (lyrics["timed"] or not mobile):
            return lyrics
        if lyrics:
            plain = lyrics
    return locals().get("plain")


def fetch_artwork(url):
    """ジャケット画像のバイト列を取る（表示側でQPixmap化）。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def report_playback(cookies, video_id, brand_account_id=None):
    """再生開始をYouTube側へ報告する（履歴・おすすめ学習用）。

    player応答のvideostatsPlaybackUrlが取れた場合だけ叩く。
    取れなければ何もしない（無理に作らない）。
    """
    data = innertube_post(
        "player", {"context": yt_core.innertube_context(),
                   "videoId": video_id,
                   "playbackContext": {"contentPlaybackContext": {
                       "html5Preference": "HTML5_PREF_WANTS"}}},
        cookies, brand_account_id=brand_account_id)
    url = yt_core.parse_playback_tracking_url(data)
    if not url:
        return False
    sep = "&" if "?" in url else "?"
    url = f"{url}{sep}cpn={yt_core.make_cpn()}&ver=2&c=WEB"
    req = urllib.request.Request(
        url, headers=yt_core.innertube_headers(cookies))
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()
    return True


def run_login_helper(mode):
    """ログイン用ヘルパーを別プロセスで実行し、(終了コード, メッセージ)。

    ソース実行では login_helper.py、exe版では同じ exe の
    --login-helper 再起動（yt_core.login_helper_command）。
    結果メッセージは一時ファイルでも受け取る（--noconsole の exe は
    stdout が当てにならないため。stdout があればそちらを優先）。
    """
    result_path = None
    try:
        fd, result_path = tempfile.mkstemp(
            prefix="yt_player_login_", suffix=".txt")
        os.close(fd)
        cmd = yt_core.login_helper_command(
            sys.executable, _IS_FROZEN, LOGIN_HELPER, mode,
            PROFILE_DIR, COOKIES_PATH, result_path=result_path)
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=900)
        result_text = ""
        if result_path:
            try:
                with open(result_path, encoding="utf-8") as f:
                    result_text = f.read()
            except OSError:
                pass
        # 子が例外で落ちた場合の理由は stderr にしか無いので捨てない
        message = yt_core.login_helper_result_message(
            proc.stdout, proc.stderr, result_text, proc.returncode)
        if proc.returncode != 0:
            _warn_log("[yt-player] login helper failed:",
                      f"code={proc.returncode}", message)
        return proc.returncode, message
    finally:
        if result_path:
            try:
                os.remove(result_path)
            except OSError:
                pass


def fetch_rss(channel_id):
    url = yt_core.rss_url_for_channel(channel_id, "videos")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        xml_text = resp.read().decode("utf-8", "replace")
    return yt_core.parse_rss(xml_text)


def fetch_subtitle_cues(track):
    req = urllib.request.Request(track.url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8", "replace")
    return yt_core.parse_subtitle_text(text, track.ext)


def fetch_first_cues(candidates):
    """候補を順に試し、最初に取れた字幕を返す。

    自動翻訳トラックは429等で空になることがあるため、
    その場合は原語の自動生成など次の候補へ落とす。
    """
    for track in candidates:
        try:
            cues = fetch_subtitle_cues(track)
        except Exception:
            continue
        if cues:
            return track, cues
    return None, []


# ------------------------------------------------------------------ 右パネル


def find_deno():
    """deno実行ファイルの場所。

    exe版は全部入り zip ルートの同梱 deno.exe が本命。次に PATH、
    最後に Python の Scripts（ソース実行で yt-dlp[deno] 同梱分）。
    """
    bundled = yt_core.bundled_deno_path(BASE_DIR)
    if bundled:
        return bundled
    found = shutil.which("deno")
    if found:
        return found
    cand = os.path.join(sysconfig.get_path("scripts"),
                        "deno" + (sysconfig.get_config_var("EXE") or ""))
    return cand if os.path.exists(cand) else None


def find_ffmpeg():
    """yt-dlpが映像+音声の結合に使うffmpegを探す（無ければNone）。

    nico-playerと同じ順序: PATH → アプリと同じフォルダの
    ffmpeg.exe / ffmpeg → imageio-ffmpeg同梱バイナリ
    （py -m pip install imageio-ffmpeg で入る。requirements.txt
    にも入れてある）。同梱バイナリはファイル名が ffmpeg.exe では
    ないため、ffmpeg.exe の名前で一時フォルダへコピーして渡す
    （そのままだとyt-dlpが見つけられない場合があるため）。
    """
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for name in ("ffmpeg.exe", "ffmpeg"):
        cand = os.path.join(BASE_DIR, name)
        if os.path.isfile(cand):
            return cand
    try:
        import imageio_ffmpeg
        src = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None
    if not src or not os.path.isfile(src):
        return None
    target_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    if os.path.basename(src).lower() == target_name:
        return src
    try:
        dst_dir = os.path.join(
            tempfile.gettempdir(), "yt_player_cache", "bin")
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, target_name)
        need_copy = True
        if os.path.isfile(dst):
            try:
                need_copy = os.path.getsize(dst) != os.path.getsize(src)
            except OSError:
                need_copy = True
        if need_copy:
            shutil.copy2(src, dst)
        return dst if os.path.isfile(dst) else None
    except Exception:  # noqa: BLE001
        return None


def download_video_file(url, *, merge, ffmpeg_path, quality_cap,
                        codec_pref, cookiefile, use_ad_context,
                        pot_enabled, progress):
    """動画を downloads フォルダへ保存し、出来上がったパスを返す。

    取得は再生と同じ ydl_extract 経路（Cookie・player_client・
    PO Token・Cookieなし再取得等のフォールバック込み）を1回だけ
    使う。保存自体はその info を yt-dlp の process_info へ渡す形で、
    player取得を二重に走らせない。画質は再生の画質上限設定と同じ
    （yt_core.download_format_selector）。progress は表示用文字列
    （"42" のような%数字、または「結合中…」等）を受け取る関数で、
    ワーカースレッドから呼ばれる。
    """
    info = ydl_extract(
        url, cookiefile=cookiefile, use_ad_context=use_ad_context,
        pot_enabled=pot_enabled, quality_cap=quality_cap)
    if not isinstance(info, dict) or not info:
        raise RuntimeError("動画情報を取得できませんでした")
    info.pop("_yt_player_extract_timing", None)
    if info.get("entries"):
        # プレイリスト等はまるごと保存しない。対象動画の分だけ拾う
        want = yt_core.video_id_from_url(url)
        entries = [e for e in info["entries"] if e]
        match = [e for e in entries if e.get("id") == want]
        if not match:
            raise RuntimeError(
                "単体動画として取得できませんでした"
                "（プレイリスト等のURLは保存対象外です）")
        info = match[0]
    if info.get("is_live"):
        raise RuntimeError(
            "ライブ配信中は保存できません。"
            "アーカイブになってからお試しください")
    if merge:
        video, audio = yt_core.select_formats(
            info, quality_cap=quality_cap, codec_pref=codec_pref)
    else:
        video, audio = yt_core.select_combined_format(
            info, quality_cap=quality_cap), None
        if video is None:
            raise RuntimeError(
                yt_core.ffmpeg_missing_message(quality_cap)
                + "\n\nこの動画には結合不要な一体型形式が"
                "ありませんでした。")
    # 広告待ち（available_at）前に開くと403になる形式があるため、
    # 再生と同じだけ待ってから落とす（SABR経路は保存では使わない）
    wait = yt_core.playback_wait_seconds(video, audio, info)
    if wait > 0:
        progress("広告待ちのため少し待っています…")
        time.sleep(wait)
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    state = {"last": -1}

    def prog_hook(d):
        try:
            pct = yt_core.download_progress_percent(d, state["last"])
            if pct is not None and pct != state["last"]:
                state["last"] = pct
                progress(str(pct))
        except Exception:  # noqa: BLE001
            pass

    def pp_hook(d):
        try:
            if d.get("status") == "started":
                progress("結合中…")
        except Exception:  # noqa: BLE001
            pass

    opts = {
        "outtmpl": os.path.join(
            DOWNLOAD_DIR, "%(title)s [%(id)s].%(ext)s"),
        "format": yt_core.download_format_selector(
            quality_cap, codec_pref, merge=merge),
        "noplaylist": True,
        "overwrites": False,
        "concurrent_fragment_downloads": 4,
        "quiet": True,
        "noprogress": True,
        "logger": YtdlTimingLogger(
            time.perf_counter(), verbose=_VERBOSE_LOG),
        "progress_hooks": [prog_hook],
        "postprocessor_hooks": [pp_hook],
    }
    if merge:
        opts["merge_output_format"] = \
            yt_core.download_merge_output_format(codec_pref)
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path
    if cookiefile and os.path.exists(cookiefile):
        opts["cookiefile"] = cookiefile
    import yt_dlp
    with yt_dlp.YoutubeDL(opts) as ydl:
        result = ydl.process_info(info)
    saved = yt_core.saved_file_from_info(result or info)
    return saved or DOWNLOAD_DIR


class SabrRelay:
    """SABR中継サイドカー（Deno）の起動・停止とready待ち。

    サイドカーはstdoutへJSON行でready/errorを通知し、それ以外の
    ログは [sabr-relay] 付きで出す。詳細ログ有効時だけ流し、
    その場合も伏せ字を通す（エラーは例外側で伝わる）。
    """

    def __init__(self, command, env=None):
        self.command = command
        # exe版は同梱 deno-cache を DENO_DIR で指す（yt_core.sabr_deno_env）
        self.env = env
        self.proc = None
        self.ready = None
        self.error = None
        self._event = threading.Event()

    def start(self, timeout=40.0):
        """起動してreadyを待つ。成功でready辞書、失敗で例外。"""
        self.proc = subprocess.Popen(
            self.command, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env=self.env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._reader, daemon=True).start()
        if not self._event.wait(timeout):
            self.stop()
            raise RuntimeError(f"SABR中継の起動が{timeout:.0f}秒以内に"
                               "完了しませんでした")
        if self.error:
            self.stop()
            raise RuntimeError(self.error)
        return self.ready

    def _reader(self):
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\r\n")
                if not line:
                    continue
                event = yt_core.parse_sabr_event(line)
                if event and event.get("event") == "ready":
                    self.ready = event
                    self._event.set()
                    continue
                if event and event.get("event") == "error":
                    self.error = str(event.get("message") or "不明なエラー")
                    self._event.set()
                    continue
                _log(line)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if self.ready is None and self.error is None:
                self.error = "SABR中継プロセスが終了しました"
            self._event.set()

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:  # noqa: BLE001
            pass


class RightPanel(QWidget):
    """右パネル。分離時はこのウィジェット自体が別ウィンドウへ引っ越す。"""
    detach_requested = Signal()

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.detached = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(4)
        self.detach_btn = QPushButton("分離")
        self.detach_btn.setToolTip("パネルを別ウィンドウに分離 / 合体")
        self.detach_btn.clicked.connect(lambda: self.detach_requested.emit())
        # 追従（nico-playerのマグネット）: 分離中だけ出す。ONの間、
        # 分離パネルがメインウィンドウの右横に吸着して付いてくる。
        # OFFの間は自由配置。状態は設定に保存する。
        self.magnet_btn = QPushButton("追従")
        self.magnet_btn.setCheckable(True)
        self.magnet_btn.setChecked(
            bool(host.settings.get("panel_magnet", True)))
        self.magnet_btn.setToolTip(
            "分離中、動画のウィンドウの横に合わせて追従します")
        self.magnet_btn.toggled.connect(
            lambda checked: host.on_panel_magnet_toggled(checked))
        self.magnet_btn.setVisible(False)
        self.music_btn = QPushButton("Music")
        self.music_btn.setCheckable(True)
        self.music_btn.setToolTip("Musicモードと動画モードを切り替える")
        self.music_btn.clicked.connect(
            lambda checked: host.set_music_mode(checked))
        for btn in (self.detach_btn, self.magnet_btn, self.music_btn):
            btn.setFixedHeight(26)
            btn.setCursor(Qt.PointingHandCursor)
        # 音量はnico-playerと同じく右パネル最上段の右端に置く。
        # 分離中もパネルごと別窓に付いてくるので同じ位置で操作できる。
        # ↑/↓キーもこのスライダー経由で連動する（host.nudge_volume）。
        self.vol_icon = QLabel()
        self.vol_icon.setToolTip("音量（↑ / ↓キー）")
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(int(host.settings.get("volume", 80)))
        self.vol_slider.setFixedWidth(90)
        self.vol_slider.setToolTip("音量（0〜100、↑ / ↓キー）")
        self.vol_slider.valueChanged.connect(host.on_volume_changed)
        top.addWidget(self.detach_btn)
        top.addWidget(self.magnet_btn)
        top.addWidget(self.music_btn)
        top.addStretch(1)
        top.addWidget(self.vol_icon)
        top.addWidget(self.vol_slider)
        layout.addLayout(top)

        # 常設検索バー（nico-player式にタブ群の上へ置く）。
        # どのタブからでも検索でき、動画モードでは通常検索、
        # MusicモードではMusic検索になる。URL欄と同じ角丸枠＋
        # アイコンボタン形で、入力内容はモードごとに保持する。
        # 字幕一覧モードでもこの行は残る（検索したら字幕一覧を
        # 閉じて検索タブへ移る）。分離中もパネルごと付いてくる。
        self._search_queries = {"video": "", "music": ""}
        self.search_bar = QFrame()
        self.search_bar.setObjectName("searchBar")
        self.search_bar.setFixedHeight(30)
        search_lay = QHBoxLayout(self.search_bar)
        search_lay.setContentsMargins(2, 2, 2, 2)
        search_lay.setSpacing(2)
        self.panel_search_input = QLineEdit()
        self.panel_search_input.setMinimumWidth(80)
        self.panel_search_input.returnPressed.connect(
            host.on_panel_search)
        self.panel_search_btn = QPushButton()
        self.panel_search_btn.setFixedSize(26, 26)
        self.panel_search_btn.setIconSize(QSize(18, 18))
        self.panel_search_btn.setCursor(Qt.PointingHandCursor)
        self.panel_search_btn.clicked.connect(host.on_panel_search)
        search_lay.addWidget(self.panel_search_input, 1)
        search_lay.addWidget(self.panel_search_btn, 0)
        layout.addWidget(self.search_bar)
        self._apply_search_bar_route(music_mode=False)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_home(), "ホーム")
        self.tabs.addTab(self._build_detail(), "詳細")
        self.tabs.addTab(self._build_search(), "検索")
        self.tabs.addTab(self._build_mypage(), "マイページ")
        # 未ログインなので初期タブはマイページ
        self.tabs.setCurrentIndex(3)
        # 字幕一覧モードとMusicモードは右パネル全体を差し替える
        # （各モードのタブ状態は保持。字幕一覧とMusicは排他）
        self.stack = QStackedWidget()
        self.stack.addWidget(self.tabs)
        self.stack.addWidget(self._build_subtitle_list())
        self.stack.addWidget(self._build_music())
        layout.addWidget(self.stack, 1)
        # パネルの一番下: アップデートのお知らせ（nico-playerと同じ。
        # 新版があるときだけ出す。押すと更新の確認ダイアログ）
        self.update_notice_row = QWidget()
        n_row = QHBoxLayout(self.update_notice_row)
        n_row.setContentsMargins(0, 0, 0, 0)
        n_row.addStretch(1)
        self.update_notice_btn = UpdateNotice()
        self.update_notice_btn.clicked.connect(
            host.on_update_notice_clicked)
        n_row.addWidget(self.update_notice_btn)
        self.update_notice_row.setVisible(False)
        layout.addWidget(self.update_notice_row)
        self.subtitle_list_mode = False
        self.music_mode = False
        self._subtitle_follow_until = 0.0
        self._subtitle_programmatic_scroll = False
        self._subtitle_programmatic_at = 0.0
        self._subtitle_current_row = -1

    def closeEvent(self, event):
        # 分離ウィンドウを閉じたら、消さずにメインへ戻す
        if self.detached:
            event.ignore()
            self.detach_requested.emit()
        else:
            super().closeEvent(event)

    def show_update_notice(self, version):
        self.update_notice_btn.show_version(version)
        self.update_notice_btn.apply_theme(
            self.host.settings.get("theme", "dark"))
        self.update_notice_row.setVisible(True)

    def hide_update_notice(self):
        self.update_notice_btn.clear_version()
        self.update_notice_row.setVisible(False)

    # ---- 字幕一覧モード
    def _build_subtitle_list(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.subtitle_list_label = QLabel("字幕一覧")
        back_btn = QPushButton("戻る")
        back_btn.clicked.connect(lambda: self.host.set_subtitle_list_mode(False))
        row.addWidget(self.subtitle_list_label, 1)
        row.addWidget(back_btn)
        lay.addLayout(row)
        self.subtitle_list = QListWidget()
        # スクロールバーの値をピクセル単位に固定する（既定のScrollPerItemは
        # 値が行番号になり、ピクセルで計算した目標位置とずれる）。
        self.subtitle_list.setVerticalScrollMode(
            QAbstractItemView.ScrollPerPixel)
        # setCurrentRowでQtが勝手にスクロールしないようにする。
        # 位置合わせはset_subtitle_current_rowだけに任せる。
        self.subtitle_list.setAutoScroll(False)
        # 行の高さをそろえる。折り返しで高さがばらばらだと、
        # 遠くへスクロールしたときの着地位置が大きくずれる。
        self.subtitle_list.setWordWrap(False)
        self.subtitle_list.setUniformItemSizes(True)
        self.subtitle_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.subtitle_list.itemClicked.connect(
            self.host.on_subtitle_line_clicked)
        self.subtitle_list.verticalScrollBar().valueChanged.connect(
            self._on_subtitle_list_scrolled)
        lay.addWidget(self.subtitle_list, 1)
        return page

    def _on_subtitle_list_scrolled(self, _value):
        # 手動スクロール中は自動追従を止め、5秒後に再開する。
        # 自動追従のsetValueはフラグ中に同期で通知されるので無視される。
        # 念のため直後0.5秒以内の通知も手動扱いしない（遅れて届く
        # 通知があってもシーク直後に追従が止まらないようにする）。
        if self._subtitle_programmatic_scroll:
            return
        if time.monotonic() - self._subtitle_programmatic_at < 0.5:
            return
        self._subtitle_follow_until = time.monotonic() + 5.0

    def show_subtitle_list(self, cues):
        self.subtitle_list_mode = True
        self._subtitle_current_row = -1
        self._subtitle_follow_until = 0.0
        self.refresh_subtitle_list(cues)
        self.stack.setCurrentIndex(1)

    def hide_subtitle_list(self):
        self.subtitle_list_mode = False
        self.stack.setCurrentIndex(2 if self.music_mode else 0)

    def _apply_search_bar_route(self, music_mode):
        """常設検索バーのプレースホルダ等をモードに合わせる。"""
        route = yt_core.search_bar_route(music_mode=music_mode)
        self.panel_search_input.setPlaceholderText(route["placeholder"])
        self.panel_search_input.setToolTip(route["tooltip"])
        self.panel_search_btn.setToolTip(route["tooltip"])

    def set_music_mode(self, on):
        on = bool(on)
        if on != self.music_mode:
            # 入力内容はモードごとに保持し、切り替えで混ざらないようにする
            current = "music" if self.music_mode else "video"
            nxt = "music" if on else "video"
            self._search_queries[current] = self.panel_search_input.text()
            self.panel_search_input.setText(self._search_queries[nxt])
        self.music_mode = on
        self._apply_search_bar_route(music_mode=on)
        if self.music_btn.isChecked() != on:
            self.music_btn.blockSignals(True)
            self.music_btn.setChecked(on)
            self.music_btn.blockSignals(False)
        if on:
            # 字幕一覧とMusicは排他。字幕一覧は閉じてMusicへ
            self.subtitle_list_mode = False
            self.stack.setCurrentIndex(2)
        else:
            # 動画モードへ戻ると元のタブに戻る（字幕一覧には戻らない）
            self.stack.setCurrentIndex(0)

    def refresh_subtitle_list(self, cues):
        self._subtitle_programmatic_scroll = True
        try:
            self.subtitle_list.clear()
            # 空でも作り直し直後は現在行なし・追従ありに戻す。
            self._subtitle_current_row = -1
            self._subtitle_follow_until = 0.0
            if not cues:
                self.subtitle_list_label.setText("字幕一覧")
                self.subtitle_list.addItem("字幕がありません。")
                return
            self.subtitle_list_label.setText(f"字幕一覧（{len(cues)}行）")
            for cue in cues:
                item = QListWidgetItem(
                    f"{yt_core.format_time(cue.start)}  {cue.text}")
                item.setData(Qt.UserRole, cue.start)
                item.setToolTip(cue.text)
                self.subtitle_list.addItem(item)
        finally:
            self._subtitle_programmatic_scroll = False

    def set_subtitle_current_row(self, index):
        if not self.subtitle_list_mode or index is None:
            return
        if index < 0 or index >= self.subtitle_list.count():
            return
        changed = index != self._subtitle_current_row
        follow = time.monotonic() >= self._subtitle_follow_until
        # 同じ行のままでも、追従が再開したら位置を合わせ直す。
        if not changed and not follow:
            return
        moved = False
        self._subtitle_programmatic_scroll = True
        try:
            if changed:
                self.subtitle_list.setCurrentRow(index)
                self._subtitle_current_row = index
            if follow:
                item = self.subtitle_list.item(index)
                if item is not None:
                    # nico-playerと同じく、現在の字幕は上から約8割の
                    # 位置に置く。ScrollPerPixelなのでスクロールバーの
                    # 値はピクセル。今いるところとの差分だけ動かすので、
                    # 何度呼んでも同じ着地になる。
                    bar = self.subtitle_list.verticalScrollBar()
                    rect = self.subtitle_list.visualItemRect(item)
                    target = yt_core.subtitle_scroll_value(
                        bar.value(), bar.minimum(), bar.maximum(),
                        rect.top(),
                        self.subtitle_list.viewport().height())
                    if target is not None and target != bar.value():
                        bar.setValue(target)
                        moved = True
        finally:
            self._subtitle_programmatic_scroll = False
            # 実際にスクロールバーを動かしたときだけ記録する
            # （ハイライトだけの更新にすると手動スクロールの検知を
            # 握りつぶしてしまうため）。
            if moved:
                self._subtitle_programmatic_at = time.monotonic()

    # ---- ホーム（器）
    def _build_home(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        switch = QHBoxLayout()
        self.home_rec_btn = QPushButton("おすすめ")
        self.home_shorts_btn = QPushButton("Shortsのおすすめ")
        for btn in (self.home_rec_btn, self.home_shorts_btn):
            btn.setCheckable(True)
            switch.addWidget(btn)
        self.home_rec_btn.setChecked(True)
        self.home_rec_btn.clicked.connect(lambda: self._home_switch(False))
        self.home_shorts_btn.clicked.connect(lambda: self._home_switch(True))
        lay.addLayout(switch)
        self.home_status = QLabel("")
        self.home_status.setWordWrap(True)
        lay.addWidget(self.home_status)
        self.home_retry_btn = QPushButton("再試行")
        self.home_retry_btn.clicked.connect(
            lambda: self.host.load_home(self.home_shorts_btn.isChecked()))
        lay.addWidget(self.home_retry_btn)
        self.home_list = QListWidget()
        self.host.style_video_list(self.home_list)
        self.home_list.itemClicked.connect(
            lambda item: self.host.play_list_item(self.home_list, item))
        self.host.attach_video_menu(self.home_list)
        lay.addWidget(self.home_list, 1)
        self.home_shorts_mode = False
        return page

    def _home_switch(self, shorts):
        self.home_rec_btn.setChecked(not shorts)
        self.home_shorts_btn.setChecked(shorts)
        self.home_shorts_mode = shorts
        self.host.load_home(shorts)

    # ---- 詳細（ライブ時は［詳細／チャット］切り替え付き）
    def _build_detail(self):
        # 外側: 切り替えボタン（ライブ/アーカイブ時だけ表示）＋
        # 詳細ページとチャットページのスタック
        outer = QWidget()
        outer_lay = QVBoxLayout(outer)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(4)
        switch = QHBoxLayout()
        self.detail_page_btn = QPushButton("詳細")
        self.chat_page_btn = QPushButton("チャット")
        for btn in (self.detail_page_btn, self.chat_page_btn):
            btn.setCheckable(True)
            switch.addWidget(btn)
        self.detail_page_btn.setChecked(True)
        self.detail_page_btn.clicked.connect(
            lambda: self.show_detail_page(False))
        self.chat_page_btn.clicked.connect(
            lambda: self.show_detail_page(True))
        self.detail_switch_row = QWidget()
        self.detail_switch_row.setLayout(switch)
        self.detail_switch_row.setVisible(False)
        outer_lay.addWidget(self.detail_switch_row)
        self.detail_stack = QStackedWidget()
        self.detail_stack.addWidget(self._build_detail_page())
        self.detail_stack.addWidget(self._build_chat_page())
        outer_lay.addWidget(self.detail_stack, 1)
        self.detail_chat_mode = None  # None / "live" / "replay"
        return outer

    def _build_chat_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.chat_status = QLabel("")
        self.chat_status.setWordWrap(True)
        lay.addWidget(self.chat_status)
        # 表示切り替え（公式のチャット上部メニュー寄せ）。
        # 選択肢がサーバーから取れたときだけ出す
        self.emoji_loader = EmojiLoader()
        view_row = QHBoxLayout()
        self.chat_view_combo = QComboBox()
        self.chat_view_combo.setToolTip(
            "トップチャットは一部を省いた表示、"
            "すべてのチャットは省かずに表示します")
        self.chat_view_combo.activated.connect(
            lambda _index: self.host.on_chat_view_changed(
                self.chat_view_combo.currentData()))
        view_row.addWidget(self.chat_view_combo)
        view_row.addStretch(1)
        self.chat_view_row = QWidget()
        self.chat_view_row.setLayout(view_row)
        self.chat_view_row.setVisible(False)
        lay.addWidget(self.chat_view_row)
        # 固定メッセージのバナー（リストの上に常駐）。
        # 絵文字画像はチャット行と同じキャッシュから供給する
        self.chat_banner = QTextBrowser()
        self.chat_banner.setOpenExternalLinks(False)
        self.chat_banner.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.chat_banner.setVerticalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.chat_banner.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.chat_banner.setDocument(_ChatDocument(self.emoji_loader))
        self.chat_banner.document().setDocumentMargin(6)
        self.chat_banner.document().documentLayout() \
            .documentSizeChanged.connect(self._resize_chat_banner)
        self.chat_banner.setVisible(False)
        self._chat_banner_shown = None
        self._chat_banner_current = None
        lay.addWidget(self.chat_banner)
        self.chat_list = QListWidget()
        self.chat_list.setWordWrap(True)
        self.chat_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 名前・本文・絵文字を色分けして描く（ChatItemDelegate）。
        # 幅が変わったら行の高さを取り直す
        self.chat_delegate = ChatItemDelegate(
            self.emoji_loader,
            lambda: self.host.settings.get("theme", "dark") != "light",
            self.chat_list)
        self.chat_list.setItemDelegate(self.chat_delegate)
        self.chat_list.setResizeMode(QListView.Adjust)
        self.chat_list.setSpacing(1)
        self.emoji_loader.changed.connect(self._on_emoji_changed)
        self.chat_list.verticalScrollBar().valueChanged.connect(
            self._on_chat_scrolled)
        lay.addWidget(self.chat_list, 1)
        self.chat_new_btn = QPushButton("新着メッセージ")
        self.chat_new_btn.setVisible(False)
        self.chat_new_btn.clicked.connect(self._chat_jump_to_bottom)
        lay.addWidget(self.chat_new_btn)
        self.chat_notice = QLabel("")
        self.chat_notice.setWordWrap(True)
        lay.addWidget(self.chat_notice)
        row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("ライブチャットに投稿")
        self.chat_input.returnPressed.connect(self.host.on_chat_send)
        self.chat_send_btn = QPushButton("送信")
        self.chat_send_btn.clicked.connect(self.host.on_chat_send)
        row.addWidget(self.chat_input, 1)
        row.addWidget(self.chat_send_btn)
        lay.addLayout(row)
        self._chat_follow = True
        self._chat_programmatic_scroll = False
        self._chat_unread = 0
        return page

    def set_detail_chat_mode(self, mode):
        """mode: None（通常動画）/ "live" / "replay"。

        ライブ中は詳細側に通常コメントを出さない。アーカイブと
        通常動画では通常コメントを表示する。切り替えは詳細ページへ
        戻してから行う（動画が変わったらまず詳細を見せる）。
        """
        self.detail_chat_mode = mode
        self.detail_switch_row.setVisible(mode is not None)
        self.chat_page_btn.setText(
            "チャットリプレイ" if mode == "replay" else "チャット")
        show_comments = mode != "live"
        for widget in (self.comment_heading, self.comment_status,
                       self.comment_list):
            widget.setVisible(show_comments)
        if not show_comments:
            self.comment_more_btn.setVisible(False)
        self.show_detail_page(False)

    def show_detail_page(self, chat):
        self.detail_page_btn.setChecked(not chat)
        self.chat_page_btn.setChecked(chat)
        self.detail_stack.setCurrentIndex(1 if chat else 0)
        if chat:
            self._chat_jump_to_bottom()

    def _on_chat_scrolled(self, value):
        if self._chat_programmatic_scroll:
            return
        bar = self.chat_list.verticalScrollBar()
        self._chat_follow = value >= bar.maximum() - 4
        if self._chat_follow:
            self._chat_unread = 0
            self.chat_new_btn.setVisible(False)

    def _chat_jump_to_bottom(self):
        self._chat_follow = True
        self._chat_unread = 0
        self.chat_new_btn.setVisible(False)
        self._chat_programmatic_scroll = True
        try:
            self.chat_list.scrollToBottom()
        finally:
            self._chat_programmatic_scroll = False

    def clear_chat(self):
        self.chat_list.clear()
        self._chat_follow = True
        self._chat_unread = 0
        self.chat_new_btn.setVisible(False)
        self.chat_status.setText("")
        self.chat_notice.setText("")
        self.set_chat_banner(None)

    def set_chat_views(self, views, current_kind):
        """トップ／すべての切り替え選択肢をドロップダウンへ反映する。

        2種類そろわない配信では行ごと隠す（切り替え先が無い）。
        """
        combo = self.chat_view_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            for view in views or []:
                combo.addItem(
                    yt_core.chat_view_label(view.get("kind"))
                    or view.get("title") or "",
                    view.get("kind"))
            index = combo.findData(current_kind)
            if index >= 0:
                combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(False)
        self.chat_view_row.setVisible(combo.count() >= 2)

    def set_chat_banner(self, banner, force=False):
        """固定メッセージバナーを出す／消す（同じ内容なら描き直さない）。"""
        dark = self.host.settings.get("theme", "dark") != "light"
        message = (banner or {}).get("message") or {}
        signature = None
        if banner:
            signature = (banner.get("action_id"), banner.get("header"),
                         message.get("id"), message.get("text"), dark,
                         tuple(sorted(
                             segment["url"]
                             for segment in message.get("segments") or []
                             if segment.get("url")
                             in self.emoji_loader.failed)))
        if not force and signature == self._chat_banner_shown:
            return
        self._chat_banner_shown = signature
        self._chat_banner_current = banner
        if not banner:
            self.chat_banner.setVisible(False)
            return
        self.chat_banner.setStyleSheet(
            "QTextBrowser{background:%s;border:1px solid %s;"
            "border-left:3px solid #ffd600;border-radius:4px;}"
            % ("#333333" if dark else "#eeeeee",
               "#4e5058" if dark else "#c8ccd2"))
        self.chat_banner.setHtml(yt_core.chat_banner_html(
            banner, dark=dark,
            failed_emoji_urls=self.emoji_loader.failed))
        self.chat_banner.setVisible(True)
        self._resize_chat_banner()

    def refresh_chat_banner(self):
        """テーマ変更時などに固定バナーを描き直す。"""
        self.set_chat_banner(
            getattr(self, "_chat_banner_current", None), force=True)

    def _resize_chat_banner(self, size=None):
        if not self.chat_banner.isVisible():
            return
        if size is None:
            size = self.chat_banner.document().size()
        height = math.ceil(size.height()) + 2
        if height > 200:
            # 長い固定メッセージはバナー内スクロールで読む
            self.chat_banner.setVerticalScrollBarPolicy(
                Qt.ScrollBarAsNeeded)
            height = 200
        else:
            self.chat_banner.setVerticalScrollBarPolicy(
                Qt.ScrollBarAlwaysOff)
        if self.chat_banner.height() != height:
            self.chat_banner.setFixedHeight(height)

    def _on_emoji_changed(self, url):
        """絵文字画像の取得完了で、その絵文字を含む行を描き直す。"""
        banner = getattr(self, "_chat_banner_current", None)
        if banner:
            message = banner.get("message") or {}
            urls = [segment.get("url")
                    for segment in message.get("segments") or []]
            if url in urls or url == message.get("sticker_url"):
                # 失敗時はショートカット表記へ落ちるので描き直す。
                # 成功時は文書がキャッシュから引くため再描画だけ
                if url in self.emoji_loader.failed:
                    self.refresh_chat_banner()
                else:
                    self.chat_banner.viewport().update()
        for row in range(self.chat_list.count()):
            item = self.chat_list.item(row)
            message = item.data(Qt.UserRole + 2) or {}
            urls = [segment.get("url")
                    for segment in message.get("segments") or []]
            if url in urls or url == message.get("sticker_url"):
                # 失敗時はショートカット表記へ落ちて高さが変わりうる
                self.chat_list.viewport().update()
                if url in self.emoji_loader.failed:
                    self.chat_list.doItemsLayout()
                return

    def append_chat_items(self, items):
        """メッセージ辞書のリストを末尾へ足す（描画はデリゲート）。"""
        if not items:
            return
        for message in items:
            # 素のテキストはコピー・検索用の控え。表示はデリゲートが描く
            head = message.get("author") or "（名前なし）"
            text = message.get("text") or ""
            item = QListWidgetItem(f"{head}: {text}")
            item.setData(Qt.UserRole, message.get("id") or "")
            item.setData(Qt.UserRole + 1, message.get("author_id") or "")
            item.setData(Qt.UserRole + 2, message)
            self.chat_list.addItem(item)
        # 長時間配信で際限なく増えないよう上限を付ける
        while self.chat_list.count() > 500:
            self.chat_list.takeItem(0)
        if self._chat_follow:
            self._chat_jump_to_bottom()
        else:
            self._chat_unread += len(items)
            self.chat_new_btn.setText(
                f"新着メッセージ（{self._chat_unread}件）")
            self.chat_new_btn.setVisible(True)

    def remove_chat_items(self, message_ids, author_ids):
        if not message_ids and not author_ids:
            return
        ids = set(message_ids or [])
        authors = set(author_ids or [])
        for row in range(self.chat_list.count() - 1, -1, -1):
            item = self.chat_list.item(row)
            if item.data(Qt.UserRole) in ids or \
                    (item.data(Qt.UserRole + 1)
                     and item.data(Qt.UserRole + 1) in authors):
                self.chat_list.takeItem(row)

    def _build_detail_page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_scroll = scroll
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        self.detail_title = QLabel("（動画を選ぶとここに詳細が出ます）")
        self.detail_title.setWordWrap(True)
        f = QFont()
        f.setBold(True)
        f.setPointSize(13)
        self.detail_title.setFont(f)
        lay.addWidget(self.detail_title)

        row = QHBoxLayout()
        self.detail_channel = QLabel("")
        self.detail_channel.setWordWrap(True)
        cf = QFont()
        cf.setBold(True)
        cf.setPointSize(11)
        self.detail_channel.setFont(cf)
        self.subscribe_btn = QPushButton("チャンネル登録")
        self.like_btn = QPushButton("高評価")
        self.subscribe_btn.clicked.connect(self.host.on_subscribe_clicked)
        self.like_btn.clicked.connect(self.host.on_like_clicked)
        row.addWidget(self.detail_channel, 1)
        row.addWidget(self.subscribe_btn)
        row.addWidget(self.like_btn)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.watch_later_btn = QPushButton("あとで見る")
        self.watch_later_btn.clicked.connect(
            lambda: self.host.toggle_watch_later(self.host.current_entry))
        self.add_playlist_btn = QPushButton("再生リストに追加")
        self.add_playlist_btn.clicked.connect(
            lambda: self.host.show_playlist_picker(self.host.current_entry))
        row2.addWidget(self.watch_later_btn)
        row2.addWidget(self.add_playlist_btn)
        row2.addStretch(1)
        lay.addLayout(row2)

        # 説明は冒頭プレビュー＋「もっと見る」で全文（公式の形）。
        # 短い説明はそのまま全文を出す。全文は内部スクロールする
        # ボックスではなく、内容の高さまで伸びる欄に入れ、
        # タブ全体のスクロールで読む（二重スクロール回避）。
        self._detail_description = ""
        self.detail_desc = QTextBrowser()
        self.detail_desc.setOpenExternalLinks(False)
        self.detail_desc.setFrameShape(QFrame.NoFrame)
        self.detail_desc.setStyleSheet(
            "QTextBrowser{background:transparent;border:none;}")
        self.detail_desc.setVerticalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.detail_desc.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.detail_desc.document().setDocumentMargin(0)
        self.detail_desc.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Fixed)
        # 内容の高さに欄を合わせ、スクロールはタブ側だけにする
        self.detail_desc.document().documentLayout() \
            .documentSizeChanged.connect(self._resize_desc)
        # URLはブラウザ、seek:秒 は再生位置へ（_on_desc_anchor）
        self.detail_desc.anchorClicked.connect(self._on_desc_anchor)
        lay.addWidget(self.detail_desc)
        self.desc_toggle = QPushButton("もっと見る")
        self.desc_toggle.setCheckable(True)
        self.desc_toggle.setVisible(False)
        self.desc_toggle.toggled.connect(self._toggle_desc)
        toggle_row = QHBoxLayout()
        toggle_row.addWidget(self.desc_toggle)
        toggle_row.addStretch(1)
        lay.addLayout(toggle_row)

        self.chapter_heading = QLabel("チャプター")
        hf = QFont()
        hf.setBold(True)
        self.chapter_heading.setFont(hf)
        self.chapter_heading.setVisible(False)
        lay.addWidget(self.chapter_heading)
        self.chapter_list = QListWidget()
        self.chapter_list.setWordWrap(True)
        self.chapter_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chapter_list.itemClicked.connect(self.host.on_chapter_clicked)
        self.chapter_list.setVisible(False)
        lay.addWidget(self.chapter_list)

        self.comment_heading = QLabel("コメント")
        self.comment_heading.setFont(hf)
        lay.addWidget(self.comment_heading)
        self.comment_status = QLabel("（動画を選ぶとコメントが出ます）")
        self.comment_status.setWordWrap(True)
        lay.addWidget(self.comment_status)
        self.comment_list = QListWidget()
        self.comment_list.setWordWrap(True)
        self.comment_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        # 名前・本文・メタを色分けして描く（CommentItemDelegate）。
        # 幅が変わったら行の高さを取り直す。リンクと「もっと読む」
        # のクリックはデリゲート側で受ける
        self.comment_delegate = CommentItemDelegate(
            lambda: self.host.settings.get("theme", "dark") != "light",
            self._on_desc_anchor, self.comment_list)
        self.comment_list.setItemDelegate(self.comment_delegate)
        self.comment_list.setResizeMode(QListView.Adjust)
        self.comment_list.setMouseTracking(True)
        # 説明が折りたたみの間はタブの残り高さをコメントへ回し、
        # 説明を展開したらタブ側スクロールで下へ送って読む。
        # 最小高さは縦1080でも全体が収まる程度に抑える。
        self.comment_list.setMinimumHeight(320)
        lay.addWidget(self.comment_list, 1)
        self.comment_more_btn = QPushButton("コメントをさらに読み込む")
        self.comment_more_btn.setVisible(False)
        self.comment_more_btn.clicked.connect(self.host.load_more_comments)
        lay.addWidget(self.comment_more_btn)
        scroll.setWidget(page)
        return scroll

    def _resize_desc(self, size=None):
        """説明欄の高さを文書の内容に合わせる（内部スクロールなし）。"""
        if size is None:
            size = self.detail_desc.document().size()
        height = math.ceil(size.height()) \
            + 2 * self.detail_desc.frameWidth()
        if height > 0 and height != self.detail_desc.height():
            self.detail_desc.setFixedHeight(height)

    def _toggle_desc(self, shown):
        self.refresh_description()

    def _on_desc_anchor(self, url):
        text = url.toString() if hasattr(url, "toString") else str(url)
        if text.startswith("seek:"):
            try:
                self.host._seek_to(float(text[5:]))
            except ValueError:
                pass
        elif text.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(text))

    def refresh_description(self):
        """説明プレビュー/全文を現在のテーマで描き直す。"""
        dark = self.host.settings.get("theme", "dark") != "light"
        shown = self.desc_toggle.isChecked()
        page, truncated = yt_core.description_display(
            self._detail_description, expanded=shown, dark=dark)
        if not truncated and shown:
            # 短い説明ではトグル自体を出さない。toggled の再入を
            # 避けるためシグナルを止めて戻す
            self.desc_toggle.blockSignals(True)
            self.desc_toggle.setChecked(False)
            self.desc_toggle.blockSignals(False)
            shown = False
        self.detail_desc.setHtml(page)
        self._resize_desc()
        self.desc_toggle.setVisible(truncated)
        self.desc_toggle.setText("閉じる" if shown else "もっと見る")

    def show_detail(self, info):
        self.detail_title.setText(info.get("title") or "")
        self.detail_channel.setText(
            info.get("channel") or info.get("uploader") or "")
        self._detail_description = info.get("description") or ""
        self.desc_toggle.blockSignals(True)
        self.desc_toggle.setChecked(False)
        self.desc_toggle.blockSignals(False)
        self.refresh_description()
        self.chapter_list.clear()
        chapters = yt_core.chapters_from_info(info)
        for ch in chapters:
            item = QListWidgetItem(
                f"{yt_core.format_time(ch.start)}  {ch.title}")
            item.setData(Qt.UserRole, ch.start)
            self.chapter_list.addItem(item)
        # チャプターが無い動画では見出しごと隠して場所を空ける。
        # あるときは内容の高さに合わせ、上限を超えた分だけ
        # 欄内スクロールにする
        has_chapters = bool(chapters)
        self.chapter_heading.setVisible(has_chapters)
        self.chapter_list.setVisible(has_chapters)
        if has_chapters:
            total = sum(self.chapter_list.sizeHintForRow(row)
                        for row in range(self.chapter_list.count()))
            total += 2 * self.chapter_list.frameWidth()
            self.chapter_list.setFixedHeight(
                yt_core.capped_list_height(total, cap=210))
        self.detail_scroll.verticalScrollBar().setValue(0)

    # ---- 検索
    def _build_search(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        # 検索入力欄はタブ群の上の常設検索バーへ移した。
        # チェックボックスは検索結果の頭に置く（検索窓の横ではない）
        self.include_shorts_chk = QCheckBox("Shortsを含める")
        self.include_shorts_chk.setChecked(
            bool(self.host.settings.get("search_include_shorts")))
        self.include_shorts_chk.toggled.connect(self.host.on_include_shorts_toggled)
        lay.addWidget(self.include_shorts_chk)
        self.search_status = QLabel("")
        lay.addWidget(self.search_status)
        self.search_list = QListWidget()
        self.host.style_video_list(self.search_list)
        self.search_list.itemClicked.connect(
            lambda item: self.host.play_list_item(self.search_list, item))
        self.host.attach_video_menu(self.search_list)
        lay.addWidget(self.search_list, 1)
        return page

    # ---- マイページ
    def _build_mypage(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        # ログイン状態は最上部に固定
        self.login_state = QLabel("未ログイン")
        f = QFont()
        f.setBold(True)
        self.login_state.setFont(f)
        self.login_state.setWordWrap(True)
        lay.addWidget(self.login_state)
        self.login_btn = QPushButton("ログイン")
        self.login_btn.clicked.connect(self.host.on_login_clicked)
        lay.addWidget(self.login_btn)
        self.logout_btn = QPushButton("連携解除（Cookieを削除）")
        self.logout_btn.clicked.connect(self.host.on_logout_clicked)
        self.logout_btn.setVisible(False)
        lay.addWidget(self.logout_btn)

        switch = QHBoxLayout()
        self.my_buttons = {}
        for key, label in (("history", "履歴"), ("lists", "リスト"),
                           ("channels", "登録")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, k=key: self._my_switch(k))
            self.my_buttons[key] = btn
            switch.addWidget(btn)
        lay.addLayout(switch)

        # 履歴
        self.history_page = QWidget()
        h_lay = QVBoxLayout(self.history_page)
        h_lay.setContentsMargins(0, 0, 0, 0)
        self.history_list = QListWidget()
        self.host.style_video_list(self.history_list)
        self.history_list.itemClicked.connect(
            lambda item: self.host.play_list_item(
                self.history_list, item, resume=True))
        self.host.attach_video_menu(self.history_list)
        h_lay.addWidget(self.history_list)
        lay.addWidget(self.history_page, 1)

        # リスト（あとで見る／高評価／自分の再生リスト）
        self.lists_page = QWidget()
        l_lay = QVBoxLayout(self.lists_page)
        l_lay.setContentsMargins(0, 0, 0, 0)
        self.lists_status = QLabel("")
        self.lists_status.setWordWrap(True)
        l_lay.addWidget(self.lists_status)
        self.playlists_list = QListWidget()
        self.playlists_list.setWordWrap(True)
        self.playlists_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff)
        self.playlists_list.setMaximumHeight(160)
        self.playlists_list.itemClicked.connect(
            lambda item: self.host.load_playlist_videos(
                item.data(Qt.UserRole)))
        self.host.attach_playlist_menu(self.playlists_list)
        l_lay.addWidget(self.playlists_list)
        pl_btn_row = QHBoxLayout()
        self.new_playlist_btn = QPushButton("再生リストを新規作成")
        self.new_playlist_btn.clicked.connect(
            lambda: self.host.show_create_playlist_dialog())
        pl_btn_row.addWidget(self.new_playlist_btn, 1)
        self.edit_playlist_btn = QPushButton("選択中を編集")
        self.edit_playlist_btn.clicked.connect(
            self.host.edit_selected_playlist)
        pl_btn_row.addWidget(self.edit_playlist_btn)
        self.delete_playlist_btn = QPushButton("選択中を削除")
        self.delete_playlist_btn.clicked.connect(
            self.host.delete_selected_playlist)
        pl_btn_row.addWidget(self.delete_playlist_btn)
        l_lay.addLayout(pl_btn_row)
        self.playlist_videos_label = QLabel("")
        l_lay.addWidget(self.playlist_videos_label)
        self.playlist_videos_list = QListWidget()
        self.host.style_video_list(self.playlist_videos_list)
        self.playlist_videos_list.itemClicked.connect(
            lambda item: self.host.play_list_item(
                self.playlist_videos_list, item, origin="playlist"))
        self.host.attach_video_menu(self.playlist_videos_list)
        l_lay.addWidget(self.playlist_videos_list, 1)
        lay.addWidget(self.lists_page, 1)

        # 登録（手元登録チャンネル＋RSS新着）
        self.channels_page = QWidget()
        c_lay = QVBoxLayout(self.channels_page)
        c_lay.setContentsMargins(0, 0, 0, 0)
        self.official_feed_btn = QPushButton(
            "公式の登録チャンネル新着を表示（ログイン時）")
        self.official_feed_btn.clicked.connect(
            self.host.load_subscriptions_feed)
        c_lay.addWidget(self.official_feed_btn)
        c_lay.addWidget(QLabel("手元登録チャンネル（未ログイン用）"))
        add_row = QHBoxLayout()
        self.channel_input = QLineEdit()
        self.channel_input.setPlaceholderText("チャンネルID（UC…）またはURL")
        self.channel_input.returnPressed.connect(self.host.on_add_channel)
        add_btn = QPushButton("登録")
        add_btn.clicked.connect(self.host.on_add_channel)
        add_row.addWidget(self.channel_input, 1)
        add_row.addWidget(add_btn)
        c_lay.addLayout(add_row)
        self.channel_list = QListWidget()
        self.channel_list.setWordWrap(True)
        self.channel_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.channel_list.setMaximumHeight(110)
        self.channel_list.itemClicked.connect(self.host.on_channel_clicked)
        c_lay.addWidget(self.channel_list)
        del_btn = QPushButton("選択中のチャンネルを削除")
        del_btn.clicked.connect(self.host.on_remove_channel)
        c_lay.addWidget(del_btn)
        self.feed_label = QLabel("新着")
        c_lay.addWidget(self.feed_label)
        self.feed_list = QListWidget()
        self.host.style_video_list(self.feed_list)
        self.feed_list.itemClicked.connect(
            lambda item: self.host.play_list_item(self.feed_list, item))
        self.host.attach_video_menu(self.feed_list)
        c_lay.addWidget(self.feed_list, 1)
        lay.addWidget(self.channels_page, 1)

        self._my_switch("history")
        return page

    def _my_switch(self, key):
        for k, btn in self.my_buttons.items():
            btn.setChecked(k == key)
        self.history_page.setVisible(key == "history")
        self.lists_page.setVisible(key == "lists")
        self.channels_page.setVisible(key == "channels")
        if key == "lists":
            self.host.load_my_playlists()
        elif key == "channels" and self.host.logged_in:
            self.host.load_subscriptions_feed()


    # ---- Musicモード
    def _music_list(self):
        lst = QListWidget()
        self.host.style_video_list(lst)
        lst.itemClicked.connect(
            lambda item, lw=lst: self.host.on_music_item_clicked(lw, item))
        return lst

    def _build_music(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self.music_tabs = QTabWidget()
        self.music_tabs.addTab(self._build_music_home(), "ホーム")
        self.music_tabs.addTab(self._build_music_now(), "再生中")
        self.music_tabs.addTab(self._build_music_search(), "検索")
        self.music_tabs.addTab(self._build_music_library(), "ライブラリ")
        self.music_tabs.currentChanged.connect(
            self.host.on_music_tab_changed)
        self.music_stack = QStackedWidget()
        self.music_stack.addWidget(self.music_tabs)
        self.music_stack.addWidget(self._build_music_collection())
        lay.addWidget(self.music_stack, 1)
        self._lyrics_follow_until = 0.0
        self._lyrics_programmatic = False
        self._lyrics_current_row = -1
        self._lyrics_timed = False
        return page

    def _build_music_home(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        row = QHBoxLayout()
        self.music_home_status = QLabel("Musicホームは未取得です。")
        self.music_home_status.setWordWrap(True)
        reload_btn = QPushButton("再読み込み")
        reload_btn.clicked.connect(lambda: self.host.load_music_home())
        row.addWidget(self.music_home_status, 1)
        row.addWidget(reload_btn)
        lay.addLayout(row)
        self.music_home_list = self._music_list()
        # 末尾近くまでスクロールしたら続きを自動取得する
        self.music_home_list.verticalScrollBar().valueChanged.connect(
            lambda value: self.host.on_music_home_scrolled(value))
        lay.addWidget(self.music_home_list, 1)
        # 続きがあるときだけ出す（自動取得が効かない短いリストや
        # 失敗後の再試行用）
        self.music_home_more_btn = QPushButton("もっと見る（続きを読み込む）")
        self.music_home_more_btn.setVisible(False)
        self.music_home_more_btn.clicked.connect(
            lambda: self.host.load_more_music_home())
        lay.addWidget(self.music_home_more_btn)
        return page

    def _build_music_now(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        self.music_now_title = QLabel("再生中の曲はありません。")
        self.music_now_title.setWordWrap(True)
        f = QFont()
        f.setBold(True)
        self.music_now_title.setFont(f)
        lay.addWidget(self.music_now_title)
        switch = QHBoxLayout()
        self.music_queue_btn = QPushButton("キュー")
        self.music_lyrics_btn = QPushButton("歌詞")
        for btn in (self.music_queue_btn, self.music_lyrics_btn):
            btn.setCheckable(True)
            switch.addWidget(btn)
        self.music_queue_btn.setChecked(True)
        self.music_queue_btn.clicked.connect(
            lambda: self._music_now_switch(False))
        self.music_lyrics_btn.clicked.connect(
            lambda: self._music_now_switch(True))
        lay.addLayout(switch)

        # キュー（シャッフル／リピートはリストの一番上）
        queue_page = QWidget()
        q_lay = QVBoxLayout(queue_page)
        q_lay.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.shuffle_btn = QPushButton("シャッフル")
        self.shuffle_btn.setCheckable(True)
        self.shuffle_btn.setToolTip("シャッフル再生（オン / オフ）")
        self.shuffle_btn.toggled.connect(self.host.set_shuffle)
        self.repeat_btn = QPushButton("リピート: オフ")
        self.repeat_btn.setToolTip(
            "リピート（オフ → 全体 → 1曲）。操作バーのリピートと同じ状態です")
        self.repeat_btn.clicked.connect(self.host.cycle_repeat)
        prev_btn = QPushButton("⏮ 前へ")
        prev_btn.setToolTip("キューの前へ")
        prev_btn.clicked.connect(lambda: self.host.play_queue_step(-1))
        next_btn = QPushButton("次へ ⏭")
        next_btn.setToolTip("キューの次へ")
        next_btn.clicked.connect(lambda: self.host.play_queue_step(1))
        for btn in (self.shuffle_btn, self.repeat_btn, prev_btn, next_btn):
            btn.setCursor(Qt.PointingHandCursor)
            controls.addWidget(btn)
        q_lay.addLayout(controls)
        self.queue_status = QLabel("キューは空です。")
        self.queue_status.setWordWrap(True)
        q_lay.addWidget(self.queue_status)
        self.queue_list = QListWidget()
        self.host.style_video_list(self.queue_list)
        self.queue_list.itemClicked.connect(self.host.on_queue_clicked)
        q_lay.addWidget(self.queue_list, 1)

        # 歌詞
        lyrics_page = QWidget()
        l_lay = QVBoxLayout(lyrics_page)
        l_lay.setContentsMargins(0, 0, 0, 0)
        self.lyrics_status = QLabel("曲を再生すると歌詞を表示します。")
        self.lyrics_status.setWordWrap(True)
        l_lay.addWidget(self.lyrics_status)
        self.lyrics_list = QListWidget()
        self.lyrics_list.setWordWrap(True)
        self.lyrics_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lyrics_list.setVerticalScrollMode(
            QAbstractItemView.ScrollPerPixel)
        self.lyrics_list.setAutoScroll(False)
        self.lyrics_list.itemClicked.connect(self.host.on_lyric_clicked)
        self.lyrics_list.verticalScrollBar().valueChanged.connect(
            self._on_lyrics_scrolled)
        l_lay.addWidget(self.lyrics_list, 1)

        self.music_now_stack = QStackedWidget()
        self.music_now_stack.addWidget(queue_page)
        self.music_now_stack.addWidget(lyrics_page)
        lay.addWidget(self.music_now_stack, 1)
        return page

    def _music_now_switch(self, lyrics):
        self.music_queue_btn.setChecked(not lyrics)
        self.music_lyrics_btn.setChecked(lyrics)
        self.music_now_stack.setCurrentIndex(1 if lyrics else 0)

    def _on_lyrics_scrolled(self, _value):
        # 手動スクロール中は自動追従を止め、5秒後に再開する
        if not self._lyrics_programmatic:
            self._lyrics_follow_until = time.monotonic() + 5.0

    def set_lyrics(self, lyrics):
        """歌詞表示を差し替える。lyrics=Noneは「ありません」。"""
        self._lyrics_programmatic = True
        try:
            self.lyrics_list.clear()
            self._lyrics_current_row = -1
            self._lyrics_follow_until = 0.0
            self._lyrics_timed = bool(lyrics and lyrics.get("timed"))
            if not lyrics:
                self.lyrics_status.setText(
                    "この曲の歌詞は取得できませんでした。")
                return
            source = lyrics.get("source") or ""
            kind = "同期歌詞" if lyrics["timed"] else "歌詞"
            self.lyrics_status.setText(
                kind + (f"（{source}）" if source else ""))
            for line in lyrics["lines"]:
                text = line["text"] or "♪"
                if lyrics["timed"]:
                    text = f"{yt_core.format_time(line['start'])}  {text}"
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, line.get("start"))
                self.lyrics_list.addItem(item)
        finally:
            self._lyrics_programmatic = False

    def set_lyric_current_row(self, index):
        if not self._lyrics_timed or index is None or index < 0:
            return
        if index >= self.lyrics_list.count():
            return
        changed = index != self._lyrics_current_row
        follow = time.monotonic() >= self._lyrics_follow_until
        if not changed and not follow:
            return
        self._lyrics_programmatic = True
        try:
            if changed:
                self.lyrics_list.setCurrentRow(index)
                self._lyrics_current_row = index
            if follow:
                item = self.lyrics_list.item(index)
                if item is not None:
                    self.lyrics_list.scrollToItem(
                        item, QAbstractItemView.PositionAtCenter)
        finally:
            self._lyrics_programmatic = False

    def _build_music_search(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        # 検索入力欄はタブ群の上の常設検索バーへ移した。
        # 種別切り替えは検索結果の頭に残す。
        row = QHBoxLayout()
        row.addWidget(QLabel("種別"))
        self.music_search_filter = QComboBox()
        for key, label in (("all", "すべて"), ("songs", "曲"),
                           ("albums", "アルバム"),
                           ("artists", "アーティスト"),
                           ("playlists", "プレイリスト"),
                           ("videos", "動画")):
            self.music_search_filter.addItem(label, key)
        self.music_search_filter.setToolTip(
            "検索する種別（変えたら上の検索バーで再検索）")
        row.addWidget(self.music_search_filter, 1)
        lay.addLayout(row)
        self.music_search_status = QLabel("")
        self.music_search_status.setWordWrap(True)
        lay.addWidget(self.music_search_status)
        self.music_search_list = self._music_list()
        lay.addWidget(self.music_search_list, 1)
        return page

    def _build_music_library(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        switch = QHBoxLayout()
        self.music_library_buttons = {}
        for key, label in (("liked", "高評価"), ("albums", "アルバム"),
                           ("artists", "アーティスト"),
                           ("playlists", "プレイリスト"),
                           ("history", "履歴")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(
                lambda _=False, k=key: self.host.load_music_library(k))
            self.music_library_buttons[key] = btn
            switch.addWidget(btn)
        lay.addLayout(switch)
        self.music_library_status = QLabel(
            "ライブラリを取得します…")
        self.music_library_status.setWordWrap(True)
        lay.addWidget(self.music_library_status)
        self.music_library_list = self._music_list()
        lay.addWidget(self.music_library_list, 1)
        return page

    def _build_music_collection(self):
        """アルバム／アーティスト／プレイリストの中身ページ。"""
        page = QWidget()
        lay = QVBoxLayout(page)
        row = QHBoxLayout()
        back_btn = QPushButton("戻る")
        back_btn.clicked.connect(self.host.close_music_collection)
        self.collection_title = QLabel("")
        self.collection_title.setWordWrap(True)
        f = QFont()
        f.setBold(True)
        self.collection_title.setFont(f)
        row.addWidget(back_btn)
        row.addWidget(self.collection_title, 1)
        lay.addLayout(row)
        self.collection_subtitle = QLabel("")
        self.collection_subtitle.setWordWrap(True)
        lay.addWidget(self.collection_subtitle)
        controls = QHBoxLayout()
        play_all_btn = QPushButton("▶ すべて再生")
        play_all_btn.clicked.connect(
            lambda: self.host.play_collection(shuffle=False))
        shuffle_btn = QPushButton("シャッフル再生")
        shuffle_btn.clicked.connect(
            lambda: self.host.play_collection(shuffle=True))
        controls.addWidget(play_all_btn)
        controls.addWidget(shuffle_btn)
        controls.addStretch(1)
        lay.addLayout(controls)
        self.collection_status = QLabel("")
        self.collection_status.setWordWrap(True)
        lay.addWidget(self.collection_status)
        self.collection_list = self._music_list()
        lay.addWidget(self.collection_list, 1)
        return page

    def show_music_collection(self, title, subtitle=""):
        self.collection_title.setText(title or "")
        self.collection_subtitle.setText(subtitle or "")
        self.music_stack.setCurrentIndex(1)

    def hide_music_collection(self):
        self.music_stack.setCurrentIndex(0)


# ------------------------------------------------------------------ 設定画面

class SettingsDialog(QDialog):
    """設定: 基本・再生・字幕/歌詞・アプリ情報（nico-playerの設定画面に寄せた形）。

    タブ内はスクロールできる箱に入れ、項目は用途ごとのグループ枠にまとめる。
    選択肢の少ない項目はプルダウンではなくトグルボタンの選択式にする
    （保存値は従来と同じで、設定JSONの形式は変えない）。
    """

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("設定")
        self.setMinimumWidth(440)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.tabs.addTab(self._make_tab(self._basic), "基本")
        self.tabs.addTab(self._make_tab(self._playback), "再生")
        self.tabs.addTab(self._make_tab(self._subtitles), "字幕・歌詞")
        self.tabs.addTab(self._make_tab(self._info), "アプリ情報")
        close_row = QHBoxLayout()
        close_row.setContentsMargins(12, 8, 12, 12)
        close_row.addStretch(1)
        close_btn = QPushButton("閉じる")
        close_btn.setFixedHeight(28)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        outer.addLayout(close_row)
        # 一番背の高いタブ（再生）がなるべく収まる高さで開く
        # （画面に収まらない分はタブ内スクロール）
        try:
            screen = self.screen() or QApplication.primaryScreen()
            limit = 800
            if screen is not None:
                limit = max(420, screen.availableGeometry().height() - 120)
            self.resize(476, min(720, limit))
        except Exception:
            self.resize(476, 640)

    # --- 共通部品（nico-playerの設定画面の作法） ---

    def _make_tab(self, build):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        scroll.setWidget(page)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        build(lay)
        lay.addStretch(1)
        return scroll

    @staticmethod
    def _group(lay, title):
        box = QGroupBox(title)
        box_lay = QVBoxLayout(box)
        box_lay.setSpacing(6)
        lay.addWidget(box)
        return box_lay

    @staticmethod
    def _note(text):
        note = QLabel(text)
        note.setWordWrap(True)
        note.setStyleSheet("color: #888888; font-size: 11px;")
        return note

    def _choice_buttons(self, key, on_change, tooltips=None):
        """選択肢をトグルボタン列にする。現在値は設定から読み、押すと即保存。"""
        current = yt_core.setting_choice_value(
            key, self.host.settings.get(key))
        group = QButtonGroup(self)
        group.setExclusive(True)
        row = QHBoxLayout()
        row.setSpacing(6)
        buttons = {}
        for label, value in yt_core.SETTING_CHOICES[key]:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(28)
            if tooltips and value in tooltips:
                btn.setToolTip(tooltips[value])
            btn.setChecked(value == current)
            btn.clicked.connect(
                lambda _checked=False, v=value: on_change(v))
            group.addButton(btn)
            buttons[value] = btn
            row.addWidget(btn, 1)
        return row, buttons

    def _setting_choice(self, lay, label, key, tooltips=None):
        lay.addWidget(QLabel(label))
        row, _buttons = self._choice_buttons(
            key,
            lambda v, k=key: self.host.update_setting(k, v),
            tooltips=tooltips)
        lay.addLayout(row)

    # --- 基本 ---

    def _basic(self, lay):
        acc_lay = self._group(lay, "アカウント")
        self.account_label = QLabel(self.host.login_summary_text())
        self.account_label.setWordWrap(True)
        self.account_label.setStyleSheet(
            "font-weight: bold; font-size: 14px;")
        acc_lay.addWidget(self.account_label)
        login_btn = QPushButton("ログイン切り替え（別ウィンドウでログイン）")
        login_btn.setCursor(Qt.PointingHandCursor)
        login_btn.setToolTip(
            "公式のログイン画面を別ウィンドウで開きます。\n"
            "ログインすると、ホームのおすすめや登録チャンネル、"
            "高評価・あとで見るなどの連携が使えるようになります。")
        login_btn.clicked.connect(self.host.on_login_clicked)
        acc_lay.addWidget(login_btn)
        # ブランドアカウント選択は複数チャンネルのときだけ出す。
        # 単一チャンネルでは欄ごと作らない（既定のまま）。
        brand_choices = self.host.brand_account_choices()
        if len(brand_choices) >= 2:
            acc_lay.addWidget(QLabel(
                "使用するチャンネル（ブランドアカウント）:"))
            self.brand_combo = QComboBox()
            self.brand_combo.setCursor(Qt.PointingHandCursor)
            self.brand_combo.setToolTip(
                "ホーム・登録・リスト・高評価などの書き込み・"
                "Music・ライブチャット投稿に使うチャンネルです。\n"
                "ログイン自体と再生取得は共通で、選択は保存されます。")
            current_brand_id = self.host._brand_account_id()
            current_index = 0
            for index, choice in enumerate(brand_choices):
                label = choice.get("name") or "チャンネル"
                if choice.get("handle"):
                    label += f"（{choice['handle']}）"
                if not choice.get("brand_account_id"):
                    label += "（既定）"
                self.brand_combo.addItem(
                    label, choice.get("brand_account_id") or "")
                if (choice.get("brand_account_id") or "") \
                        == current_brand_id:
                    current_index = index
            self.brand_combo.setCurrentIndex(current_index)
            self.brand_combo.currentIndexChanged.connect(
                self._on_brand_changed)
            acc_lay.addWidget(self.brand_combo)
            acc_lay.addWidget(self._note(
                "切り替えるとホーム・リスト・Music・ライブチャットを"
                "新しいチャンネルで取り直します。Premium判定と"
                "再生取得はGoogleアカウント共通です。"))
        logout_btn = QPushButton("連携解除（Cookieファイルを削除）")
        logout_btn.setCursor(Qt.PointingHandCursor)
        logout_btn.clicked.connect(self.host.on_logout_clicked)
        acc_lay.addWidget(logout_btn)
        delete_profile_btn = QPushButton("ログイン用プロファイルも削除する")
        delete_profile_btn.setCursor(Qt.PointingHandCursor)
        delete_profile_btn.clicked.connect(
            self.host.on_delete_profile_clicked)
        acc_lay.addWidget(delete_profile_btn)
        acc_lay.addWidget(self._note(
            "Cookieとプロファイルは data/ フォルダに保存されます。"
            "ログイン状態そのものなので、他人へ渡さないでください。"))

        win_lay = self._group(lay, "ウィンドウ")
        self.ontop_chk = QCheckBox("常に最前面に固定する")
        self.ontop_chk.setToolTip(
            "ほかのソフトを使っているときも、このウィンドウ"
            "（分離したパネルを含む）を最前面に表示します。")
        self.ontop_chk.setChecked(
            bool(self.host.settings.get("always_on_top")))
        self.ontop_chk.toggled.connect(self.host.set_always_on_top)
        win_lay.addWidget(self.ontop_chk)

        theme_lay = self._group(lay, "テーマ")
        self.theme_state_lbl = QLabel()
        theme_lay.addWidget(self.theme_state_lbl)
        row, buttons = self._choice_buttons("theme", self._on_theme)
        self.light_btn = buttons["light"]
        self.dark_btn = buttons["dark"]
        theme_lay.addLayout(row)
        self._update_theme_label(
            yt_core.setting_choice_value(
                "theme", self.host.settings.get("theme")))

        log_lay = self._group(lay, "ログ（切り分け用）")
        self.verbose_log_chk = QCheckBox(
            "詳細ログをコンソールに出す（切り分け用）")
        self.verbose_log_chk.setToolTip(
            "再生が止まるときなどの原因を調べるためのログです。\n"
            "チェックすると、選択形式・タイミング・mpv/SABRの診断ログを"
            "コンソールに出します。ふだんはオフのままで構いません。")
        self.verbose_log_chk.setChecked(
            bool(self.host.settings.get("verbose_log", False)))
        self.verbose_log_chk.toggled.connect(self.host.set_verbose_log)
        log_lay.addWidget(self.verbose_log_chk)
        log_lay.addWidget(self._note(
            "既定はOFFで、エラーと最小限の状態だけ出ます。"
            "ONにすると選択形式・タイミング・mpv/SABRの診断ログが"
            "出ます（署名付きURL・Cookie値・トークンは伏せます）。"
            "環境変数 YT_PLAYER_VERBOSE_LOG=1 でも有効化でき、"
            "そちらが設定より優先されます。"))

    def _on_brand_changed(self, index):
        brand_id = self.brand_combo.itemData(index) or ""
        if self.host.set_brand_account(brand_id):
            self.account_label.setText(
                self.host.login_summary_text())
        else:
            # 切り替えられなかった場合は表示を現在の選択へ戻す
            current = self.host._brand_account_id()
            for i in range(self.brand_combo.count()):
                if (self.brand_combo.itemData(i) or "") == current:
                    self.brand_combo.blockSignals(True)
                    self.brand_combo.setCurrentIndex(i)
                    self.brand_combo.blockSignals(False)
                    break

    def _on_theme(self, theme):
        self._update_theme_label(theme)
        self.host.set_theme(theme)

    def _update_theme_label(self, theme):
        self.theme_state_lbl.setText(
            "現在: ダーク" if theme == "dark" else "現在: ライト")

    # --- 再生 ---

    def _playback(self, lay):
        quality_lay = self._group(lay, "画質・コーデック")
        self._setting_choice(quality_lay, "画質上限:", "quality_cap")
        self._setting_choice(
            quality_lay, "コーデック優先:", "codec_pref",
            tooltips={
                "vp9": "VP9を優先し、無ければH.264へ落とします（推奨）",
                "avc": "H.264を優先します（互換性重視）",
                "av1": "AV1を優先します（デコード負荷は高め）",
            })
        self._setting_choice(quality_lay, "Premium判定:", "premium_override")
        quality_lay.addWidget(self._note(
            "非Premiumのときだけ広告待ち回避を有効にします。"
            "Premium時は付けるとPremium画質が消えるため付けません。"))

        relay_lay = self._group(lay, "帯域制限対策")
        self.sabr_chk = QCheckBox("SABR中継を使う（要取得）")
        self.sabr_chk.setChecked(
            bool(self.host.settings.get("sabr_enabled", True)))
        self.sabr_chk.toggled.connect(
            lambda v: self.host.update_setting("sabr_enabled", v))
        relay_lay.addWidget(self.sabr_chk)
        relay_lay.addWidget(self._note(
            "ログイン済みのときだけ有効です（exe版は依存同梱済み、"
            "ソース実行では tools/fetch_sabr_relay.py で取得が必要）。"
            "通常動画・Shortsは公式プレイヤーと同じSABR経路で受け、"
            "失敗時は従来経路へ自動で戻ります。ライブは従来経路のままです。"))
        self.pot_chk = QCheckBox("PO Token providerを使う（要取得）")
        self.pot_chk.setChecked(
            bool(self.host.settings.get("pot_enabled", False)))
        self.pot_chk.toggled.connect(
            lambda v: self.host.update_setting("pot_enabled", v))
        relay_lay.addWidget(self.pot_chk)
        relay_lay.addWidget(self._note(
            "exe版には同梱していません（既定OFFで、SABR中継が本命の"
            "ため）。ソース実行で tools/fetch_pot_provider.py により"
            "生成スクリプトを取得済みのときだけ有効です。有効時は"
            "取得クライアントが mweb に切り替わり、失敗時は従来経路へ"
            "自動で戻ります。"))

        action_lay = self._group(lay, "再生・検索")
        self.loop_chk = QCheckBox("Shortsを自動ループする")
        self.loop_chk.setChecked(bool(self.host.settings.get("shorts_loop")))
        self.loop_chk.toggled.connect(
            lambda v: self.host.update_setting("shorts_loop", v))
        action_lay.addWidget(self.loop_chk)
        self._setting_choice(
            action_lay, "連続再生（終わったらリストの次へ進む）:",
            "continuous_mode",
            tooltips={
                "auto": "再生リスト／Musicキューから再生したときだけ"
                        "次へ進み、おすすめ・検索・履歴等は1本で止まります",
                "always": "どのリストからでも次へ進みます",
                "never": "1本見終わったところで止まります",
            })
        action_lay.addWidget(self._note(
            "手動の次へ／前へはどれでも使えます。リピート1曲と"
            "Shortsループは同じ1本の繰り返しなので優先します。"
            "操作バーの連続再生ボタンでも切り替えられます"
            "（自動→常時→なし）。"))
        self.search_shorts_chk = QCheckBox("検索でShortsを含める（既定値）")
        self.search_shorts_chk.setChecked(
            bool(self.host.settings.get("search_include_shorts")))
        self.search_shorts_chk.toggled.connect(
            lambda v: self.host.update_setting("search_include_shorts", v))
        action_lay.addWidget(self.search_shorts_chk)

        sponsor_lay = self._group(lay, "SponsorBlock")
        self.sponsor_chk = QCheckBox("スポンサー区間を自動スキップする")
        self.sponsor_chk.setChecked(
            bool(self.host.settings.get("sponsorblock_enabled", True)))
        self.sponsor_chk.toggled.connect(
            lambda v: self.host.set_sponsorblock_enabled(v))
        sponsor_lay.addWidget(self.sponsor_chk)
        enabled_cats = self.host.settings.get(
            "sponsorblock_categories") or []
        self.sponsor_cat_chks = {}
        for category, label in yt_core.SPONSORBLOCK_CATEGORIES:
            chk = QCheckBox(f"　{label}（{category}）")
            chk.setChecked(category in enabled_cats)
            chk.toggled.connect(
                lambda v, c=category:
                self.host.set_sponsorblock_category(c, v))
            self.sponsor_cat_chks[category] = chk
            sponsor_lay.addWidget(chk)
        sponsor_lay.addWidget(self._note(
            "区間情報の取得のため、動画IDが sponsor.ajay.app へ"
            "送られます。"))

    # --- 字幕・歌詞 ---

    def _subtitles(self, lay):
        sub_lay = self._group(lay, "字幕")
        self.cc_chk = QCheckBox("字幕を表示する（CC）")
        self.cc_chk.setChecked(bool(self.host.settings.get("cc_on", False)))
        # 字幕バーのCCを経由して保存・全画面CC同期まで一本化する
        self.cc_chk.toggled.connect(
            lambda v: self.host.cc_btn.setChecked(bool(v)))
        sub_lay.addWidget(self.cc_chk)
        self._setting_choice(sub_lay, "字幕の優先言語:", "subtitle_lang")
        row = QHBoxLayout()
        row.addWidget(QLabel("字幕フォントサイズ:"))
        row.addStretch(1)
        self.font_spin = QSpinBox()
        self.font_spin.setRange(10, 32)
        self.font_spin.setSuffix(" pt")
        self.font_spin.setFixedWidth(86)
        self.font_spin.setValue(int(self.host.settings.get(
            "subtitle_font_size", 16)))
        self.font_spin.valueChanged.connect(
            self.host.set_subtitle_font_size)
        row.addWidget(self.font_spin)
        sub_lay.addLayout(row)

        lyrics_lay = self._group(lay, "歌詞")
        lyrics_note = QLabel(
            "歌詞はMusicモードの「再生中」タブで表示します"
            "（同期歌詞が取れる曲は自動スクロール）。")
        lyrics_note.setWordWrap(True)
        lyrics_lay.addWidget(lyrics_note)

    # --- アプリ情報 ---

    def _info(self, lay):
        info_lay = self._group(lay, "アプリ情報")
        name_lbl = QLabel(yt_core.APP_NAME)
        name_lbl.setStyleSheet("font-weight: bold; font-size: 13px;")
        info_lay.addWidget(name_lbl)
        info_lay.addWidget(QLabel(
            f"バージョン: {yt_updater.current_version(BASE_DIR)}"))
        desc = QLabel(
            "nico-player風にYouTubeを見るための簡易再生ツールです。"
            "字幕一覧・SponsorBlock・コメント表示・ライブチャット・"
            "Musicモード・動画の保存に対応しています。")
        desc.setWordWrap(True)
        info_lay.addWidget(desc)

        up_lay = self._group(lay, "アップデート")
        self.check_updates_chk = QCheckBox(
            "起動時にアップデートを確認する")
        self.check_updates_chk.setToolTip(
            "起動後に GitHub Releases で新しい版が出ていないか"
            "静かに確認します。")
        self.check_updates_chk.setChecked(bool(self.host.settings.get(
            "check_updates_on_startup", True)))
        self.check_updates_chk.toggled.connect(
            self.host.set_check_updates_on_startup)
        self.check_updates_chk.toggled.connect(
            self._on_check_updates_toggled)
        up_lay.addWidget(self.check_updates_chk)
        self.auto_update_chk = QCheckBox(
            "起動時に自動でアップデートする（exe版のみ）")
        self.auto_update_chk.setToolTip(
            "新しい版が見つかったら、確認なしでダウンロードして"
            "再起動します。土台世代が変わった版は全部入りで更新します。\n"
            "上の「起動時にアップデートを確認する」がオフのときは"
            "働きません。ソース実行では通知だけです。")
        self.auto_update_chk.setChecked(bool(self.host.settings.get(
            "auto_update_on_startup", True)))
        self.auto_update_chk.toggled.connect(
            self.host.set_auto_update_on_startup)
        up_lay.addWidget(self.auto_update_chk)
        self._on_check_updates_toggled(
            self.check_updates_chk.isChecked())
        up_row = QHBoxLayout()
        self.update_check_btn = QPushButton("アップデートを確認")
        self.update_check_btn.setCursor(Qt.PointingHandCursor)
        self.update_check_btn.clicked.connect(
            lambda: self.host.check_for_updates(manual=True))
        up_row.addWidget(self.update_check_btn)
        up_row.addStretch(1)
        up_lay.addLayout(up_row)
        self.update_status_lbl = QLabel(
            self.host.updater.status_text)
        self.update_status_lbl.setWordWrap(True)
        up_lay.addWidget(self.update_status_lbl)
        up_lay.addWidget(self._note(
            "更新しても data/（設定・ログイン・履歴）と downloads/ は"
            "消えません。失敗したときは GitHub のリリースページから"
            "手動で更新できます。"))
        self.host.updater.checking_changed.connect(
            self._set_update_checking)
        self.host.updater.status_changed.connect(
            self.update_status_lbl.setText)
        self._set_update_checking(self.host.updater.checking)

    def _on_check_updates_toggled(self, enabled):
        # 確認自体がオフなら自動更新は働かないので、押せなくして示す
        self.auto_update_chk.setEnabled(bool(enabled))

    def _set_update_checking(self, checking):
        self.update_check_btn.setEnabled(not checking)



# ------------------------------------------------------------------ メイン

class MainWindow(QMainWindow):
    # mpvのlog_handler（別スレッド）からメインスレッドへ403を伝える
    audio_error_403 = Signal(str)
    # 保存ワーカー（別スレッド）から進捗表示をメインスレッドへ伝える
    download_progress = Signal(str)
    # アプリ内アップデートのダウンロード: 進捗 / 準備完了 / 失敗
    update_progress = Signal(int, str)
    update_ready = Signal(object)
    update_failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(yt_core.APP_NAME)
        self.resize(1280, 760)
        self.settings = yt_core.load_settings(SETTINGS_PATH)
        _set_verbose_log(self.settings)
        # アプリ内アップデート（nico-playerと同じ作法。確認の状態は
        # UpdateChecker が持つ）
        self._update_cancel = None
        self._update_progress_dlg = None
        self.updater = UpdateChecker(
            parent=self,
            current_version=yt_updater.current_version(BASE_DIR))
        self.updater.new_version_available.connect(
            self.on_new_version_available)
        self.updater.up_to_date.connect(self.on_up_to_date)
        self.updater.failed.connect(self.on_update_check_failed)
        self.update_progress.connect(self.on_update_progress)
        self.update_ready.connect(self.on_update_ready)
        self.update_failed.connect(self.on_update_failed)
        self.history = yt_core.HistoryStore(HISTORY_PATH)
        self.channels = self._load_channels()
        self.player = None
        self._closing = False
        self.current_info = None
        self.current_entry = None
        self.pending_seek = 0.0
        self.cues = []
        self.subtitle_tracks = []
        # 字幕ON/OFFは前回の状態を復元する（既定OFF）
        self.cc_on = bool(self.settings.get("cc_on", False))
        # 字幕バーの状態（取得中/字幕なし/ありでボタン有効・無効を切替）
        self._subtitle_has_video = False
        self._subtitle_loading = False
        self._subtitle_live_waiting = False
        self._subtitle_load_token = 0
        self._subtitle_candidates = []
        self._subtitle_live_retries = 0
        self._seeking = False
        self._current_target = None
        self._current_audio_url = None
        self._known_duration = 0.0
        self._audio_retry_done = False
        self._audio_candidates = []
        self._audio_candidate_index = 0
        self._audio_retry_pos = 0.0
        self._audio_403_last_switch = 0.0
        # 極低速スロットリング検知時の別フォーマット切替は1再生につき1回だけ
        self._throttle_retry_done = False
        # フォーマット切替（_retry_for_throttle）の実行中フラグ。
        # True の間は on_tick の音声切替や 403 切替を走らせない。
        self._throttle_retrying = False
        # 直前に選ばれた映像・音声の format_id（低速リトライ時の除外用）
        self._current_video_format_id = None
        self._current_audio_format_id = None
        # SABR中継の状態
        self._sabr_relay = None
        self._sabr_active = False
        self._sabr_start_offset = 0.0
        self._sabr_rebased = None
        self._sabr_restarting = False
        self._sabr_prestart = None
        self._sabr_pending_seek = None
        self._fallback_target = None
        self._fallback_audio = None
        self._play_token = 0
        self._waiting_playback = False
        # クリックから再生開始までの計測（[yt-player] timing: ログ用）
        self._play_click_time = None   # play_entry の時刻（monotonic）
        self._play_load_start = None   # _begin_playback の時刻（monotonic）
        self._first_frame_logged = False
        self._last_pos = 0.0
        self._last_pos_time = 0.0
        self._live_behind_state = None  # ライブ遅れ表示のヒステリシス状態
        self._fullscreen = False
        self._was_maximized_before_fs = False
        self._fs_last_mouse_at = 0.0
        self._workers = {}  # worker -> (on_done, on_failed)
        self.thumb_loader = ThumbnailLoader()
        # ログイン状態
        self.cookies = yt_core.load_cookies_file(COOKIES_PATH)
        self.logged_in = yt_core.has_login_cookies(self.cookies)
        self.login_expired = False
        self.account = self._load_account_cache() if self.logged_in else None
        self.watch_later_ids = set()
        self._shown_playlist_id = None  # マイページで中身を表示中のリスト
        self._liked = None
        self._subscribed = None
        self._login_busy = False
        # ⬇ 動画保存の状態（保存中はボタン無効化＋進捗%表示）
        self._downloading = False
        self._url_edited = False  # URL枠を手で編集した直後か
        self._url_sync_force = False  # URL枠から再生した直後は正規URLへ寄せる
        # 字幕欄「字幕なし」の一時表示（数秒で消す。動画ごとに1回だけ）
        self._subtitle_none_shown_key = None
        self._subtitle_status_generation = 0
        self._download_status_before = None
        # SponsorBlock / コメント
        self._sponsor_segments = []
        self._sponsor_skipped = set()
        self._comment_continuation = None
        self._comment_video_id = None
        # ライブチャット
        self._chat_mode = None        # None / "live" / "replay"
        self._chat_video_id = None
        self._chat_generation = 0     # 動画切替で古い応答を捨てる
        self._chat_continuation = None
        self._chat_initial_continuation = None
        self._chat_seek_continuation = None
        self._chat_send_params = None
        self._chat_notice = ""
        self._chat_seen_ids = set()
        self._chat_history = []       # 表示済み＋遅延待ち（offset付き）
        self._chat_pending = []       # まだ表示時刻でない分
        self._chat_poll_inflight = False
        self._chat_replay_inflight = False
        self._chat_replay_exhausted = False
        self._chat_replay_retry_after = 0.0
        self._chat_failures = 0
        self._chat_cooldown_until = 0.0
        self._chat_sending = False
        self._chat_views = []         # トップ／すべての選択肢
        self._chat_view_kind = None   # "top" / "all" / None
        self._chat_banner_events = []  # 固定バナーの追加／解除履歴
        self._chat_poll_timer = QTimer(self)
        self._chat_poll_timer.setSingleShot(True)
        self._chat_poll_timer.timeout.connect(self._poll_live_chat)
        # Musicモード / キュー（連続再生はリスト内だけ）
        self.music_mode = False
        self._music_home_loaded = False
        # Musicホームの続き読み込み状態（モード切替・再読み込み・
        # ログイン状態変化でリセットする）
        self._music_home_entries = []
        self._music_home_continuation = None
        self._music_home_loading = False
        self._music_home_generation = 0  # 古い応答を捨てる世代番号
        self._music_home_last_shelf = None
        self._music_home_retry_after = 0.0  # 失敗後の自動再試行待ち
        self._music_library_section = None
        self._collection_entries = []
        self._collection_title = ""
        self._collection_stack = []  # (title, browse_id) 戻る用
        self._collection_browse_id = None
        self.queue_entries = []
        self.queue_index = -1
        # キューの出どころ（連続再生「自動」の判定用）。
        # playlist/music=明示的リスト、browse=おすすめ・検索等
        self.queue_origin = None
        self.queue_shuffle = False
        self.queue_repeat = "off"  # off | all | one
        self._eof_handled = False
        self._current_is_music = False
        self._show_artwork = False
        self._artwork_pixmap = None
        self._artwork_url = None
        self._lyrics = None
        self._lyrics_video_id = None

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        self._root_layout = root
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # 上部: URL貼り付け＋設定
        # URL入力欄と再生ボタンは1つの角丸枠に収める（nico-playerの
        # アドレスバー形）。下の再生/一時停止と同じ三角だと押し間違える
        # ので、URL側は枠付き専用アイコン（url_play）にする。
        # 設定ボタンは枠の外に置く。
        self.top_bar = QWidget()
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.url_bar = QFrame()
        self.url_bar.setObjectName("urlBar")
        self.url_bar.setFixedHeight(30)
        url_lay = QHBoxLayout(self.url_bar)
        url_lay.setContentsMargins(2, 2, 2, 2)
        url_lay.setSpacing(2)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("YouTubeのURLを貼り付け")
        # 左ペインが狭いときはボタンを潰さず、URL欄が先に縮む
        self.url_input.setMinimumWidth(120)
        self.url_input.returnPressed.connect(self.on_url_play)
        self.url_input.textEdited.connect(
            lambda _text: setattr(self, "_url_edited", True))
        self.url_play_btn = QPushButton()
        self.url_play_btn.setToolTip("URLから読み込んで再生（Enterでも再生）")
        self.url_play_btn.setFixedSize(26, 26)
        self.url_play_btn.setIconSize(QSize(18, 18))
        self.url_play_btn.setCursor(Qt.PointingHandCursor)
        self.url_play_btn.clicked.connect(self.on_url_play)
        url_lay.addWidget(self.url_input, 1)
        url_lay.addWidget(self.url_play_btn, 0)
        # ⬇ 動画を保存: nico-playerと同じく上部バー、URL枠の右・
        # 設定（歯車）の左にアイコンだけで置く（保存中は無効化＋%表示）
        self.save_btn = _icon_button(
            "動画を保存（画質上限設定と同じ画質）", 36, 20)
        self.save_btn.setFixedHeight(30)
        # 保存中の「99%」が幅36に収まるよう文字は小さめにしておく
        self.save_btn.setStyleSheet("font-size: 11px;")
        self.save_btn.clicked.connect(self.download_video)
        # 共有: ダウンロードボタンの横。再生中動画が無ければ無効化
        self.share_btn = _icon_button("共有", 36, 20)
        self.share_btn.setFixedHeight(30)
        self.share_btn.setEnabled(False)
        self.share_btn.clicked.connect(self.show_share_dialog)
        self.settings_btn = _icon_button("設定を開く", 34, 20)
        self.settings_btn.setFixedHeight(30)
        self.settings_btn.clicked.connect(
            lambda: SettingsDialog(self).exec())
        top.addWidget(self.url_bar, 1)
        top.addWidget(self.save_btn)
        top.addWidget(self.share_btn)
        top.addWidget(self.settings_btn)

        self.splitter = QSplitter(Qt.Horizontal)
        root.addWidget(self.splitter, 1)

        # 左: 映像＋字幕バー＋操作バー
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(4)
        # URL欄は動画の幅に合わせる（nico-playerと同じ配置）
        left_lay.addWidget(self.top_bar)
        self.video_container = QWidget()
        self.video_container.setAttribute(Qt.WA_NativeWindow, True)
        self.video_container.setStyleSheet("background: black;")
        self.video_container.setMinimumSize(480, 270)
        # 動画クリックで再生/一時停止（nico-playerと同じイベントフィルタ方式。
        # mpvのinput_default_bindingsは有効化しない）
        self.video_container.installEventFilter(self)
        self._last_click_toggle = 0.0
        # ジャケット表示と動画表示の切り替え（左プレイヤー内）
        self.artwork_label = QLabel("♪")
        self.artwork_label.setAlignment(Qt.AlignCenter)
        self.artwork_label.setStyleSheet(
            "background: black; color: #888888; font-size: 64px;")
        # ジャケット表示中もクリックで再生/一時停止できるようにする
        self.artwork_label.installEventFilter(self)
        self.video_stack = QStackedWidget()
        self.video_stack.addWidget(self.video_container)
        self.video_stack.addWidget(self.artwork_label)
        self.video_wrap = QWidget()
        wrap_lay = QVBoxLayout(self.video_wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.addWidget(self.video_stack, 1)
        # 動画右下の半透明切り替えボタン（レイアウト占有なし。
        # 普段は薄く、マウスを近づけると濃くなる）
        self.artwork_btn = QPushButton("♪ 曲", self.video_wrap)
        self.artwork_btn.setStyleSheet(
            "QPushButton { background: rgba(0,0,0,70); color: white;"
            " border: 1px solid rgba(255,255,255,90);"
            " border-radius: 6px; padding: 4px 10px; }"
            "QPushButton:hover { background: rgba(0,0,0,190); }")
        self.artwork_btn.setToolTip("ジャケット表示と動画表示を切り替える")
        self.artwork_btn.setCursor(Qt.PointingHandCursor)
        self.artwork_btn.clicked.connect(self.toggle_artwork)
        self.artwork_btn.setVisible(False)
        self.video_wrap.installEventFilter(self)
        left_lay.addWidget(self.video_wrap, 1)

        # 字幕バー [言語選択▼][CC][現在の字幕][一覧]
        # 全画面では丸ごと隠すためウィジェットに包む（CCだけ右上
        # オーバーレイに残す）
        self.subtitle_bar = QWidget()
        sub_bar = QHBoxLayout(self.subtitle_bar)
        sub_bar.setContentsMargins(0, 0, 0, 0)
        self.lang_combo = QComboBox()
        self.lang_combo.setMinimumWidth(130)
        self.lang_combo.currentIndexChanged.connect(self.on_subtitle_lang_changed)
        self.cc_btn = QPushButton("CC")
        self.cc_btn.setToolTip("字幕の表示 / 非表示")
        self.cc_btn.setCursor(Qt.PointingHandCursor)
        self.cc_btn.setCheckable(True)
        self.cc_btn.setChecked(self.cc_on)
        self.cc_btn.toggled.connect(self.on_cc_toggled)
        self.subtitle_label = QLabel("")
        self.subtitle_label.setAlignment(Qt.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setMinimumHeight(34)
        self._apply_subtitle_font()
        self.subtitle_list_btn = QPushButton("一覧")
        self.subtitle_list_btn.setToolTip("右パネル全体を字幕一覧にする / 戻す")
        self.subtitle_list_btn.setCursor(Qt.PointingHandCursor)
        self.subtitle_list_btn.setCheckable(True)
        self.subtitle_list_btn.toggled.connect(self.set_subtitle_list_mode)
        list_btn = self.subtitle_list_btn
        sub_bar.addWidget(self.lang_combo)
        sub_bar.addWidget(self.cc_btn)
        sub_bar.addWidget(self.subtitle_label, 1)
        sub_bar.addWidget(list_btn)
        left_lay.addWidget(self.subtitle_bar)
        # 再生前は字幕の有無が分からないので、まず無効状態で出す
        self._reset_subtitle_controls(has_video=False)

        # 操作バー（nico-player寄せ: 線画アイコン＋ツールチップ＋指カーソル）
        self.ctrl_bar = QWidget()
        ctrl = QHBoxLayout(self.ctrl_bar)
        ctrl.setContentsMargins(0, 0, 0, 0)
        ctrl.setSpacing(4)
        self.prev_btn = _icon_button("キューの前へ", 36)
        self.prev_btn.clicked.connect(lambda: self.play_queue_step(-1))
        self.back10_btn = _icon_button("10秒戻る（←キー）", 38, 22)
        self.back10_btn.clicked.connect(
            lambda: self.seek_relative(-yt_core.PLAYBACK_SEEK_STEP))
        self.play_btn = _icon_button("再生 / 一時停止（スペースキー）", 44, 18)
        self.play_btn.clicked.connect(self.toggle_pause)
        self.fwd10_btn = _icon_button("10秒進む（→キー）", 38, 22)
        self.fwd10_btn.clicked.connect(
            lambda: self.seek_relative(yt_core.PLAYBACK_SEEK_STEP))
        self.next_btn = _icon_button("キューの次へ", 36)
        self.next_btn.clicked.connect(lambda: self.play_queue_step(1))
        # リピート: 動画モードでも操作バーから使えるトグル。
        # 状態はMusicキューのリピート（オフ/全体/1曲）と共通で、
        # 押すたびに循環する。キューが無い単体再生でも1曲/全体で繰り返す。
        self.repeat_ctrl_btn = _icon_button(
            "リピート: オフ（押すと全体 → 1曲 → オフ）", 35)
        self.repeat_ctrl_btn.clicked.connect(self.cycle_repeat)
        # 連続再生トグル（nico-player寄せ）: 終わったらリストの次へ
        # 進むかどうか。設定「連続再生する」と同じ状態を共有する。
        self.continuous_btn = _icon_button("連続再生: 自動（リストのみ）", 35)
        self.continuous_btn.setCheckable(True)
        self.continuous_btn.clicked.connect(self.cycle_continuous_mode)
        self.seek_slider = ClickSeekSlider(Qt.Horizontal)
        self.seek_slider.setRange(0, 1000)
        # ウィンドウを狭くしてもシークバーが潰れない下限（nicoと同じ）
        self.seek_slider.setMinimumWidth(80)
        self.seek_slider.setToolTip("クリックした位置へジャンプ")
        self.seek_slider.setCursor(Qt.PointingHandCursor)
        self.seek_slider.sliderPressed.connect(
            lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self.on_seek_released)
        self.time_label = QLabel("--:-- / --:--")
        # 音量は右パネル上段へ移した（nico-playerと同じ配置）
        self.speed_combo = QComboBox()
        for speed in (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0):
            self.speed_combo.addItem(f"{speed}x", speed)
        idx = self.speed_combo.findData(float(self.settings.get("speed", 1.0)))
        self.speed_combo.setCurrentIndex(idx if idx >= 0 else 2)
        self.speed_combo.setToolTip("再生速度")
        self.speed_combo.currentIndexChanged.connect(self.on_speed_changed)
        self.fs_btn = _icon_button("全画面（F / F11、Escで戻る）", 36)
        self.fs_btn.clicked.connect(self.toggle_fullscreen)
        ctrl.addWidget(self.prev_btn)
        ctrl.addWidget(self.back10_btn)
        ctrl.addWidget(self.play_btn)
        ctrl.addWidget(self.fwd10_btn)
        ctrl.addWidget(self.next_btn)
        ctrl.addWidget(self.repeat_ctrl_btn)
        ctrl.addWidget(self.continuous_btn)
        ctrl.addWidget(self.seek_slider, 1)
        ctrl.addWidget(self.time_label)
        ctrl.addWidget(self.speed_combo)
        ctrl.addWidget(self.fs_btn)
        left_lay.addWidget(self.ctrl_bar)
        self._play_icon_state = None
        self._apply_button_icons()

        self.status_label = QLabel("URLを貼るか、検索・マイページから選んでください。")
        left_lay.addWidget(self.status_label)
        self.splitter.addWidget(left)

        self.panel = RightPanel(self)
        self.panel.detach_requested.connect(self.toggle_detach)
        self.splitter.addWidget(self.panel)
        self.splitter.setSizes([860, 400])
        # 全画面オーバーレイ（右上CC/戻す、左上タイトル、下部字幕）
        self.fs_overlay = ExitFsOverlay()
        self.fs_overlay.exit_requested.connect(self.toggle_fullscreen)
        self.fs_overlay.cc_toggled.connect(self._on_fs_cc_toggled)
        # 全画面CCも復元した字幕ON/OFF・有効状態へそろえる
        self._sync_fs_cc_button()
        self.title_overlay = _TextOverlay(font_size=13)
        self.subtitle_overlay = _TextOverlay(font_size=20, bold=True, wrap=True)
        self._fs_idle_timer = QTimer(self)
        self._fs_idle_timer.setSingleShot(True)
        self._fs_idle_timer.timeout.connect(self._fs_idle_timeout)

        self._refresh_history()
        self._refresh_channels()
        self._update_login_ui()
        # 起動時タブ: ログイン済みならホーム、未ログイン/期限切れはマイページ
        self.panel.tabs.setCurrentIndex(0 if self.logged_in else 3)
        if self.logged_in:
            self.load_home(False)
            self.refresh_account()
        if os.path.isdir(PROFILE_DIR) and os.path.exists(COOKIES_PATH):
            # プロファイルからCookieを再取得してローテーションに追随する。
            # 連携解除（Cookie削除）後は勝手に復活させない。
            self._run_helper_check()
        self.set_theme(self.settings.get("theme", "dark"), save=False)
        QApplication.instance().installEventFilter(self)
        if self.settings.get("always_on_top"):
            self.set_always_on_top(True, save=False)

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start()
        self._pos_save_counter = 0

        self.audio_error_403.connect(self.on_audio_error_403)
        self.download_progress.connect(self._on_download_progress)
        # 初回クリック時の待ちを減らすため、yt-dlp の import を裏で先に済ませる
        threading.Thread(target=_preload_yt_dlp, daemon=True).start()
        QTimer.singleShot(0, self.init_player)
        # 起動後に1回だけ、新しい版が出ていないか静かに確認する
        # （設定でオフ可。exe版で自動更新がオンなら確認なしで
        #  ダウンロード〜再起動まで進む）
        if bool(self.settings.get("check_updates_on_startup", True)):
            QTimer.singleShot(
                2500, lambda: self.check_for_updates(manual=False))


    def run_worker(self, fn, on_done, on_failed):
        worker = Worker(fn)
        self._workers[worker] = (on_done, on_failed)
        worker.done.connect(self._worker_done)
        worker.failed.connect(self._worker_failed)
        worker.start()

    def _worker_done(self, worker, result):
        callbacks = self._workers.pop(worker, None)
        if callbacks:
            callbacks[0](result)

    def _worker_failed(self, worker, message):
        callbacks = self._workers.pop(worker, None)
        if callbacks:
            callbacks[1](message)

    # ---- mpv
    def init_player(self):
        try:
            import mpv
        except Exception as e:  # noqa: BLE001
            self._mpv_error(
                "python-mpv / libmpv を読み込めませんでした。\n\n"
                f"詳細: {e}\n\n"
                "対処:\n"
                "1. py -m pip install -r requirements.txt を実行\n"
                "2. libmpv-2.dll を youtube_player.py と同じフォルダに置く\n"
                "   （Windows版mpvの開発用ビルド等から入手）")
            return

        def _mpv_log(lvl, comp, msg):
            # 既定は警告以上だけ。詳細ログ時は全て出す（伏せ字付き）。
            if _VERBOSE_LOG or str(lvl).lower() in (
                    "fatal", "error", "warn"):
                text = yt_core.mask_ytdl_log_text(
                    msg, max_len=2000)
                print(f"[mpv:{comp}] {text}", flush=True)
            # 音声URLが403で開けないとき、切り替えはメインスレッドで行う。
            # ここはmpv側のスレッドなのでSignalで渡すだけにする。
            if _HTTP_403_RE.search(msg or ""):
                try:
                    self.audio_error_403.emit(msg.strip())
                except RuntimeError:
                    pass

        try:
            self.player = mpv.MPV(
                wid=str(int(self.video_container.winId())),
                vo="gpu",
                hwdec="auto-safe",
                keep_open="yes",
                input_default_bindings=False,
                input_vo_keyboard=False,
                # 先読みキャッシュを厚くして読み込み待ちの止まりを減らす
                # （nico-playerと同じ設定。ディスクには書かない）
                cache="yes",
                cache_on_disk="no",
                demuxer_max_bytes="500MiB",
                demuxer_readahead_secs=120.0,
                # 通信切断・読み込み待ちからの復帰（nico-playerと同じ設定）。
                # stream_lavf_o に 4xx は入れない（403を無限リトライしないため）
                network_timeout=30,
                stream_lavf_o=_STREAM_LAVF_RECONNECT,
                demuxer_lavf_o="max_reload=1000",
                # mpvログは既定warn、詳細ログ有効時info。
                # YT_PLAYER_MPV_LOGLEVEL=v 等の明示指定が優先される。
                log_handler=_mpv_log,
                loglevel=yt_core.mpv_loglevel(verbose=_VERBOSE_LOG),
            )
        except Exception as e:  # noqa: BLE001
            self._mpv_error(
                "libmpvの初期化に失敗しました。\n\n"
                f"詳細: {e}\n\n"
                "libmpv-2.dll が youtube_player.py と同じフォルダに"
                "あるか確認してください。")
            return
        self.player.volume = self.panel.vol_slider.value()
        self.player.speed = float(self.speed_combo.currentData())

    def _mpv_diag(self):
        """停止・切り替え時の切り分け用にmpvの内部状態を読む。

        読めないプロパティがあっても例外を外へ出さず None で埋める
        （診断ログのせいで再生処理を止めない）。
        """
        def _get(name):
            try:
                return getattr(self.player, name)
            except Exception:  # noqa: BLE001
                return None

        tracks = None
        try:
            raw_tracks = self.player.track_list
        except Exception:  # noqa: BLE001
            raw_tracks = None
        if isinstance(raw_tracks, (list, tuple)):
            tracks = []
            for tr in raw_tracks:
                if not isinstance(tr, dict):
                    continue
                # 長いURL等は含めず、切り分けに要る項目だけを抜く
                tracks.append({
                    "type": tr.get("type"),
                    "id": tr.get("id"),
                    "selected": tr.get("selected"),
                    "codec": tr.get("codec"),
                    "title": tr.get("title"),
                    "external": tr.get("external"),
                })
        cache_state = None
        try:
            raw_cache_state = self.player.demuxer_cache_state
        except Exception:  # noqa: BLE001
            raw_cache_state = None
        # 数値・bool のみを安全に抜く（URLやCookie等の文字列は出さない）
        try:
            cache_state = yt_core.extract_mpv_cache_diag(raw_cache_state)
        except Exception:  # noqa: BLE001
            cache_state = None
        return {
            "paused_for_cache": _get("paused_for_cache"),
            "core_idle": _get("core_idle"),
            "eof_reached": _get("eof_reached"),
            "cache_dur": _get("demuxer_cache_duration"),
            "tracks": tracks,
            # 通信停止かデコード詰まりかの切り分け用（追加）
            "cache_speed": _get("cache_speed"),
            "video_codec": _get("video_codec"),
            "audio_codec": _get("audio_codec"),
            "pause": _get("pause"),
            "demuxer_via_network": _get("demuxer_via_network"),
            "demuxer_cache_state": cache_state,
        }

    def _mpv_error(self, message):
        self.status_label.setText("再生エンジンを初期化できませんでした。")
        QMessageBox.critical(self, "libmpvエラー", message)

    # ---- ログイン連携
    def _load_account_cache(self):
        try:
            with open(ACCOUNT_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _save_account_cache(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if self.account:
            with open(ACCOUNT_PATH, "w", encoding="utf-8") as f:
                json.dump(self.account, f, ensure_ascii=False, indent=2)
        elif os.path.exists(ACCOUNT_PATH):
            os.remove(ACCOUNT_PATH)

    def premium_state(self):
        # PremiumはGoogleアカウント単位。ブランド選択では変えない
        detected = (self.account or {}).get("premium")
        return yt_core.effective_premium(
            detected, self.settings.get("premium_override", "auto"))

    def _brand_account_id(self):
        """現在選択中のブランドID（未ログイン時は空）。

        各取得の開始時点でスナップショットして渡す。切り替え
        前に発行されたcontinuation等へ新しいIDを混ぜないため。
        """
        if not self.logged_in:
            return ""
        return yt_core.normalize_brand_account_id(
            self.settings.get("brand_account_id"))

    def brand_account_choices(self):
        """設定UIへ出す選択肢。単一チャンネルでは空（出さない）。"""
        if not self.logged_in:
            return []
        return yt_core.brand_account_choices(
            (self.account or {}).get("accounts"))

    def set_brand_account(self, brand_account_id):
        """ブランドアカウント選択を保存し、関係する表示を取り直す。

        Cookie・ログイン自体は変えない。ホーム／登録／リスト／
        Music（_update_login_uiがリセット）／ライブチャット入口
        （投稿用paramsが旧チャンネルのものになるため）／
        高評価・登録状態を取り直す。再生中の動画・yt-dlp/SABR
        経路は止めない（対象外）。
        """
        brand_id = yt_core.normalize_brand_account_id(brand_account_id)
        choices = self.brand_account_choices()
        selected = next(
            (c for c in choices
             if c.get("brand_account_id") == brand_id), None)
        if selected is None or brand_id == self._brand_account_id():
            return False
        self.update_setting("brand_account_id", brand_id)
        account = dict(self.account or {})
        account["name"] = selected.get("name") or account.get("name")
        account["handle"] = selected.get("handle") or ""
        account["brand_account_id"] = brand_id
        self.account = account
        self._save_account_cache()
        self.watch_later_ids = set()
        self._shown_playlist_id = None
        self.panel.playlist_videos_list.clear()
        self.panel.playlist_videos_label.setText("")
        self._liked = None
        self._subscribed = None
        self._refresh_detail_buttons()
        self._update_login_ui()
        self._load_watch_later_ids()
        self.load_home(self.panel.home_shorts_mode)
        if self.panel.lists_page.isVisible():
            self.load_my_playlists()
        if self.panel.channels_page.isVisible():
            self.load_subscriptions_feed()
        video_id = (self.current_info or {}).get("id")
        if video_id:
            cookies = dict(self.cookies)
            snapshot = brand_id

            def state_done(state):
                if (self.current_info or {}).get("id") != video_id:
                    return
                if snapshot != self._brand_account_id():
                    return
                self._liked = state.get("liked")
                self._subscribed = state.get("subscribed")
                self._refresh_detail_buttons()

            self.run_worker(
                lambda: fetch_video_state(
                    cookies, video_id, brand_account_id=snapshot),
                state_done, lambda _msg: None)
        # 投稿名義・投稿用params等を新チャンネルで取り直す
        self._restart_identity_bound_views()
        self.status_label.setText(
            f"チャンネルを「{account['name']}」に切り替えました。")
        return True

    def login_summary_text(self):
        if self.login_expired:
            return "期限が切れました。再ログインしてください。"
        if not self.logged_in:
            return "未ログイン"
        name = (self.account or {}).get("name") or "ログイン中"
        handle = (self.account or {}).get("handle") or ""
        text = name + (f"（{handle}）" if handle else "")
        premium = self.premium_state()
        if premium is True:
            text += " / Premium"
        elif premium is False:
            text += " / 非Premium"
        return text

    def _update_login_ui(self):
        # ログイン状態でMusicホーム／ライブラリの中身が変わるため取り直す
        # （続き読み込みのトークンも古い状態のものなので捨てる）
        home_was_active = getattr(self, "_music_home_loaded", False) \
            or getattr(self, "_music_home_loading", False)
        self._reset_music_home_state()
        self._music_library_section = None
        for btn in self.panel.music_library_buttons.values():
            btn.setChecked(False)
        self.panel.music_library_list.clear()
        self.panel.music_library_status.setText(
            yt_core.music_library_status_text(self.logged_in))
        if home_was_active and getattr(self, "music_mode", False):
            # 表示中／取得中だったホームは新しい状態で取り直す
            # （捨てた応答の代わりが来ず「取得中」で止まるのを避ける）
            self.load_music_home()
        if self.logged_in and self.music_mode \
                and self.panel.music_tabs.currentIndex() == 3:
            self.load_music_library("liked")
        self._refresh_chat_input()
        self.panel.login_state.setText(self.login_summary_text())
        self.panel.login_btn.setText(
            "再ログイン" if self.login_expired else
            "ログイン切り替え" if self.logged_in else "ログイン")
        self.panel.logout_btn.setVisible(self.logged_in
                                         or self.login_expired)
        if not self.logged_in and not self.login_expired:
            self.panel.home_status.setText(
                "おすすめはログイン連携後に表示されます。\n"
                "マイページの「ログイン」から連携してください。")
            self.panel.lists_status.setText(
                "あとで見る／高評価／再生リストはログイン連携後に"
                "表示されます。")

    def _mark_expired(self):
        if self.logged_in or os.path.exists(COOKIES_PATH):
            self.login_expired = True
        self.logged_in = False
        self.cookies = {}
        self._update_login_ui()
        self.panel.tabs.setCurrentIndex(3)

    def _handle_innertube_error(self, msg, what="取得"):
        # 401/403は期限切れの可能性が高いので再ログインへ誘導する
        if "HTTP 401" in msg or "HTTP 403" in msg:
            self._mark_expired()
            self.notice(f"{what}に失敗しました。ログインの期限が"
                        f"切れている可能性があります。\n{msg}")
        else:
            self.notice(f"{what}に失敗しました。\n{msg}")

    def on_login_clicked(self):
        if self._login_busy:
            return
        self._login_busy = True
        self.panel.login_btn.setEnabled(False)
        self.status_label.setText("ログイン用ウィンドウを開いています…")

        def done(result):
            self._login_busy = False
            self.panel.login_btn.setEnabled(True)
            code, output = result
            if code == 0:
                self.cookies = yt_core.load_cookies_file(COOKIES_PATH)
                self.logged_in = yt_core.has_login_cookies(self.cookies)
                self.login_expired = False
                self._update_login_ui()
                self._maybe_restart_chat_after_login()
                self.status_label.setText("ログインしました。")
                if self.logged_in:
                    self.panel.tabs.setCurrentIndex(0)
                    self.refresh_account()
                    self.load_home(self.panel.home_shorts_mode)
            elif code == 2:
                self.notice("ログイン用ヘルパーを起動できませんでした。\n"
                            + (output or "pywebviewが入っているか、"
                               "requirements.txtを再実行して確認してください。"))
            else:
                self.notice("ログインが完了しませんでした。\n"
                            + (output or ""))

        self.run_worker(lambda: run_login_helper("login"), done,
                        lambda msg: (setattr(self, "_login_busy", False),
                                     self.panel.login_btn.setEnabled(True),
                                     self.notice(f"ログインに失敗しました: {msg}")))

    def _run_helper_check(self):
        def done(result):
            code, _output = result
            if code == 0:
                self.cookies = yt_core.load_cookies_file(COOKIES_PATH)
                was = self.logged_in
                self.logged_in = yt_core.has_login_cookies(self.cookies)
                self.login_expired = False
                self._update_login_ui()
                self._maybe_restart_chat_after_login()
                if self.logged_in and not was:
                    self.panel.tabs.setCurrentIndex(0)
                    self.refresh_account()
                    self.load_home(self.panel.home_shorts_mode)
            elif self.logged_in or os.path.exists(COOKIES_PATH):
                self._mark_expired()

        self.run_worker(lambda: run_login_helper("check"), done,
                        lambda _msg: None)

    def on_logout_clicked(self):
        self.cookies = {}
        self.logged_in = False
        self.login_expired = False
        self.account = None
        # 別アカウントで入り直したときに前任者の選択を送らない
        if self.settings.get("brand_account_id"):
            self.update_setting("brand_account_id", "")
        self.watch_later_ids = set()
        for path in (COOKIES_PATH, ACCOUNT_PATH):
            try:
                os.remove(path)
            except OSError:
                pass
        self._update_login_ui()
        self.panel.tabs.setCurrentIndex(3)
        self.status_label.setText(
            "連携を解除しました（Cookieファイルを削除）。"
            "プロファイルは設定から削除できます。")

    def on_delete_profile_clicked(self):
        answer = QMessageBox.question(
            self, "プロファイル削除",
            "ログイン用プロファイル（data/webview2_profile）を"
            "削除しますか？\n次回ログイン時は最初からログインし直しになります。")
        if answer != QMessageBox.Yes:
            return
        self.on_logout_clicked()
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)
        self.notice("ログイン用プロファイルを削除しました。")

    def refresh_account(self):
        if not self.logged_in:
            return
        cookies = dict(self.cookies)
        saved_brand_id = self._brand_account_id()

        def done(account):
            self.account = account
            # 一覧が確定していて保存選択が無効だった場合は
            # 設定も既定へ戻し、旧IDで取った表示を取り直す
            selection_cleared = bool(
                account.get("accounts_known")
                and saved_brand_id
                and not account.get("brand_account_id"))
            if account.get("accounts_known"):
                effective = yt_core.normalize_brand_account_id(
                    account.get("brand_account_id"))
                if effective != saved_brand_id:
                    self.update_setting("brand_account_id", effective)
            self._save_account_cache()
            self._update_login_ui()
            self._load_watch_later_ids()
            if selection_cleared:
                self.load_home(self.panel.home_shorts_mode)
                self._restart_identity_bound_views()

        self.run_worker(
            lambda: fetch_account(cookies, saved_brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "アカウント情報の取得"))

    def _load_watch_later_ids(self):
        if not self.logged_in:
            return
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        self.run_worker(
            lambda: fetch_playlist_videos(
                cookies, "WL", brand_account_id=brand_id),
            lambda entries: setattr(
                self, "watch_later_ids",
                {e["id"] for e in entries}),
            lambda _msg: None)

    def require_login(self, what="この操作"):
        if self.logged_in:
            return True
        self.notice(f"{what}はログイン連携が必要です。\n"
                    "マイページの「ログイン」から連携してください。")
        self.panel.tabs.setCurrentIndex(3)
        return False

    # ---- 汎用
    def notice(self, message):
        QMessageBox.information(self, "お知らせ", message)

    def update_setting(self, key, value):
        self.settings[key] = value
        yt_core.save_settings(SETTINGS_PATH, self.settings)
        if key == "continuous_mode":
            self._sync_continuous_button()

    def set_verbose_log(self, on):
        self.update_setting("verbose_log", bool(on))
        enabled = _set_verbose_log(self.settings)
        # mpv側も即時反映を試みる（読めない環境では次回起動から）
        if self.player is not None:
            try:
                self.player["log-level"] = yt_core.mpv_loglevel(
                    verbose=enabled)
            except Exception:  # noqa: BLE001
                pass

    def set_always_on_top(self, on, save=True):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(on))
        self.show()
        if save:
            self.update_setting("always_on_top", bool(on))

    # ---- アプリ内アップデート（nico-playerと同じ作法）

    def set_check_updates_on_startup(self, enabled):
        self.update_setting("check_updates_on_startup", bool(enabled))

    def set_auto_update_on_startup(self, enabled):
        self.update_setting("auto_update_on_startup", bool(enabled))

    def check_for_updates(self, manual=True):
        if not self.updater.check(manual=manual) and manual:
            QMessageBox.information(
                self, "アップデート確認",
                "現在、アップデートを確認しています。完了までお待ちください。")

    def _pick_update_asset(self, release):
        return yt_updater.select_update_asset(
            release, yt_updater.installed_runtime_compat(BASE_DIR))

    def on_new_version_available(self, release, manual):
        latest = release.get("version") or release.get("tag_name") or ""
        _log(f"[update] 新しいバージョン: v{latest} "
             f"(現在 v{self.updater.current_version})")
        self.panel.show_update_notice(latest)
        asset = self._pick_update_asset(release)
        action = yt_updater.startup_update_action(
            manual=bool(manual), frozen=_IS_FROZEN,
            auto_enabled=bool(self.settings.get(
                "auto_update_on_startup", True)),
            asset=asset)
        if action == yt_updater.STARTUP_ACTION_DIALOG:
            self.show_update_dialog(release)
        elif action == yt_updater.STARTUP_ACTION_AUTO:
            _log(f"[update] 起動時の自動アップデートを開始: v{latest}")
            self._start_self_update(release, asset=asset, auto=True)
        else:
            _log("[update] 通知のみ（ソース版または自動更新オフ／zipなし）")

    def on_up_to_date(self, manual):
        self.panel.hide_update_notice()
        if manual:
            QMessageBox.information(
                self, "アップデート確認",
                f"最新版です（v{self.updater.current_version}）。")

    def on_update_check_failed(self, message, manual):
        # 起動時の自動確認では静かにスキップする
        _log(f"[update] 更新確認をスキップ: {message}")
        if manual:
            QMessageBox.information(self, "アップデート確認", message)

    def on_update_notice_clicked(self):
        release = self.updater.latest_release
        if release:
            self.show_update_dialog(release)
        else:
            self.check_for_updates(manual=True)

    def show_update_dialog(self, release):
        latest = release.get("version") or release.get("tag_name") or ""
        dlg = QDialog(self)
        dlg.setWindowTitle("アップデートのお知らせ")
        dlg.setMinimumWidth(560)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 14, 14, 12)
        lay.setSpacing(8)
        head = QLabel(f"新しいバージョン v{latest} が利用可能です。")
        head.setStyleSheet("font-size: 15px; font-weight: bold;")
        lay.addWidget(head)
        lay.addWidget(QLabel(
            f"現在: v{self.updater.current_version}   最新: v{latest}"))
        asset = self._pick_update_asset(release)
        if _IS_FROZEN and (asset.get("url") or asset.get("api_url")):
            if asset.get("kind") == "update":
                how = ("この更新は軽量版です（アプリ本体と説明書・"
                       "SABR中継ソースだけを差し替えます）。")
            else:
                how = ("この更新は全部入りです（土台世代が変わったか、"
                       "軽量版が使えないため、同梱物ごと入れ替えます）。")
            size = asset.get("size") or 0
            if size > 0:
                how += f"ダウンロードは約 {size / 1048576:.1f} MB です。"
            how += "設定・ログイン状態・保存した動画はそのまま残ります。"
            how_label = QLabel(how)
            how_label.setWordWrap(True)
            lay.addWidget(how_label)
        notes = QTextBrowser(dlg)
        notes.setPlainText(
            release.get("body") or "（リリースノートはありません）")
        notes.setFixedHeight(220)
        lay.addWidget(notes)
        if not _IS_FROZEN:
            note = QLabel(
                "現在は Python ソース版で起動しています。\n"
                "このままでは exe 用の更新を当てられないので、"
                "「git pull」で更新するか、GitHub Releases から "
                "exe 版を取得してください。")
            note.setWordWrap(True)
            lay.addWidget(note)
        row = QHBoxLayout()
        row.addStretch(1)
        page_btn = QPushButton("リリースページを開く")
        page_btn.setCursor(Qt.PointingHandCursor)
        page_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(
            release.get("html_url") or yt_updater.RELEASES_PAGE_URL)))
        row.addWidget(page_btn)
        if _IS_FROZEN:
            later_btn = QPushButton("あとで")
            later_btn.setCursor(Qt.PointingHandCursor)
            later_btn.clicked.connect(dlg.reject)
            now_btn = QPushButton("今すぐ更新して再起動")
            now_btn.setCursor(Qt.PointingHandCursor)
            now_btn.setDefault(True)

            def start_now():
                dlg.accept()
                self._start_self_update(release)

            now_btn.clicked.connect(start_now)
            row.addWidget(later_btn)
            row.addWidget(now_btn)
        else:
            close_btn = QPushButton("閉じる")
            close_btn.setCursor(Qt.PointingHandCursor)
            close_btn.clicked.connect(dlg.reject)
            row.addWidget(close_btn)
        lay.addLayout(row)
        dlg.exec()

    def _start_self_update(self, release, asset=None, auto=False):
        if not _IS_FROZEN:
            QMessageBox.information(
                self, "アップデート",
                "ソース版では自動更新を適用できません。「git pull」で"
                "更新するか、GitHub Releases から exe 版を"
                "取得してください。")
            return
        if self._update_progress_dlg is not None:
            return
        if asset is None:
            asset = self._pick_update_asset(release)
        if not (asset.get("url") or asset.get("api_url")):
            QMessageBox.warning(
                self, "アップデート",
                "リリースに配布用の zip が見つかりませんでした。\n"
                "GitHub のリリースページから手動でダウンロード"
                "してください。")
            return
        self._update_cancel = threading.Event()
        if auto:
            label = "起動時の自動アップデートをダウンロードしています…"
        elif asset.get("kind") == "update":
            label = "軽量アップデートをダウンロードしています…"
        else:
            label = "アップデートをダウンロードしています…"
        dlg = QProgressDialog(label, "キャンセル", 0, 100, self)
        dlg.setWindowTitle("アップデート")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        dlg.canceled.connect(self._cancel_self_update)
        self._update_progress_dlg = dlg
        dlg.show()
        cancel = self._update_cancel

        def worker():
            try:
                info = yt_updater.apply_update(
                    release, progress=self._report_update_progress,
                    cancel=cancel, asset=asset, base_dir=BASE_DIR)
            except yt_updater.UpdateCancelled:
                self.update_failed.emit("__cancelled__")
            except Exception as e:  # noqa: BLE001
                self.update_failed.emit(str(e))
            else:
                self.update_ready.emit(info)

        threading.Thread(target=worker, daemon=True).start()

    def _cancel_self_update(self):
        if self._update_cancel is not None:
            self._update_cancel.set()
        dlg = self._update_progress_dlg
        if dlg is not None:
            dlg.setLabelText("中止しています…")
            btn = dlg.findChild(QPushButton)
            if btn is not None:
                btn.setEnabled(False)

    def _report_update_progress(self, done, total):
        if total and total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            msg = (f"ダウンロード中… {done / 1048576:.1f} / "
                   f"{total / 1048576:.1f} MB")
        else:
            pct = -1
            msg = f"ダウンロード中… {done / 1048576:.1f} MB"
        self.update_progress.emit(pct, msg)

    def on_update_progress(self, pct, msg):
        dlg = self._update_progress_dlg
        if dlg is None:
            return
        if pct < 0:
            if dlg.minimum() != 0 or dlg.maximum() != 0:
                dlg.setRange(0, 0)
        else:
            if dlg.maximum() != 100:
                dlg.setRange(0, 100)
            dlg.setValue(pct)
        dlg.setLabelText(msg)

    def on_update_ready(self, info):
        self._update_cancel = None
        _log(f"[update] helper started: {info.get('script_path')}")
        dlg = self._update_progress_dlg
        if dlg is not None:
            dlg.setLabelText("更新を開始します…アプリを再起動します")
            dlg.setRange(0, 100)
            dlg.setValue(100)
            dlg.setCancelButton(None)
        # ヘルパーはこのプロセスの終了を待っている。closeEvent の
        # 共通終了処理（位置保存・SABR停止等）を通してから終了する。
        QTimer.singleShot(1500, self._shutdown_for_update)

    def _shutdown_for_update(self):
        self.close()
        QApplication.quit()

    def on_update_failed(self, message):
        self._update_cancel = None
        dlg = self._update_progress_dlg
        self._update_progress_dlg = None
        if dlg is not None:
            dlg.close()
        if message == "__cancelled__":
            _log("[update] ユーザーがアップデートを中止した")
            self.updater.set_status("アップデートを中止しました。")
            return
        _warn_log(f"[update] 失敗: {message}")
        self.updater.set_status("アップデートに失敗しました。")
        QMessageBox.warning(
            self, "アップデート",
            f"アップデートを適用できませんでした。\n{message}\n\n"
            "GitHub のリリースページから手動で更新することもできます。")

    def _apply_button_icons(self):
        """操作バー・URLバーのアイコンをテーマ色で描き直す（nico式線画）。"""
        theme = getattr(self, "_icon_theme", None) \
            or self.settings.get("theme", "dark")
        color = yt_icons.icon_color(theme)
        specs = (
            ("prev_btn", "prev", 20), ("back10_btn", "back10", 22),
            ("fwd10_btn", "forward10", 22), ("next_btn", "next", 20),
            ("fs_btn", "fullscreen", 20), ("url_play_btn", "url_play", 18),
            ("settings_btn", "settings", 20),
            ("save_btn", "download", 20), ("share_btn", "share", 20),
        )
        for attr, name, size in specs:
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            # 保存中は%表示を優先し、アイコンで上書きしない
            if attr == "save_btn" and getattr(self, "_downloading", False):
                continue
            btn.setIcon(yt_icons.make_icon(name, color, size))
        panel = getattr(self, "panel", None)
        vol_icon = getattr(panel, "vol_icon", None)
        if vol_icon is not None:
            vol_icon.setPixmap(
                yt_icons.render_pixmap("volume", color, 18))
        search_btn = getattr(panel, "panel_search_btn", None)
        if search_btn is not None:
            search_btn.setIcon(yt_icons.make_icon("search", color, 18))
        self._play_icon_state = None
        self._sync_play_button()
        self._sync_repeat_button()
        self._sync_continuous_button()

    def _sync_play_button(self):
        """再生中は一時停止アイコン、一時停止中は再生アイコンを出す。"""
        btn = getattr(self, "play_btn", None)
        if btn is None:
            return
        try:
            paused = bool(self.player.pause) if self.player else True
        except Exception:  # noqa: BLE001
            paused = True
        theme = getattr(self, "_icon_theme", None) \
            or self.settings.get("theme", "dark")
        state = (paused, theme)
        if state == getattr(self, "_play_icon_state", None):
            return
        self._play_icon_state = state
        btn.setIcon(yt_icons.make_icon(
            "play" if paused else "pause",
            yt_icons.icon_color(theme), 18))

    def _sync_repeat_button(self):
        """操作バーのリピート表示をqueue_repeatに合わせる。

        オフは通常色、全体／1曲はアクセント色（1曲は中央に「1」）。
        状態はMusicキューのリピートボタンと共通。
        """
        btn = getattr(self, "repeat_ctrl_btn", None)
        if btn is None:
            return
        repeat = getattr(self, "queue_repeat", "off")
        theme = getattr(self, "_icon_theme", None) \
            or self.settings.get("theme", "dark")
        name = "repeat_one" if repeat == "one" else "repeat"
        btn.setIcon(yt_icons.make_icon(
            name, yt_icons.icon_color(theme, accent=repeat != "off"), 20))
        labels = {"off": "オフ", "all": "全体", "one": "1曲"}
        btn.setToolTip(
            f"リピート: {labels.get(repeat, 'オフ')}"
            "（押すとオフ → 全体 → 1曲）")

    def _sync_continuous_button(self):
        """操作バーの連続再生トグルを設定に合わせる。

        自動／常時はアクセント色、なしは通常色。押すたびに
        自動→常時→なしと回る（設定→再生と同じ状態）。
        """
        btn = getattr(self, "continuous_btn", None)
        if btn is None:
            return
        mode = yt_core.continuous_mode_from_settings(self.settings)
        theme = getattr(self, "_icon_theme", None) \
            or self.settings.get("theme", "dark")
        btn.setIcon(yt_icons.make_icon(
            "contplay",
            yt_icons.icon_color(theme, accent=mode != "never"), 20))
        if btn.isChecked() != (mode != "never"):
            btn.blockSignals(True)
            btn.setChecked(mode != "never")
            btn.blockSignals(False)
        labels = {
            "auto": "連続再生: 自動（再生リスト／Musicのみ次へ進む）",
            "always": "連続再生: 常時（どのリストでも次へ進む）",
            "never": "連続再生: なし（1本見終わったら止まる）",
        }
        btn.setToolTip(labels[mode] + "（押すと自動→常時→なし）")

    def cycle_continuous_mode(self):
        """連続再生モードを自動→常時→なしと回して保存する。"""
        mode = yt_core.next_continuous_mode(
            yt_core.continuous_mode_from_settings(self.settings))
        self.update_setting("continuous_mode", mode)
        labels = {"auto": "自動（再生リスト／Musicのみ）",
                  "always": "常時", "never": "なし"}
        self.status_label.setText(f"連続再生: {labels[mode]}")

    def set_theme(self, theme, save=True):
        # URLアドレスバー／常設検索バー（nico式）:
        # 入力欄とボタンを1つの角丸枠に収める
        url_bar_qss = (
            "#urlBar,#searchBar{background-color:%s;border:1px solid %s;"
            "border-radius:6px;}"
            "#urlBar QLineEdit,#searchBar QLineEdit"
            "{background:transparent;border:none;padding:0 4px;}"
            "#urlBar QPushButton,#searchBar QPushButton"
            "{border:none;background:transparent;padding:0;}"
            "#urlBar QPushButton:hover,#searchBar QPushButton:hover"
            "{background-color:%s;border-radius:5px;}"
            "#urlBar QPushButton:disabled,"
            "#searchBar QPushButton:disabled{background:transparent;}")
        if theme == "light":
            qss = ("QWidget{background:#f5f5f5;color:#222;}"
                   "QLineEdit,QListWidget,QTextBrowser,QComboBox,QSpinBox"
                   "{background:#fff;color:#222;}"
                   "QPushButton:checked{background:#cfe0f2;}"
                   "QPushButton:disabled,QComboBox:disabled"
                   "{color:#9a9a9a;}"
                   "QComboBox:disabled{background:#eeeeee;}"
                   "QPushButton:checked:disabled"
                   "{background:#cfd8e3;color:#8a97a5;}"
                   "QTabBar::tab{background:#e0e0e0;color:#222;"
                   "padding:4px 12px;}"
                   "QTabBar::tab:selected{background:#fff;color:#000;}"
                   + url_bar_qss % ("#ffffff", "#c8ccd2", "#eceff3"))
        else:
            qss = ("QWidget{background:#1e1e1e;color:#e8e8e8;}"
                   "QLineEdit,QListWidget,QTextBrowser,QComboBox,QSpinBox"
                   "{background:#2b2b2b;color:#e8e8e8;}"
                   "QPushButton{background:#3a3a3a;color:#e8e8e8;"
                   "padding:4px 10px;}"
                   "QPushButton:checked{background:#4a6a8a;}"
                   "QPushButton:disabled,QComboBox:disabled"
                   "{color:#777777;}"
                   "QPushButton:disabled{background:#2a2a2a;}"
                   "QComboBox:disabled{background:#242424;}"
                   "QPushButton:checked:disabled"
                   "{background:#33475c;color:#8a97a5;}"
                   "QTabBar::tab{background:#2b2b2b;color:#cccccc;"
                   "padding:4px 12px;}"
                   "QTabBar::tab:selected{background:#3a3a3a;"
                   "color:#ffffff;}"
                   + url_bar_qss % ("#2b2b2b", "#4e5058", "#404249"))
        QApplication.instance().setStyleSheet(qss)
        self.video_container.setStyleSheet("background: black;")
        self._icon_theme = theme
        self._apply_button_icons()
        if save:
            self.update_setting("theme", theme)
        else:
            self.settings["theme"] = theme
        # チャットの色分けはテーマで変わるため描き直す
        panel = getattr(self, "panel", None)
        if panel is not None and hasattr(panel, "chat_list"):
            panel.chat_list.doItemsLayout()
            panel.chat_list.viewport().update()
            panel.refresh_chat_banner()
        # リスト行の色もテーマで変わる
        self._refresh_video_row_views()
        if panel is not None and hasattr(panel, "refresh_description"):
            panel.refresh_description()
        if panel is not None and hasattr(panel, "update_notice_btn"):
            panel.update_notice_btn.apply_theme(theme)

    def set_subtitle_font_size(self, size):
        self.update_setting("subtitle_font_size", int(size))
        self._apply_subtitle_font()

    def _apply_subtitle_font(self):
        f = QFont()
        f.setPointSize(int(self.settings.get("subtitle_font_size", 16)))
        f.setBold(True)
        self.subtitle_label.setFont(f)

    def eventFilter(self, obj, event):
        if getattr(self, "_fullscreen", False) \
                and event.type() == QEvent.MouseMove:
            self._fs_mouse_activity()
        if obj is getattr(self, "video_wrap", None) \
                and event.type() == QEvent.Resize:
            btn = self.artwork_btn
            btn.adjustSize()
            btn.move(max(0, self.video_wrap.width() - btn.width() - 10),
                     max(0, self.video_wrap.height() - btn.height() - 10))
            btn.raise_()
            self._refresh_artwork_pixmap()
        # 動画（ジャケット表示中はジャケット）クリックで再生/一時停止。
        # mpvのinput_default_bindingsは有効化せず、Qt側だけで受ける。
        if obj in (getattr(self, "video_container", None),
                   getattr(self, "artwork_label", None)) \
                and event.type() == QEvent.MouseButtonPress \
                and event.button() == Qt.LeftButton:
            self._toggle_pause_debounced()
        # キーボード操作（スペース／←→10秒／↑↓音量／F・F11全画面／Esc）。
        # 文字入力中・ダイアログ表示中などは奪わない（nicoの判定を移植）。
        if self._handle_playback_key(event, obj):
            return True
        return super().eventFilter(obj, event)

    def _toggle_pause_debounced(self):
        """クリックがmpvとQtの両方から届いても二重に切り替えない。"""
        now = time.monotonic()
        if not yt_core.click_toggle_due(
                getattr(self, "_last_click_toggle", 0.0), now):
            return
        self._last_click_toggle = now
        if self.player is not None and self.current_info is not None:
            self.toggle_pause()

    def _handle_playback_key(self, event, obj=None):
        """再生操作キーとして扱ったらTrue（イベントを消費する）。"""
        if event.type() != QEvent.KeyPress:
            return False
        key_name = _PLAYBACK_KEY_NAMES.get(event.key())
        if key_name is None:
            return False
        app = QApplication.instance()
        focus = app.focusWidget() if app is not None else None
        # 対象ウィンドウはメインと分離パネルだけ（設定ダイアログ等は除く）
        allowed = [self]
        fs_overlay = getattr(self, "fs_overlay", None)
        if fs_overlay is not None:
            allowed.append(fs_overlay)
        panel = getattr(self, "panel", None)
        if panel is not None and getattr(panel, "detached", False):
            allowed.append(panel)
        window_allowed = True
        for widget in (focus, obj):
            if isinstance(widget, QWidget):
                window = widget.window()
                if window is not None and window not in allowed:
                    window_allowed = False
        modifiers = event.modifiers()
        action = yt_core.playback_key_action(
            key_name,
            modifiers=("mod",) if modifiers & (
                Qt.ShiftModifier | Qt.ControlModifier
                | Qt.AltModifier | Qt.MetaModifier) else (),
            focus_kind=_focus_kind(focus) or _focus_kind(obj),
            modal=bool(app is not None and app.activeModalWidget()),
            popup=bool(app is not None and app.activePopupWidget()),
            window_allowed=window_allowed)
        if action is None:
            return False
        if action == "exit_fullscreen" and not self._fullscreen:
            return False
        # 押しっぱなし: シーク・音量は連続で効かせ、切替系は一度だけ
        if event.isAutoRepeat() and action not in (
                "seek_back", "seek_forward", "volume_up", "volume_down"):
            event.accept()
            return True
        self._run_playback_key(action)
        event.accept()
        return True

    def _run_playback_key(self, action):
        if action == "toggle_pause":
            self._toggle_pause_debounced()
        elif action == "seek_back":
            self.seek_relative(-yt_core.PLAYBACK_SEEK_STEP)
        elif action == "seek_forward":
            self.seek_relative(yt_core.PLAYBACK_SEEK_STEP)
        elif action == "volume_up":
            self.nudge_volume(yt_core.PLAYBACK_VOLUME_STEP)
        elif action == "volume_down":
            self.nudge_volume(-yt_core.PLAYBACK_VOLUME_STEP)
        elif action == "fullscreen":
            self.toggle_fullscreen()
        elif action == "exit_fullscreen" and self._fullscreen:
            self.toggle_fullscreen()

    def seek_relative(self, delta):
        """10秒送り/戻し。_seek_to経由でSABR張り替え・チャット追従を保つ。"""
        if self.player is None or self.current_info is None:
            return
        try:
            if not bool(self.player.seekable):
                return
        except Exception:  # noqa: BLE001
            pass
        target = yt_core.seek_relative_target(
            self._position(), delta, self._duration())
        if target is not None:
            self._seek_to(target)

    def nudge_volume(self, delta):
        """↑ / ↓キーで音量を変える（スライダー経由で表示と同期）。"""
        slider = self.panel.vol_slider
        current = slider.value()
        target = yt_core.volume_nudge_target(current, delta)
        if target is None:
            return
        slider.setValue(target)
        if target == current:
            # 端（0/100）ではvalueChangedが来ないため直接合わせる
            self.on_volume_changed(target)

    def toggle_detach(self):
        if not self.panel.detached:
            self.splitter.widget(1).setParent(None)
            self.panel.detached = True
            self.panel.detach_btn.setText("戻す")
            self.panel.magnet_btn.setVisible(True)
            # ウィンドウとして扱わないとタイトルバーが無く、
            # 画面上部に張り付いて動かせなくなる
            self.panel.setWindowFlags(Qt.Window)
            self.panel.setWindowTitle("右パネル（分離中）")
            self.panel.resize(420, 720)
            # 追従ONなら最初からメインの右横に吸着させる（nico式）。
            # OFFなら従来どおり少しずらした位置へ自由配置で出す。
            if not self._sync_detached_panel():
                geo = self.geometry()
                self.panel.move(geo.x() + 80, geo.y() + 80)
            self.panel.show()
            self.panel.raise_()
            self.panel.activateWindow()
        else:
            self.panel.detached = False
            self.panel.detach_btn.setText("分離")
            self.panel.magnet_btn.setVisible(False)
            self.panel.setWindowFlags(Qt.Widget)
            self.splitter.addWidget(self.panel)
            self.splitter.setSizes([860, 400])
            self.panel.show()

    def on_panel_magnet_toggled(self, checked):
        """追従トグル（分離中のみ表示）。状態は設定に保存する。"""
        self.update_setting("panel_magnet", bool(checked))
        if checked:
            # ONにした瞬間にメインの右横へ吸着させる（nico式）。
            # OFFにしたときはその場のまま自由配置になる。
            self._sync_detached_panel()

    def _sync_detached_panel(self):
        """追従ONの分離パネルをメインウィンドウの右横へ吸着させる。

        吸着させたらTrue。合体中・追従OFF・全画面中・最小化中は
        パネルに触らずFalse（自由配置／その場に残す。全画面を
        抜けたときの移動・リサイズで吸着し直す）。
        """
        panel = getattr(self, "panel", None)
        if panel is None:
            return False
        if not yt_core.panel_magnet_should_sync(
                panel.detached, panel.magnet_btn.isChecked(),
                fullscreen=bool(getattr(self, "_fullscreen", False)),
                minimized=self.isMinimized()):
            return False
        geo = self.geometry()
        x, y, w, h = yt_core.detached_panel_geometry(
            geo.x(), geo.y(), geo.width(), geo.height(), panel.width())
        if panel.pos().x() != x or panel.pos().y() != y:
            panel.move(x, y)
        if panel.width() != w or panel.height() != h:
            panel.resize(w, h)
        return True

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_detached_panel()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_detached_panel()

    # ---- 再生
    def on_url_play(self):
        url = self.url_input.text().strip()
        if url:
            # 貼ったURLは再生開始時に正規URLへ寄せて表示する
            self._url_sync_force = True
            self.queue_entries = []
            self.queue_index = -1
            self.queue_origin = None
            self._refresh_queue_ui()
            self.play_entry({"url": url, "id": yt_core.video_id_from_url(url),
                             "is_shorts": yt_core.is_shorts_url(url)})

    # ---- 動画の保存（nico-playerの⬇ボタン式） ----
    def _set_downloading(self, downloading):
        """上部バーの保存ボタンを保存中 / 通常に切り替える。"""
        self._downloading = bool(downloading)
        if downloading:
            self._download_status_before = self.status_label.text()
            self.save_btn.setEnabled(False)
            self.save_btn.setIcon(QIcon())
            self.save_btn.setText("…")
            self.save_btn.setToolTip("保存中です（完了すると通知します）")
            self.status_label.setText("保存の準備中…")
        else:
            self.save_btn.setEnabled(True)
            self.save_btn.setText("")
            self.save_btn.setToolTip(
                "動画を保存（画質上限設定と同じ画質）")
            self._apply_button_icons()
            # 進捗表示のままなら、保存前の状態表示へ戻す
            # （保存中に別の動画へ切り替わっていたら触らない）
            current = self.status_label.text()
            if current.startswith(("保存", "結合中", "広告待ち")):
                self.status_label.setText(
                    self._download_status_before or "")
            self._download_status_before = None

    def _on_download_progress(self, text):
        """保存ワーカーからの進捗（%数字 or 状態文）を表示する。"""
        if not self._downloading:
            return
        if text.isdigit():
            self.save_btn.setText(f"{text}%")
            self.save_btn.setToolTip(f"保存中です（{text}%）")
            self.status_label.setText(f"保存中… {text}%")
        else:
            self.status_label.setText(text)

    def download_video(self):
        """再生中（またはURL枠に貼った）動画を downloads へ保存する。

        画質は再生の画質上限設定と同じ。ffmpeg があれば映像+音声を
        結合して上限画質で保存し、無ければ結合が必要な旨と取得手順を
        表示した上で、結合不要な一体型形式（低画質）での保存も選べる。
        """
        if self._downloading:
            return
        url = yt_core.download_target_url(
            self.url_input.text(), self._url_edited,
            current_entry=self.current_entry,
            current_info=self.current_info)
        if not url:
            self.notice(
                "保存できる動画がありません。\n"
                "動画を再生するか、URL枠に動画のURLを貼ってから"
                "押してください。")
            return
        if (not self._url_edited and self.current_info
                and self.current_info.get("is_live")):
            self.notice(
                "ライブ配信中は保存できません。\n"
                "アーカイブになってからお試しください。")
            return
        quality_cap = yt_core.normalize_quality_cap(
            self.settings.get("quality_cap", 1080))
        codec_pref = self.settings.get("codec_pref", "vp9")
        ffmpeg_path = find_ffmpeg()
        merge = ffmpeg_path is not None
        if not merge:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("ffmpegが見つかりません")
            box.setText(yt_core.ffmpeg_missing_message(quality_cap))
            combined_btn = box.addButton(
                "一体型形式で保存", QMessageBox.AcceptRole)
            box.addButton("やめる", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not combined_btn:
                return
        use_ad = yt_core.should_use_ad_context(
            self.logged_in, self.premium_state(),
            self.settings.get("premium_override", "auto"))
        cookiefile = COOKIES_PATH if self.logged_in else None
        pot_enabled = bool(self.settings.get("pot_enabled", False))
        self._set_downloading(True)

        def on_done(saved_path):
            self._set_downloading(False)
            QMessageBox.information(
                self, "保存完了",
                f"動画を保存しました。\n{saved_path}")

        def on_failed(message):
            self._set_downloading(False)
            QMessageBox.warning(
                self, "保存エラー",
                yt_core.download_failure_text(message, quality_cap))

        self.run_worker(
            lambda: download_video_file(
                url, merge=merge, ffmpeg_path=ffmpeg_path,
                quality_cap=quality_cap, codec_pref=codec_pref,
                cookiefile=cookiefile, use_ad_context=use_ad,
                pot_enabled=pot_enabled,
                progress=self.download_progress.emit),
            on_done, on_failed)

    # ---- 再生中URL表示と共有（公式の共有ボタン式） ----
    def _current_share_url(self, start_seconds=None):
        return yt_core.share_url(
            entry=getattr(self, "current_entry", None),
            info=getattr(self, "current_info", None),
            start_seconds=start_seconds)

    def _sync_url_input(self):
        """URL欄へ再生中動画の正規URLを表示する。

        ユーザーがURL欄を編集中（フォーカスあり）のときは上書き
        しない。URL欄から再生した直後だけは、貼ったURLを正規形へ
        寄せるためフォーカスがあっても書き換える。
        """
        url = self._current_share_url()
        if not url:
            return
        force = getattr(self, "_url_sync_force", False)
        self._url_sync_force = False
        if not force and self.url_input.hasFocus():
            return
        if self.url_input.text() != url:
            self.url_input.setText(url)
            self.url_input.setCursorPosition(0)
        self._url_edited = False

    def _sync_share_button(self):
        btn = getattr(self, "share_btn", None)
        if btn is not None:
            btn.setEnabled(bool(self._current_share_url()))

    def show_share_dialog(self):
        """公式風の共有ダイアログ（URLコピー・開始位置・埋め込み・
        X / LINE / メール）。"""
        base_url = self._current_share_url()
        if not base_url:
            return
        info = self.current_info or {}
        entry = self.current_entry or {}
        title = str(info.get("title") or entry.get("title") or "")
        video_id = yt_core.entry_video_id(
            {"id": info.get("id")}) or yt_core.entry_video_id(entry)
        position = self._position()
        dlg = QDialog(self)
        dlg.setWindowTitle("共有")
        dlg.setMinimumWidth(520)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 14, 14, 12)
        lay.setSpacing(8)
        if title:
            head = QLabel(title)
            head.setWordWrap(True)
            head.setStyleSheet("font-size: 14px; font-weight: bold;")
            lay.addWidget(head)

        url_edit = QLineEdit(base_url)
        url_edit.setReadOnly(True)
        url_edit.setCursorPosition(0)
        copy_btn = QPushButton("コピー")
        copy_btn.setCursor(Qt.PointingHandCursor)
        row = QHBoxLayout()
        row.addWidget(url_edit, 1)
        row.addWidget(copy_btn)
        lay.addLayout(row)

        start_check = QCheckBox(
            f"開始位置から再生（{yt_core.format_time(position)}）")
        start_check.setCursor(Qt.PointingHandCursor)
        # 位置がほぼ先頭・ライブでは開始位置の意味が薄いので無効化
        start_check.setEnabled(position >= 1.0
                               and not info.get("is_live"))
        lay.addWidget(start_check)

        def current_url():
            return self._current_share_url(
                start_seconds=position if start_check.isChecked()
                else None) or base_url

        def refresh():
            url_edit.setText(current_url())
            url_edit.setCursorPosition(0)
            copy_btn.setText("コピー")

        start_check.toggled.connect(lambda _on: refresh())

        def copy_text(text, button):
            QApplication.clipboard().setText(text)
            button.setText("コピーしました")

        copy_btn.clicked.connect(
            lambda: copy_text(current_url(), copy_btn))

        # X / LINE / メール（ブラウザ・メーラーで開く）
        dest_row = QHBoxLayout()
        for label, service in (("Xで共有", "x"), ("LINEで共有", "line"),
                               ("メールで共有", "email")):
            btn = QPushButton(label)
            btn.setCursor(Qt.PointingHandCursor)

            def open_dest(_checked=False, service=service):
                dest = yt_core.share_destination_url(
                    service, current_url(), title)
                if dest:
                    QDesktopServices.openUrl(QUrl(dest))

            btn.clicked.connect(open_dest)
            dest_row.addWidget(btn)
        dest_row.addStretch(1)
        lay.addLayout(dest_row)

        # 埋め込みコード
        lay.addWidget(QLabel("埋め込みコード"))
        embed_edit = QLineEdit(
            yt_core.embed_code(video_id, title=title) or "")
        embed_edit.setReadOnly(True)
        embed_edit.setCursorPosition(0)
        embed_copy_btn = QPushButton("コピー")
        embed_copy_btn.setCursor(Qt.PointingHandCursor)

        def refresh_embed():
            embed_edit.setText(yt_core.embed_code(
                video_id,
                start_seconds=position if start_check.isChecked()
                else None, title=title) or "")
            embed_edit.setCursorPosition(0)
            embed_copy_btn.setText("コピー")

        start_check.toggled.connect(lambda _on: refresh_embed())
        embed_copy_btn.clicked.connect(
            lambda: copy_text(embed_edit.text(), embed_copy_btn))
        embed_row = QHBoxLayout()
        embed_row.addWidget(embed_edit, 1)
        embed_row.addWidget(embed_copy_btn)
        lay.addLayout(embed_row)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("閉じる")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(dlg.accept)
        close_row.addWidget(close_btn)
        lay.addLayout(close_row)
        url_edit.selectAll()
        dlg.exec()

    def play_entry(self, entry, resume=False):
        if not entry:
            return
        if self.player is None:
            self.notice("再生エンジン（libmpv）が初期化できていません。")
            return
        # 計測開始（クリック時刻）と、前の動画の計測状態のリセット。
        # 別の動画を開いたときに古い計測値を出さないため、毎回ここで初期化する。
        try:
            self._play_click_time = time.monotonic()
            self._play_load_start = None
            self._first_frame_logged = False
        except Exception:  # noqa: BLE001
            pass
        self._save_position()
        # 前の動画のチャット取得を止める（新しい動画の判定は取得後）
        self._reset_chat(entry.get("id"), None)
        # 待機中に別の動画を開いたら古いタイマーに再生させない
        self._play_token += 1
        token = self._play_token
        self._waiting_playback = False
        self.current_entry = entry
        self._url_edited = False
        # URL欄へ再生中動画の正規URLを表示（編集中は上書きしない）。
        # キュー連続再生も play_entry 経由なのでそのまま追従する。
        self._sync_url_input()
        self._sync_share_button()
        self._current_is_music = entry.get("kind") in ("song", "video") \
            or bool(entry.get("browse_id")) and bool(entry.get("video_id"))
        if self._current_is_music:
            self._show_artwork = entry.get("kind") == "song"
        else:
            self._show_artwork = False
        self._apply_artwork_visibility()
        self._refresh_queue_ui()
        self._refresh_video_row_views()  # 各リストの再生中表示を移す
        # 一覧・履歴が知っている尺を先に押さえる（総時間表示用）
        self._known_duration = float(entry.get("duration") or 0)
        if entry.get("id"):
            hist = self.history.get(entry["id"]) or {}
            self._known_duration = max(
                self._known_duration, float(hist.get("duration") or 0))
        self.pending_seek = 0.0
        # 再生を開始するたびに、スロットリング切替の1回制限をリセット
        self._throttle_retry_done = False
        self._throttle_retrying = False
        self._current_video_format_id = None
        self._current_audio_format_id = None
        self._abandon_sabr_prestart()
        self._stop_sabr_relay()
        self._sabr_active = False
        self._sabr_start_offset = 0.0
        self._sabr_rebased = None
        self._sabr_restarting = False
        self._sabr_pending_seek = None
        if resume and entry.get("id"):
            self.pending_seek = yt_core.resume_position(
                self.history.get(entry["id"]))
        self.status_label.setText("読み込み中…")
        # 前の動画の字幕状態を持ち越さず、取得中として無効化する
        self._reset_subtitle_controls(has_video=True, loading=True)
        # SABRサイドカー起動（Deno起動＋player取得）をyt-dlp取得と
        # 並行させる。player取得の回数は従来と同じ計2回で、順序が
        # 同時になるだけ。開始位置は履歴から決めた pending_seek を
        # そのまま渡すので、続きから再生の位置は変わらない。
        self._launch_sabr_prestart(entry, token, self.pending_seek or 0.0)
        url = entry.get("url") or \
            f"https://www.youtube.com/watch?v={entry.get('id')}"
        use_ad = yt_core.should_use_ad_context(
            self.logged_in, self.premium_state(),
            self.settings.get("premium_override", "auto"))
        self.run_worker(
            lambda: ydl_extract(
                url,
                cookiefile=COOKIES_PATH if self.logged_in else None,
                use_ad_context=use_ad,
                pot_enabled=bool(
                    self.settings.get("pot_enabled", False)),
                quality_cap=int(self.settings.get("quality_cap", 1080))),
            lambda info: self.on_resolved(info, token),
            lambda msg: self._extract_failed(token, msg))

    def _play_target(self, target, audio_url=None):
        # 映像・音声別ストリームはEDLで1本に束ねて渡す
        # （mpvのytdl_hookと同じ形式）。audio-fileのプロパティ先書きや
        # loadfileオプション経由では音声が掴めず無音になる実機報告があった。
        if audio_url:
            self.player.play(yt_core.build_edl(target, audio_url))
        else:
            self.player.play(target)

    def _begin_playback(self, token, target, audio, info):
        """mpvへ読み込んで再生を始める（available_at待機後にも呼ぶ）。"""
        if token is not None and token != self._play_token:
            return
        self._waiting_playback = False
        self._eof_handled = False
        # 低速リトライの取り直しが再生開始まで到達したので解除する
        self._throttle_retrying = False
        audio_url = audio["url"] if audio else None
        self._current_target = target
        self._current_audio_url = audio_url
        self._audio_retry_done = False
        # SABR中継中は音声候補の切り替え・低速リトライを使わない
        # （中継URLは1回限りのストリームで、候補という概念が無い）
        self._audio_candidates = (
            [] if self._sabr_active
            else yt_core.audio_candidates(info) if audio else [])
        self._audio_candidate_index = 0
        self._audio_retry_pos = 0.0
        self._audio_403_last_switch = 0.0
        self._last_pos = 0.0
        self._last_pos_time = time.monotonic()
        self._live_behind_state = None
        # 最初の映像までの計測の読み込み開始時刻
        try:
            self._play_load_start = time.monotonic()
            self._first_frame_logged = False
        except Exception:  # noqa: BLE001
            pass
        self._play_target(target, audio_url)
        self.player.pause = False
        self._sync_play_button()
        self.status_label.setText(info.get("title") or "")


    # ---- SABR中継
    def _stop_sabr_relay(self):
        relay, self._sabr_relay = self._sabr_relay, None
        if relay is not None:
            relay.stop()

    def _sabr_decision(self, info):
        """(使うか, 理由コード, relay_dir, deno) を返す。"""
        relay_dir = yt_core.sabr_relay_dir(BASE_DIR)
        reason = yt_core.sabr_skip_reason(
            info,
            enabled=yt_core.sabr_enabled_pref(
                bool(self.settings.get("sabr_enabled", True))),
            relay_ready=relay_dir is not None,
            logged_in=self.logged_in
            and os.path.exists(COOKIES_PATH))
        if reason:
            return False, reason, relay_dir, None
        deno = find_deno()
        if not deno:
            return False, "no_deno", relay_dir, None
        return True, None, relay_dir, deno

    def _extract_failed(self, token, msg):
        if token != self._play_token:
            return
        self._abandon_sabr_prestart()
        self._reset_subtitle_controls(has_video=False)
        self.status_label.setText(f"取得に失敗しました: {msg}")

    def _abandon_sabr_prestart(self):
        """先行起動したサイドカーを捨てる（再生切替・取得失敗時）。

        起動中なら完了コールバック側で止める。ready済みなら即止める。
        """
        state = getattr(self, "_sabr_prestart", None)
        self._sabr_prestart = None
        if not state:
            return
        state["abandoned"] = True
        state["continuation"] = None
        relay = state.get("relay")
        if relay is not None:
            relay.stop()
            state["relay"] = None

    def _launch_sabr_prestart(self, entry, token, start):
        """yt-dlp取得と並行してSABRサイドカーを先行起動する。

        動画ID確定・非ライブと分かる場合だけ。取得結果がライブや
        別動画（プレイリスト先頭等）だった場合は on_resolved で
        捨てて従来経路／通常起動に回す。失敗してもここでは表示せず、
        on_resolved 側のフォールバックで従来形式へ戻す。
        """
        relay_dir = yt_core.sabr_relay_dir(BASE_DIR)
        reason = yt_core.sabr_prestart_skip_reason(
            entry,
            enabled=yt_core.sabr_enabled_pref(
                bool(self.settings.get("sabr_enabled", True))),
            relay_ready=relay_dir is not None,
            logged_in=self.logged_in
            and os.path.exists(COOKIES_PATH))
        if reason:
            return
        deno = find_deno()
        if not deno:
            return
        state = {
            "token": token, "video_id": entry.get("id"),
            "start": float(start or 0.0), "status": "pending",
            "relay": None, "ready": None, "error": None,
            "continuation": None, "abandoned": False,
            "started_at": time.monotonic(),
        }
        self._sabr_prestart = state
        _log("[yt-player] sabr relay: prestarting "
              f"video_id={state['video_id']} start={state['start']:.1f}s "
              "(parallel with extract)", flush=True)

        def done(result):
            relay, ready = result
            if state["abandoned"] or token != self._play_token:
                relay.stop()
                return
            state["status"] = "ready"
            state["relay"] = relay
            state["ready"] = ready
            _log("[yt-player] sabr prestart ready in "
                  f"{time.monotonic() - state['started_at']:.2f}s",
                  flush=True)
            cont = state.get("continuation")
            if cont:
                state["continuation"] = None
                cont(state)

        def failed(msg):
            if state["abandoned"] or token != self._play_token:
                return
            state["status"] = "failed"
            state["error"] = msg
            _warn_log("[yt-player] sabr prestart failed:", msg, flush=True)
            cont = state.get("continuation")
            if cont:
                state["continuation"] = None
                cont(state)

        self.run_worker(
            lambda: self._start_sabr_relay(
                relay_dir, deno, state["video_id"], state["start"]),
            done, failed)

    def _start_sabr_relay(self, relay_dir, deno, video_id, start):
        """ワーカースレッドで呼ぶ。ready辞書を返す（失敗は例外）。"""
        command = yt_core.build_sabr_command(
            deno, relay_dir, video_id, COOKIES_PATH,
            quality_cap=int(self.settings.get("quality_cap", 1080)),
            start_seconds=start)
        relay = SabrRelay(command, env=yt_core.sabr_deno_env(relay_dir))
        ready = relay.start()
        return relay, ready

    def _begin_sabr_playback(self, token, relay, ready, info, start):
        if token != self._play_token:
            relay.stop()
            return
        self._stop_sabr_relay()
        self._sabr_relay = relay
        self._sabr_active = True
        # 位置補正は要求位置ではなく実配信開始位置を正とする
        self._sabr_start_offset = yt_core.sabr_actual_offset(ready, start)
        self._sabr_rebased = None
        self._sabr_restarting = False
        # 開始位置はサイドカー側で指定済み。mpv側シークはしない
        self.pending_seek = 0.0
        try:
            self.player["loop-file"] = "no"
        except Exception:  # noqa: BLE001
            pass
        port = int(ready.get("port"))
        _log("[yt-player] sabr relay ready:",
              f"port={port} video_itag={ready.get('videoItag')}",
              f"audio_itag={ready.get('audioItag')}",
              f"height={ready.get('height')} start={start:.1f}s",
              f"actual_start={ready.get('actualStart')}",
              flush=True)
        # available_at（広告待ち）は直接URL経路の概念で、
        # SABR経路ではサーバー側のペーシングに任せて待たない
        self._begin_playback(
            token, f"http://127.0.0.1:{port}/video",
            {"url": f"http://127.0.0.1:{port}/audio"}, info)
        pending = self._sabr_pending_seek
        self._sabr_pending_seek = None
        if pending is not None and yt_core.sabr_seek_needs_restart(
                start, pending):
            self._restart_sabr_at(pending)

    def _seek_to(self, target_pos):
        """明示シークの入口。SABR遠距離シークは中継を張り替える。"""
        if self.player is None:
            return
        try:
            target_pos = float(target_pos)
        except (TypeError, ValueError):
            return
        # ライブチャット／リプレイも再生位置へ追従させる
        self._on_chat_seek(target_pos)
        if self._sabr_active and self._sabr_restarting:
            # 張り替え中のシークを古い中継へ投げても効かないため、
            # 最新の希望位置だけ覚えて完了後に再判定する
            self._sabr_pending_seek = target_pos
            return
        if self._sabr_active:
            current = self._position()
            if yt_core.sabr_seek_needs_restart(current, target_pos):
                self._restart_sabr_at(target_pos)
                return
        try:
            self.player.seek(target_pos, reference="absolute")
        except Exception:  # noqa: BLE001  # core shutdown 後等
            pass

    def _restart_sabr_at(self, target_pos):
        info = self.current_info or {}
        video_id = info.get("id")
        use, reason, relay_dir, deno = self._sabr_decision(info)
        if not use or not video_id:
            # 張り替えられない場合はmpvシークに任せる
            try:
                self.player.seek(target_pos, reference="absolute")
            except Exception:  # noqa: BLE001
                pass
            return
        token = self._play_token
        self._sabr_restarting = True
        self.status_label.setText("SABR中継を張り替えています…")
        try:
            self.player.pause = True
        except Exception:  # noqa: BLE001
            pass
        _log("[yt-player] sabr seek restart:",
              f"to={target_pos:.1f}s", flush=True)
        self._stop_sabr_relay()

        def done(result):
            relay, ready = result
            self._begin_sabr_playback(
                token, relay, ready, info, target_pos)

        def failed(msg):
            self._sabr_restarting = False
            if token != self._play_token:
                return
            _warn_log("[yt-player] sabr seek restart failed:", msg,
                  "-> falling back to direct formats", flush=True)
            self._sabr_active = False
            self._sabr_start_offset = 0.0
            self._sabr_rebased = None
            if self._fallback_target:
                self.pending_seek = target_pos
                try:
                    self.player["loop-file"] = (
                        "inf" if getattr(self, "_current_is_shorts", False)
                        and self.settings.get("shorts_loop") else "no")
                except Exception:  # noqa: BLE001
                    pass
                self._begin_playback(
                    token, self._fallback_target,
                    self._fallback_audio, info)
            else:
                self.status_label.setText(
                    f"SABR中継の張り替えに失敗しました: {msg}")

        self.run_worker(
            lambda: self._start_sabr_relay(
                relay_dir, deno, video_id, target_pos),
            done, failed)

    def _wait_then_play(self, token, target, audio, info, wait):
        """available_at までGUIを止めずに待ち、カウントダウンを出す。

        残り時間を毎tick引き算すると遅延が蓄積するので、目標時刻
        （壁時計 time.time() 基準）を先に決め、それを過ぎたかで判定する。
        """
        try:
            deadline = time.time() + max(0.0, float(wait))
        except Exception:  # noqa: BLE001
            deadline = time.time() + 1.0

        def tick():
            if token != self._play_token or not self._waiting_playback:
                return
            remaining = deadline - time.time()
            if remaining <= 0:
                self._begin_playback(token, target, audio, info)
                return
            self.status_label.setText(
                f"再生準備中…（あと{math.ceil(remaining)}秒）")
            QTimer.singleShot(250, tick)

        tick()

    def on_resolved(self, info, token=None, throttle_fallback=False,
                    exclude_video_ids=None, exclude_audio_ids=None):
        if token is None:
            token = self._play_token
        if token != self._play_token:
            return
        # 取得の計測値は entries[0] への差し替え前に読んで取り除く
        extract_timing = None
        try:
            if isinstance(info, dict):
                extract_timing = info.pop("_yt_player_extract_timing", None)
        except Exception:  # noqa: BLE001
            extract_timing = None
        if info.get("entries"):  # プレイリスト等は先頭を再生
            entries = [e for e in info["entries"] if e]
            if entries:
                info = entries[0]
        self.current_info = info
        # 取得結果で確定したID・Shorts判定にURL欄と共有ボタンを合わせる
        # （プレイリストURLの先頭再生など、開始時にIDが無かった場合）
        self._sync_url_input()
        self._sync_share_button()
        self._refresh_video_row_views()  # URL再生等でも再生中表示を合わせる
        if info.get("duration"):
            self._known_duration = max(
                self._known_duration, float(info["duration"]))
        if throttle_fallback:
            video_ex = [str(x) for x in (exclude_video_ids or [])]
            audio_ex = [str(x) for x in (exclude_audio_ids or [])]
            _log("[yt-player] throttle fallback: excluding video=",
                  video_ex, "audio=", audio_ex)
        video, audio = yt_core.select_formats(
            info,
            quality_cap=int(self.settings.get("quality_cap", 1080)),
            codec_pref=self.settings.get("codec_pref", "vp9"),
            exclude_video_ids=exclude_video_ids,
            exclude_audio_ids=exclude_audio_ids)
        # 次に低速リトライが起きたときに除外できるよう、選んだIDを覚える
        self._current_video_format_id = (video or {}).get("format_id")
        self._current_audio_format_id = (audio or {}).get("format_id")
        # 切り分け用: 選んだ形式と音声候補をコンソールへ出す
        _proto, proto_desc = yt_core.resolve_video_proto(info)
        _log("[yt-player] video proto pref:", proto_desc)
        video_candidates = [
            f for f in info.get("formats") or []
            if f.get("vcodec") not in (None, "none") and f.get("url")]
        _log("[yt-player] video candidates:",
              f"{len(video_candidates)} total, first",
              [(f.get("format_id"), f.get("protocol"), f.get("vcodec"),
                f.get("height")) for f in video_candidates[:8]])
        _log("[yt-player] selected:",
              (video or {}).get("format_id"),
              (video or {}).get("protocol"),
              "/",
              (audio or {}).get("format_id"),
              (audio or {}).get("protocol"),
              (audio or {}).get("acodec"))
        _log("[yt-player] audio candidates:",
              [(f.get("format_id"), f.get("protocol"), f.get("acodec"))
               for f in info.get("formats") or []
               if f.get("acodec") not in (None, "none")
               and f.get("vcodec") in (None, "none")])
        headers = {}
        for fmt in (video, audio):
            if fmt and fmt.get("http_headers"):
                headers.update(fmt["http_headers"])
        # 切り分け用: 実際に送るHTTPヘッダーを出す。
        # CookieやAuthorization等の機密になりうる値は絶対に出さない。
        _secret_words = ("cookie", "authorization", "auth", "token",
                         "secret", "visitor")
        safe_headers = {
            k: ("<redacted>"
                if any(w in k.lower() for w in _secret_words) else v)
            for k, v in headers.items()}
        _log("[yt-player] http headers:", safe_headers)
        if headers.get("User-Agent"):
            try:
                self.player["user-agent"] = headers.pop("User-Agent")
            except Exception:  # noqa: BLE001
                pass
        if headers:
            try:
                self.player["http-header-fields"] = [
                    f"{k}: {v}" for k, v in headers.items()]
            except Exception:  # noqa: BLE001
                pass

        is_shorts = yt_core.is_shorts_entry(info) or \
            yt_core.is_shorts_url(info.get("webpage_url") or "")
        self._current_is_shorts = is_shorts
        self.player["loop-file"] = (
            "inf" if is_shorts and self.settings.get("shorts_loop") else "no")

        if video:
            target = video["url"]
        else:
            target = info.get("url") or info.get("webpage_url")
        if not target:
            self._throttle_retrying = False
            self.status_label.setText("再生できるストリームが見つかりませんでした。")
            return
        # 音声はEDLではなくaudio-fileで別に渡す。
        # EDLのdelay_open経由だと、たまに音声トラックが
        # 掴めず無音になることがあった。
        # audio-fileはファイル単位のオプションなので、プロパティへ
        # 先に書くのではなくloadfileのオプションとして渡す
        # （先書きだと読み込み時にリセットされ無音になる）。
        # TVHTML5等では広告スキップ待ちとして available_at（Unix秒）が
        # フォーマットに付く。その時刻より前にmpvで開くとHTTP 403に
        # なるため（mpv-player/mpv#18192）、時刻まで待ってから再生する。
        wait = yt_core.playback_wait_seconds(video, audio, info)
        # SABR起動を試みる間も壁時計は進む。フォールバック時は
        # この期限までの残りだけ待つ（待ちの二重適用を防ぐ）
        wait_deadline = time.time() + wait
        # SABR中継を使うかは待ちの適用前に決める。SABR経路では
        # available_at待ちをしない（直接URL経路だけの概念）
        self._fallback_target = target
        self._fallback_audio = audio
        use_sabr, sabr_reason, relay_dir, deno = (False, None, None, None)
        if not throttle_fallback:
            use_sabr, sabr_reason, relay_dir, deno = \
                self._sabr_decision(info)
        # 再生可能な全フォーマットのうち最も早い available_at が何秒後か。
        # 待ちが短い別形式を選べば速くなるかの判断材料（診断用）。
        try:
            min_at, min_n = yt_core.min_available_at_seconds(info)
            if min_at is None:
                min_text = "min_all_formats=none"
            else:
                min_text = f"min_all_formats={min_at:+.2f}s (n={min_n})"
        except Exception:  # noqa: BLE001
            min_text = "min_all_formats=none"
        _log("[yt-player] available_at:",
              "video=", (video or {}).get("available_at"),
              "audio=", (audio or {}).get("available_at"),
              "info=", info.get("available_at"),
              f"wait={wait:.2f} | {min_text}")
        # 取得〜待機までの計測（[yt-player] timing: で始まる行にまとめる）
        try:
            elapsed = None
            retried = False
            retry_elapsed = None
            retry_failed = False
            if isinstance(extract_timing, dict):
                elapsed = extract_timing.get("elapsed")
                retried = bool(extract_timing.get("retried"))
                retry_elapsed = extract_timing.get("retry_elapsed")
                retry_failed = bool(extract_timing.get("retry_failed"))
            extract_text = (f"{float(elapsed):.2f}s"
                            if elapsed is not None else "?s")
            if retried and retry_elapsed is not None:
                note = ("cookieless, failed" if retry_failed
                        else "cookieless")
                retry_text = f"+{float(retry_elapsed):.2f}s ({note})"
            elif retried:
                retry_text = "cookieless"
            else:
                retry_text = "none"
            since_click = (time.monotonic() - self._play_click_time
                           if self._play_click_time is not None else None)
            since_text = (f"{since_click:.2f}s"
                          if since_click is not None else "?s")
            _log(f"[yt-player] timing: extract={extract_text} "
                  f"(retry={retry_text}) | since_click={since_text} | "
                  f"ad_wait={yt_core.effective_ad_wait(wait, use_sabr):.2f}s | "
                  f"sabr={'on' if use_sabr else 'off'} | first_frame_pending")
        except Exception:  # noqa: BLE001
            pass
        # SABR中継を優先する。メタデータ・字幕・フォールバック形式は
        # 取得済みのinfoをそのまま使い、サイドカー起動に失敗したら
        # 追加取得なしで従来経路へ戻る（待ちは期限までの残りのみ）。
        # 先行起動済みサイドカーの扱い: 取得結果と動画IDが一致し
        # SABRを使う判定ならそのまま使う。ライブ判明・別動画・
        # 設定OFF等では捨てる（この場合は通常起動もしない）。
        prestart = self._sabr_prestart
        if prestart is not None and (
                prestart.get("token") != token or not use_sabr
                or prestart.get("video_id") != info.get("id")):
            _log("[yt-player] sabr prestart discarded:",
                  f"reason={sabr_reason or 'video_id_mismatch'}",
                  flush=True)
            self._abandon_sabr_prestart()
            prestart = None
        if use_sabr:
            start = self.pending_seek or 0.0
            self.status_label.setText("SABR中継を準備中…")

            def sabr_done(result):
                relay, ready = result
                self._begin_sabr_playback(
                    token, relay, ready, info, start)

            def sabr_failed(msg):
                if token != self._play_token:
                    return
                _warn_log("[yt-player] sabr relay failed:", msg,
                      "-> falling back to direct formats", flush=True)
                self._sabr_active = False
                remaining = yt_core.remaining_wait_seconds(wait_deadline)
                _warn_log("[yt-player] fallback ad_wait remaining:",
                      f"{remaining:.2f}s", flush=True)
                if remaining > 0:
                    self._waiting_playback = True
                    self._wait_then_play(
                        token, target, audio, info, remaining)
                else:
                    self._begin_playback(token, target, audio, info)

            if prestart is not None:
                # 並行起動の結果を使う。開始位置は先行起動時に
                # pending_seek（続きから再生位置）を渡し済み。
                start = prestart["start"]

                def prestart_continue(state):
                    if self._sabr_prestart is state:
                        self._sabr_prestart = None
                    if state["status"] == "ready":
                        sabr_done((state["relay"], state["ready"]))
                    else:
                        sabr_failed(state.get("error") or "不明なエラー")

                if prestart["status"] == "pending":
                    _log("[yt-player] sabr relay: waiting for prestart",
                          f"video_id={info.get('id')} start={start:.1f}s",
                          flush=True)
                    prestart["continuation"] = prestart_continue
                else:
                    prestart_continue(prestart)
            else:
                _log("[yt-player] sabr relay: starting",
                      f"video_id={info.get('id')} start={start:.1f}s",
                      flush=True)
                self.run_worker(
                    lambda: self._start_sabr_relay(
                        relay_dir, deno, info.get("id"), start),
                    sabr_done, sabr_failed)
        elif wait > 0:
            if sabr_reason:
                _log("[yt-player] sabr relay skipped:", sabr_reason,
                      flush=True)
            self._waiting_playback = True
            try:
                self.player.pause = True
            except Exception:  # noqa: BLE001
                pass
            self._wait_then_play(token, target, audio, info, wait)
        else:
            if sabr_reason:
                _log("[yt-player] sabr relay skipped:", sabr_reason,
                      flush=True)
            self._begin_playback(token, target, audio, info)
        self.panel.show_detail(info)
        if not self.music_mode:
            self.panel.tabs.setCurrentIndex(1)  # 詳細タブへ
        if self._current_is_music or self.music_mode:
            self._current_is_music = True
            self._apply_artwork_visibility()
            self._load_artwork(self.current_entry, info)
            if not info.get("is_live"):
                self._load_lyrics(info.get("id"))
            self._refresh_queue_ui()

        self.history.record(
            info.get("id"), info.get("title"),
            info.get("channel") or info.get("uploader"),
            info.get("webpage_url"),
            position=self.pending_seek,
            duration=info.get("duration") or 0,
            is_shorts=is_shorts, is_live=bool(info.get("is_live")),
            published=yt_core.published_from_info(
                info, getattr(self, "current_entry", None)))
        self._refresh_history()
        self._setup_subtitles(info)
        self._load_sponsor_segments()
        # ライブチャット: ライブはチャット取得を開始し通常コメントは
        # 出さない。アーカイブは通常コメント＋チャットリプレイ。
        # 判定が付かない動画は、コメント取得のnext応答にチャット入口が
        # あれば後からリプレイとして有効化する（_load_comments側）。
        chat_mode = yt_core.chat_mode_from_info(info)
        self._reset_chat(info.get("id"), chat_mode)
        if chat_mode == "live":
            self._comment_video_id = info.get("id")
            self.panel.comment_list.clear()
            self.panel.comment_more_btn.setVisible(False)
            self._start_live_chat(info.get("id"))
        else:
            self._load_comments(info.get("id"))
            if chat_mode == "replay":
                self._start_live_chat(info.get("id"))
        # Premium形式が見えたらPremium確定として記録する
        if self.logged_in and any(
                yt_core.is_premium_format(f)
                for f in info.get("formats") or []):
            if (self.account or {}).get("premium") is not True:
                self.account = dict(self.account or {})
                self.account["premium"] = True
                self._save_account_cache()
                self._update_login_ui()
        self._liked = None
        self._subscribed = None
        self._refresh_detail_buttons()
        if self.logged_in and info.get("id"):
            cookies = dict(self.cookies)
            brand_id = self._brand_account_id()
            video_id = info["id"]

            def state_done(state):
                if (self.current_info or {}).get("id") != video_id:
                    return
                self._liked = state.get("liked")
                self._subscribed = state.get("subscribed")
                self._refresh_detail_buttons()

            self.run_worker(
                lambda: fetch_video_state(
                    cookies, video_id,
                    brand_account_id=brand_id), state_done,
                lambda _msg: None)
            # 再生履歴の報告（取れた場合だけ。失敗しても再生は止めない）
            self.run_worker(
                lambda: report_playback(
                    cookies, video_id,
                    brand_account_id=brand_id),
                lambda _ok: None, lambda _msg: None)

    def _apply_subtitle_controls(self):
        """字幕の有無・取得状態に応じて字幕バーの有効/無効を反映する。"""
        state = yt_core.subtitle_control_state(
            has_video=self._subtitle_has_video,
            loading=self._subtitle_loading,
            track_count=len(self.subtitle_tracks),
            cue_count=len(self.cues),
            live_waiting=self._subtitle_live_waiting)
        self.lang_combo.setEnabled(state["lang_enabled"])
        self.cc_btn.setEnabled(state["cc_enabled"])
        self.subtitle_list_btn.setEnabled(state["list_enabled"])
        tooltip = state["tooltip"]
        self.lang_combo.setToolTip(
            tooltip or "字幕の言語を選ぶ")
        self.cc_btn.setToolTip(
            tooltip or "字幕の表示 / 非表示")
        self._sync_fs_cc_button()
        self.subtitle_list_btn.setToolTip(
            tooltip or "右パネル全体を字幕一覧にする / 戻す")
        # 字幕が無い・取れないことが確定したら、開いたままの字幕一覧は
        # 閉じる（無効化された「一覧」ボタンで戻れなくなるのを防ぐ）。
        # 取得中は閉じない（字幕が来たらそのまま一覧に反映される）。
        panel = getattr(self, "panel", None)
        if (panel is not None and panel.subtitle_list_mode
                and not self._subtitle_loading and not self.cues):
            self.set_subtitle_list_mode(False)
        # 状態文言は字幕ラベルに出す。字幕ありのときは空にして
        # tick側の現在字幕表示に任せる。CCを切っている間は出さない
        # （ただし字幕なし等の状態表示はCCのON/OFFによらず出す）。
        # 「字幕なし」だけは数秒出して消す（言語欄の表示とボタン
        # 無効化は残る）。同じ動画で再表示しないようキーで覚える。
        if state["status"] and state.get("status_transient"):
            key = self._subtitle_load_token
            if getattr(self, "_subtitle_none_shown_key", None) != key:
                self._subtitle_none_shown_key = key
                self._subtitle_status_generation += 1
                generation = self._subtitle_status_generation
                self.subtitle_label.setText(state["status"])

                def clear_status():
                    if generation != self._subtitle_status_generation:
                        return  # 動画・言語切替後の古いタイマーは捨てる
                    if self.subtitle_label.text() == state["status"]:
                        self.subtitle_label.setText("")

                QTimer.singleShot(
                    yt_core.SUBTITLE_NONE_STATUS_MS, clear_status)
        elif state["status"]:
            self._subtitle_status_generation += 1
            self.subtitle_label.setText(state["status"])
        elif not self.cues or not self.cc_on:
            self._subtitle_status_generation += 1
            self.subtitle_label.setText("")
        return state

    def _reset_subtitle_controls(self, has_video, loading=False):
        """動画切替・再生前・取得失敗時に字幕バーを初期状態へ戻す。"""
        self._subtitle_load_token += 1
        self._subtitle_none_shown_key = None
        self._subtitle_status_generation += 1
        self._subtitle_has_video = bool(has_video)
        self._subtitle_loading = bool(loading)
        self._subtitle_live_waiting = False
        self._subtitle_candidates = []
        self._subtitle_live_retries = 0
        self.cues = []
        self.subtitle_tracks = []
        state = yt_core.subtitle_control_state(
            has_video=has_video, loading=loading)
        self.lang_combo.blockSignals(True)
        self.lang_combo.clear()
        self.lang_combo.addItem(state["placeholder"] or "字幕なし", None)
        self.lang_combo.blockSignals(False)
        panel = getattr(self, "panel", None)
        if panel is not None and panel.subtitle_list_mode:
            panel.refresh_subtitle_list(self.cues)
        self._apply_subtitle_controls()

    def _setup_subtitles(self, info):
        self._subtitle_load_token += 1
        self._subtitle_none_shown_key = None
        self._subtitle_status_generation += 1
        self._subtitle_has_video = True
        self._subtitle_loading = False
        self._subtitle_live_waiting = False
        self._subtitle_candidates = []
        self._subtitle_live_retries = 0
        self.cues = []
        self.subtitle_label.setText("")
        if self.panel.subtitle_list_mode:
            self.panel.refresh_subtitle_list(self.cues)
        self.subtitle_tracks = yt_core.list_subtitle_tracks(info)
        self.lang_combo.blockSignals(True)
        self.lang_combo.clear()
        if not self.subtitle_tracks:
            self.lang_combo.addItem("字幕なし", None)
        for i, track in enumerate(self.subtitle_tracks):
            self.lang_combo.addItem(track.label, i)
        chosen = yt_core.choose_subtitle_track(
            self.subtitle_tracks,
            preferred_lang=self.settings.get("subtitle_lang", "ja"),
            original_lang=info.get("language"))
        if chosen is not None:
            self.lang_combo.setCurrentIndex(self.subtitle_tracks.index(chosen))
        self.lang_combo.blockSignals(False)
        if chosen is not None:
            # 選んだトラックが取れない場合の落とし先を用意する
            rest = [t for t in self.subtitle_tracks if t is not chosen]
            rest.sort(key=lambda t: (not t.auto, t.lang == "ja"))
            self._load_cues([chosen] + rest)
        else:
            # 字幕トラック自体が無い動画。言語・CC・一覧を無効化する
            self._apply_subtitle_controls()

    # ライブ字幕が後から来る場合の再取得（回数上限付き）
    _SUBTITLE_LIVE_RETRY_LIMIT = 15
    _SUBTITLE_LIVE_RETRY_MS = 20000

    def _maybe_retry_live_subtitles(self, token):
        """ライブで字幕本文がまだ空なら、間隔を空けて取り直す。

        到着したら _load_cues の完了側でボタンが有効化される。
        動画切替・言語切替（token変化）で古い再試行は捨てる。
        """
        info = self.current_info or {}
        if (not info.get("is_live") or not self._subtitle_candidates
                or self._subtitle_live_retries
                >= self._SUBTITLE_LIVE_RETRY_LIMIT):
            self._subtitle_live_waiting = False
            self._apply_subtitle_controls()
            return
        self._subtitle_live_waiting = True
        self._apply_subtitle_controls()
        video_id = info.get("id")
        candidates = list(self._subtitle_candidates)

        def retry():
            if token != self._subtitle_load_token or self.cues:
                return
            if (self.current_info or {}).get("id") != video_id:
                return
            self._subtitle_live_retries += 1
            self._subtitle_live_waiting = False
            self._load_cues(candidates, keep_retries=True)

        QTimer.singleShot(self._SUBTITLE_LIVE_RETRY_MS, retry)

    def _load_cues(self, candidates, keep_retries=False):
        if not isinstance(candidates, list):
            candidates = [candidates]
        self._subtitle_candidates = list(candidates)
        if not keep_retries:
            self._subtitle_live_retries = 0
        self._subtitle_load_token += 1
        token = self._subtitle_load_token
        self._subtitle_loading = True
        self._subtitle_live_waiting = False
        self._apply_subtitle_controls()

        def done(result):
            if token != self._subtitle_load_token:
                return  # 動画・言語切替後の古い結果は捨てる
            track, cues = result
            self._subtitle_loading = False
            self.cues = cues
            if cues:
                self._subtitle_live_waiting = False
                self.subtitle_label.setText("")
            if self.panel.subtitle_list_mode:
                self.panel.refresh_subtitle_list(self.cues)
            if track is not None and track in self.subtitle_tracks:
                self.lang_combo.blockSignals(True)
                self.lang_combo.setCurrentIndex(
                    self.subtitle_tracks.index(track))
                self.lang_combo.blockSignals(False)
            if cues:
                self._apply_subtitle_controls()
            else:
                self._maybe_retry_live_subtitles(token)

        def failed(_msg):
            if token != self._subtitle_load_token:
                return
            self._subtitle_loading = False
            self.cues = []
            self._maybe_retry_live_subtitles(token)

        self.run_worker(
            lambda: fetch_first_cues(candidates), done, failed)

    def on_subtitle_lang_changed(self):
        idx = self.lang_combo.currentData()
        if idx is None or idx >= len(self.subtitle_tracks):
            self.cues = []
            self._subtitle_loading = False
            self._subtitle_live_waiting = False
            self._apply_subtitle_controls()
            return
        self._load_cues(self.subtitle_tracks[idx])

    def _on_fs_cc_toggled(self, on):
        # 全画面右上オーバーレイのCCを字幕バーのCCへ反映する
        if self.cc_btn.isChecked() != on:
            self.cc_btn.setChecked(on)  # on_cc_toggled経由で同期される

    def _sync_fs_cc_button(self):
        overlay = getattr(self, "fs_overlay", None)
        if overlay is None:
            return
        btn = overlay.cc_btn
        btn.blockSignals(True)
        btn.setChecked(bool(self.cc_on))
        btn.setEnabled(self.cc_btn.isEnabled())
        btn.setToolTip(self.cc_btn.toolTip())
        btn.blockSignals(False)

    def on_cc_toggled(self, on):
        self.cc_on = bool(on)
        # 字幕バー／全画面どちらのCCから変えても次回起動へ引き継ぐ
        self.update_setting("cc_on", self.cc_on)
        self._sync_fs_cc_button()
        if not on:
            self._update_subtitle_overlay("")
        if not on:
            # 字幕なし等の状態表示は残し、現在字幕だけ消す
            self._apply_subtitle_controls()
        elif self.cues:
            self.subtitle_label.setText(
                yt_core.cue_at(self.cues, self._position()))

    # ---- 字幕一覧モード
    def set_subtitle_list_mode(self, on):
        if on and self.music_mode:
            on = False  # 字幕一覧とMusicは排他（歌詞がその役割）
        if on and not self.cues:
            on = False  # 字幕が無い・取得中は一覧を開けない
        if self.subtitle_list_btn.isChecked() != on:
            self.subtitle_list_btn.blockSignals(True)
            self.subtitle_list_btn.setChecked(on)
            self.subtitle_list_btn.blockSignals(False)
        if on:
            self.panel.show_subtitle_list(self.cues)
            self.panel.set_subtitle_current_row(
                yt_core.cue_row_at(self.cues, self._position()))
        else:
            self.panel.hide_subtitle_list()

    def on_subtitle_line_clicked(self, item):
        start = item.data(Qt.UserRole)
        if self.player is not None and start is not None:
            self._seek_to(float(start))

    # ---- SponsorBlock
    def set_sponsorblock_enabled(self, on):
        self.update_setting("sponsorblock_enabled", bool(on))
        self._load_sponsor_segments()

    def set_sponsorblock_category(self, category, on):
        cats = list(self.settings.get("sponsorblock_categories") or [])
        if on and category not in cats:
            cats.append(category)
        elif not on and category in cats:
            cats.remove(category)
        # 定義順にそろえて保存する
        cats = [c for c, _label in yt_core.SPONSORBLOCK_CATEGORIES
                if c in cats]
        self.update_setting("sponsorblock_categories", cats)
        self._load_sponsor_segments()

    def _load_sponsor_segments(self):
        self._sponsor_segments = []
        self._sponsor_skipped = set()
        info = self.current_info or {}
        video_id = info.get("id")
        if (not self.settings.get("sponsorblock_enabled", True)
                or not video_id or info.get("is_live")):
            return
        categories = list(
            self.settings.get("sponsorblock_categories") or [])

        def done(segments):
            if (self.current_info or {}).get("id") != video_id:
                return
            self._sponsor_segments = segments
            if segments:
                _log("[yt-player] sponsorblock segments:",
                      [(round(s.start, 1), round(s.end, 1), s.category)
                       for s in segments])

        self.run_worker(
            lambda: fetch_sponsor_segments(video_id, categories),
            done, lambda _msg: None)

    def _check_sponsor_skip(self, pos):
        if not self._sponsor_segments or self.player is None:
            return
        def key(seg):
            return seg.uuid or f"{seg.start}-{seg.end}-{seg.category}"

        # 区間より前へ戻ったら再びスキップできるようにする
        for seg in self._sponsor_segments:
            if pos < seg.start - 2.0:
                self._sponsor_skipped.discard(key(seg))
        seg = yt_core.sponsor_segment_at(self._sponsor_segments, pos)
        if seg is None or key(seg) in self._sponsor_skipped:
            return
        self._sponsor_skipped.add(key(seg))
        self._seek_to(seg.end + 0.05)
        self.status_label.setText(
            "SponsorBlock: "
            f"{yt_core.sponsorblock_category_label(seg.category)}区間を"
            f"スキップしました（{yt_core.format_time(seg.start)}–"
            f"{yt_core.format_time(seg.end)}）")

    # ---- 通常コメント
    def _load_comments(self, video_id, continuation=None, append=False):
        if not video_id:
            return
        self._comment_video_id = video_id
        if not append:
            self.panel.comment_list.clear()
            self._comment_continuation = None
            self.panel.comment_more_btn.setVisible(False)
            self.panel.comment_status.setText("コメントを取得中…")
        else:
            self.panel.comment_more_btn.setEnabled(False)
        cookies = dict(self.cookies) if self.logged_in else {}
        brand_id = self._brand_account_id()

        def done(result):
            if self._comment_video_id != video_id:
                return
            comments = result.get("comments") or []
            for comment in comments:
                item = QListWidgetItem(self._comment_item_text(comment))
                # 描画はデリゲートが辞書から行う（素テキストは予備）
                item.setData(Qt.UserRole + 2, dict(comment))
                self.panel.comment_list.addItem(item)
            self._comment_continuation = result.get("continuation")
            total = self.panel.comment_list.count()
            if total:
                self.panel.comment_status.setText(
                    f"コメント {total}件を表示中")
            else:
                self.panel.comment_status.setText(
                    "コメントがありません（無効化されている可能性）。")
            self.panel.comment_more_btn.setVisible(
                bool(self._comment_continuation))
            self.panel.comment_more_btn.setEnabled(True)
            # yt-dlp情報でアーカイブ判定が付かなかった動画でも、
            # next応答にチャット入口があればリプレイを有効化する
            entry = result.get("live_chat")
            if entry and self._chat_mode is None \
                    and self._chat_video_id == video_id:
                self._chat_mode = "replay" if entry.get("is_replay") \
                    else "live"
                self.panel.set_detail_chat_mode(self._chat_mode)
                self._begin_chat_with_entry(entry)

        def failed(msg):
            if self._comment_video_id != video_id:
                return
            self.panel.comment_status.setText(
                f"コメントを取得できませんでした: {msg}")
            self.panel.comment_more_btn.setVisible(
                bool(self._comment_continuation))
            self.panel.comment_more_btn.setEnabled(True)

        self.run_worker(
            lambda: fetch_comments(
                cookies, video_id, continuation,
                brand_account_id=brand_id),
            done, failed)

    @staticmethod
    def _comment_item_text(comment):
        head = comment.get("author") or "（名前なし）"
        meta = []
        if comment.get("is_creator"):
            meta.append("投稿者")
        if comment.get("pinned"):
            meta.append("固定")
        if comment.get("published"):
            meta.append(comment["published"])
        if comment.get("likes"):
            meta.append(f"高評価 {comment['likes']}")
        if comment.get("replies"):
            meta.append(f"返信 {comment['replies']}")
        if meta:
            head += "（" + " / ".join(meta) + "）"
        return f"{head}\n{comment.get('text') or ''}"

    def load_more_comments(self):
        if self._comment_video_id and self._comment_continuation:
            self._load_comments(self._comment_video_id,
                                self._comment_continuation, append=True)

    # ---- ライブチャット
    def _reset_chat(self, video_id, mode):
        self._chat_generation += 1
        self._chat_poll_timer.stop()
        self._chat_mode = mode
        self._chat_video_id = video_id
        self._chat_continuation = None
        self._chat_initial_continuation = None
        self._chat_seek_continuation = None
        self._chat_send_params = None
        self._chat_notice = ""
        self._chat_seen_ids = set()
        self._chat_history = []
        self._chat_pending = []
        self._chat_poll_inflight = False
        self._chat_replay_inflight = False
        self._chat_replay_exhausted = False
        self._chat_replay_retry_after = 0.0
        self._chat_failures = 0
        self._chat_cooldown_until = 0.0
        self._chat_sending = False
        self._chat_views = []
        self._chat_view_kind = None
        self._chat_banner_events = []
        self.panel.clear_chat()
        self.panel.set_chat_views([], None)
        self.panel.chat_input.clear()
        self.panel.set_detail_chat_mode(mode)
        self._refresh_chat_input()

    def _start_live_chat(self, video_id):
        """next応答からチャット入口を取り、ポーリング／リプレイを開始する。"""
        if not video_id:
            return
        generation = self._chat_generation
        cookies = dict(self.cookies) if self.logged_in else {}
        brand_id = self._brand_account_id()
        self.panel.chat_status.setText("チャットを取得中…")

        def done(entry):
            if generation != self._chat_generation:
                return
            if not entry:
                self.panel.chat_status.setText(
                    "この配信ではチャットが使えません"
                    "（無効化されている可能性があります）。")
                self._refresh_chat_input()
                return
            # 入口側の判定を優先する（ライブ終了直後等）
            mode = "replay" if entry.get("is_replay") else "live"
            if mode != self._chat_mode:
                self._chat_mode = mode
                self.panel.set_detail_chat_mode(mode)
                if mode == "replay" and \
                        self._comment_video_id == video_id and \
                        self.panel.comment_list.count() == 0:
                    self._load_comments(video_id)
            self._begin_chat_with_entry(entry)

        def failed(msg):
            if generation != self._chat_generation:
                return
            self.panel.chat_status.setText(
                f"チャットを取得できませんでした: {msg}")
            self._refresh_chat_input()

        self.run_worker(
            lambda: fetch_live_chat_entry(
                cookies, video_id, brand_account_id=brand_id),
            done, failed)

    def _chat_status_text(self):
        base = ("ライブチャット" if self._chat_mode == "live"
                else "チャットリプレイ")
        label = yt_core.chat_view_label(self._chat_view_kind)
        if label and len(self._chat_views) >= 2:
            return f"{base}（{label}）"
        return base

    def _refresh_chat_banner(self, position=None):
        """再生位置時点で有効な固定バナーを出す（無ければ消す）。

        表示時刻はメッセージと同じく少し先読みする
        （ライブ5秒／リプレイ2秒）ので、固定された瞬間に
        本文の流れとそろって出る。
        """
        if position is None:
            position = self._position()
        ahead = 5.0 if self._chat_mode == "live" else 2.0
        active = yt_core.banners_at(
            self._chat_banner_events, position + ahead)
        # 公式は固定1件まで。複数残っていたら最後の1件を出す
        self.panel.set_chat_banner(active[-1] if active else None)

    def _record_chat_banners(self, result, live):
        """応答の固定バナー追加／解除を履歴へ記録する。"""
        events = []
        for banner in result.get("banners") or []:
            offset = banner.get("offset")
            if offset is None and live:
                # 受信時点のライブ端を固定された時刻として覚える
                # （DVR巻き戻しでその時点より前では出さない）
                offset = max(self._duration(), self._position())
            events.append({"type": "add", "banner": banner,
                           "offset": offset})
        for removed in result.get("removed_banners") or []:
            offset = removed.get("offset")
            if offset is None and live:
                offset = max(self._duration(), self._position())
            events.append({"type": "remove",
                           "action_id": removed.get("action_id"),
                           "offset": offset})
        if events:
            self._chat_banner_events = yt_core.merge_banner_events(
                self._chat_banner_events, events)

    def _begin_chat_with_entry(self, entry):
        views = entry.get("views") or []
        if views:
            self._chat_views = views
        # ログイン後の取り直し等で入口を取り直しても、
        # ユーザーが選んだ表示（トップ／すべて）は保つ
        preferred = self._chat_view_kind
        token = yt_core.chat_view_continuation(views, preferred) \
            if preferred else None
        if token:
            self._chat_view_kind = preferred
        else:
            token = entry.get("continuation")
            self._chat_view_kind = yt_core.selected_chat_view(views)
        self.panel.set_chat_views(self._chat_views, self._chat_view_kind)
        self._chat_initial_continuation = token
        self._chat_continuation = token
        self._chat_send_params = entry.get("send_params")
        self._chat_notice = entry.get("notice") or ""
        # 入口時点で固定されている分（開始時刻不明なので
        # offsetなし＝最初から有効として記録する）。リプレイでは
        # 開始時刻が分からない入口バナーを全編に出さず、
        # リプレイ応答の追加／解除で追う
        if self._chat_mode == "live":
            self._record_chat_banners(
                {"banners": entry.get("banners") or []}, live=False)
        self._refresh_chat_banner()
        self._refresh_chat_input()
        if self._chat_mode == "replay":
            # 続きから再生の位置がまだmpvへ反映されていない場合がある
            self._fetch_replay_page(
                max(self._position(), self.pending_seek or 0.0))
        else:
            self._poll_live_chat()

    def _schedule_chat_poll(self, delay_ms):
        if self._chat_mode != "live" or self._closing:
            return
        generation = self._chat_generation
        self._chat_poll_timer.stop()
        self._chat_poll_timer.timeout.disconnect()
        self._chat_poll_timer.timeout.connect(
            lambda: self._poll_live_chat(generation))
        self._chat_poll_timer.start(max(0, int(delay_ms)))

    def _poll_live_chat(self, generation=None):
        if generation is None:
            generation = self._chat_generation
        if generation != self._chat_generation \
                or self._chat_mode != "live" \
                or not self._chat_continuation \
                or self._chat_poll_inflight or self._closing:
            return
        self._chat_poll_inflight = True
        continuation = self._chat_continuation
        cookies = dict(self.cookies) if self.logged_in else {}
        brand_id = self._brand_account_id()

        def done(result):
            self._chat_poll_inflight = False
            if generation != self._chat_generation:
                return
            self._chat_failures = 0
            self._apply_chat_result(result, live=True)
            if result.get("continuation"):
                self._chat_continuation = result["continuation"]
                self._schedule_chat_poll(
                    yt_core.chat_poll_delay_ms(result.get("timeout_ms")))
            else:
                self.panel.chat_status.setText(
                    "チャットは終了しました。")
                self._refresh_chat_input()

        def failed(msg):
            self._chat_poll_inflight = False
            if generation != self._chat_generation:
                return
            self._chat_failures += 1
            self.panel.chat_status.setText(
                f"チャット取得に失敗しました（再試行します）: {msg}")
            # 連続失敗時は間隔を伸ばす（上限60秒）
            delay = min(60000, 5000 * (2 ** min(self._chat_failures, 4)))
            self._schedule_chat_poll(delay)

        self.run_worker(
            lambda: fetch_live_chat(
                cookies, continuation,
                brand_account_id=brand_id),
            done, failed)

    def _fetch_replay_page(self, position, seek=False):
        """チャットリプレイを1ページ取る。seek時は位置指定で取り直す。"""
        if self._chat_mode != "replay" or self._chat_replay_inflight \
                or self._closing \
                or time.monotonic() < self._chat_replay_retry_after:
            return
        if seek:
            continuation = (self._chat_seek_continuation
                            or self._chat_initial_continuation)
            self._chat_replay_exhausted = False
        else:
            continuation = self._chat_continuation
        if not continuation or self._chat_replay_exhausted:
            return
        generation = self._chat_generation
        self._chat_replay_inflight = True
        cookies = dict(self.cookies) if self.logged_in else {}
        brand_id = self._brand_account_id()
        offset_ms = int(max(0.0, position) * 1000)

        def done(result):
            self._chat_replay_inflight = False
            if generation != self._chat_generation:
                return
            if result.get("seek_continuation"):
                self._chat_seek_continuation = \
                    result["seek_continuation"]
            if result.get("continuation"):
                self._chat_continuation = result["continuation"]
            else:
                self._chat_replay_exhausted = True
            self._apply_chat_result(result, live=False)
            self._release_pending_chat(self._position())

        def failed(msg):
            self._chat_replay_inflight = False
            if generation != self._chat_generation:
                return
            # 失敗直後にtickから叩き続けないよう間隔を空ける
            self._chat_replay_retry_after = time.monotonic() + 15.0
            self.panel.chat_status.setText(
                f"チャットリプレイを取得できませんでした: {msg}")

        self.run_worker(
            lambda: fetch_live_chat(
                cookies, continuation, replay=True,
                player_offset_ms=offset_ms,
                brand_account_id=brand_id),
            done, failed)

    def _apply_chat_result(self, result, live):
        if result.get("send_params"):
            self._chat_send_params = result["send_params"]
        if result.get("notice"):
            self._chat_notice = result["notice"]
        if result.get("views"):
            # 切り替え直後の応答で選択肢（トークン）が更新される。
            # 現在の表示種別はユーザーの選択を正とする
            self._chat_views = result["views"]
            if self._chat_view_kind is None:
                self._chat_view_kind = yt_core.selected_chat_view(
                    self._chat_views)
            self.panel.set_chat_views(
                self._chat_views, self._chat_view_kind)
        self._record_chat_banners(result, live=live)
        self.panel.remove_chat_items(
            result.get("removed_ids"), result.get("removed_author_ids"))
        if result.get("removed_ids") or result.get("removed_author_ids"):
            removed = set(result.get("removed_ids") or [])
            authors = set(result.get("removed_author_ids") or [])
            self._chat_history = [
                m for m in self._chat_history
                if m.get("id") not in removed
                and m.get("author_id") not in authors]
            self._chat_pending = [
                m for m in self._chat_pending
                if m.get("id") not in removed
                and m.get("author_id") not in authors]
        new_messages = []
        for message in result.get("messages") or []:
            message_id = message.get("id")
            if message_id and message_id in self._chat_seen_ids:
                continue
            if message_id:
                self._chat_seen_ids.add(message_id)
            if live and message.get("offset") is None:
                # DVR巻き戻し追従用に、受信時点のライブ端を
                # そのメッセージの配信内時刻として覚える
                message = dict(message)
                message["offset"] = max(
                    self._duration(), self._position())
            new_messages.append(message)
        self._chat_history.extend(new_messages)
        # 長時間配信でも際限なく持たない
        if len(self._chat_history) > 2000:
            self._chat_history = self._chat_history[-2000:]
        self._chat_pending.extend(new_messages)
        self.panel.chat_status.setText(self._chat_status_text())
        self._refresh_chat_input()
        self._refresh_chat_banner()
        self._release_pending_chat(self._position())

    def _release_pending_chat(self, position):
        """再生位置までに表示すべきチャットを出す（DVR/リプレイ追従）。"""
        if not self._chat_pending:
            return
        due, rest = yt_core.replay_due_messages(
            self._chat_pending, position,
            ahead=5.0 if self._chat_mode == "live" else 2.0)
        self._chat_pending = rest
        if due:
            self.panel.append_chat_items(
                [self._chat_item(message) for message in due])

    def _rebuild_chat_at(self, position):
        """シーク後に、保持している履歴からその位置までの表示へ戻す。"""
        self.panel.clear_chat()
        self._chat_pending = [
            m for m in self._chat_history
            if m.get("offset") is not None and m["offset"] > position + 2.0]
        shown = [m for m in self._chat_history
                 if m.get("offset") is None
                 or m["offset"] <= position + 2.0]
        self.panel.append_chat_items(
            [self._chat_item(m) for m in shown[-500:]])
        self.panel.chat_status.setText(self._chat_status_text())
        # 固定バナーもその時点の状態へ戻す
        self._refresh_chat_banner(position)
        self._refresh_chat_input()

    @staticmethod
    def _chat_item(message):
        # 表示（名前・役割・金額・絵文字の色分け）はパネル側の
        # ChatItemDelegate がメッセージ辞書から描く
        return message

    def _chat_tick(self, position):
        """on_tickから呼ばれるチャットの追従処理（軽い処理だけ）。"""
        if self._chat_mode is None or self._closing:
            return
        self._release_pending_chat(position)
        # DVR遅延待ちの固定バナーを、再生位置が追いついたら出す
        # （同じ内容ならパネル側で描き直さない）
        if self._chat_banner_events:
            self._refresh_chat_banner(position)
        if self._chat_mode == "replay" \
                and not self._chat_replay_exhausted \
                and not self._chat_replay_inflight:
            # 先の分が30秒分を切ったら次ページを先読みする
            ahead = [m["offset"] for m in self._chat_pending
                     if m.get("offset") is not None]
            if not ahead or max(ahead) < position + 30.0:
                self._fetch_replay_page(position)
        if self._chat_cooldown_until:
            self._refresh_chat_input()

    def _on_chat_seek(self, target_pos):
        """明示シーク時のチャット追従。"""
        if self._chat_mode is None:
            return
        if self._chat_mode == "replay":
            known = [m["offset"] for m in self._chat_history
                     if m.get("offset") is not None]
            if known and min(known) - 5.0 <= target_pos <= max(known):
                self._rebuild_chat_at(target_pos)
            else:
                # 保持範囲外は位置指定で取り直す。固定バナーの履歴は
                # 残し、その時点の状態を先に出す（取り直し応答に
                # 追加／解除があればそちらで更新される）
                self._chat_history = []
                self._chat_pending = []
                self._chat_seen_ids = set()
                self.panel.clear_chat()
                self._refresh_chat_banner(target_pos)
                self._fetch_replay_page(target_pos, seek=True)
        else:
            # ライブDVR: 保持している履歴の範囲なら表示を戻す。
            # ライブ端へ戻る場合は遅延待ちを全部出す。
            self._rebuild_chat_at(target_pos)

    def on_chat_view_changed(self, kind):
        """トップチャット／すべてのチャット切り替え。

        公式と同じく、選択肢の reload continuation で読み直す。
        表示中のメッセージは入れ替えるが、投稿用params・低速モード
        の待ち・固定バナーの履歴はそのまま保つ。
        """
        if self._chat_mode is None or not kind \
                or kind == self._chat_view_kind:
            self.panel.set_chat_views(
                self._chat_views, self._chat_view_kind)
            return
        token = yt_core.chat_view_continuation(self._chat_views, kind)
        if not token:
            self.panel.set_chat_views(
                self._chat_views, self._chat_view_kind)
            return
        # 旧表示の取得中応答・ポーリングを捨てる
        self._chat_generation += 1
        self._chat_poll_timer.stop()
        self._chat_poll_inflight = False
        self._chat_replay_inflight = False
        self._chat_view_kind = kind
        self._chat_initial_continuation = token
        self._chat_continuation = token
        self._chat_seek_continuation = None
        self._chat_history = []
        self._chat_pending = []
        self._chat_seen_ids = set()
        self._chat_failures = 0
        self._chat_replay_exhausted = False
        self._chat_replay_retry_after = 0.0
        self.panel.clear_chat()
        self.panel.set_chat_views(self._chat_views, kind)
        self._refresh_chat_banner()
        self.panel.chat_status.setText(
            f"{yt_core.chat_view_label(kind)}に切り替え中…")
        self._refresh_chat_input()
        if self._chat_mode == "replay":
            # 現在位置から取り直す（seek用トークンは捨てたので
            # 切り替え先の入口トークン＋位置指定になる）
            self._fetch_replay_page(self._position(), seek=True)
        else:
            self._poll_live_chat()

    def _maybe_restart_chat_after_login(self):
        """未ログインで始めたライブチャットは、ログイン後に取り直す。

        投稿用paramsはログイン済み応答にしか含まれないため。
        既に表示した分はIDで重複排除される。
        """
        if self.logged_in and self._chat_mode == "live" \
                and self._chat_video_id \
                and not self._chat_send_params:
            self._start_live_chat(self._chat_video_id)

    def _restart_identity_bound_views(self):
        """ブランド切替後、旧チャンネルのトークンを持つ表示を取り直す。

        ライブチャットは投稿用params・continuation・表示済み分を
        捨てて入口から取り直す（旧paramsのまま新IDで投稿しない
        ため）。通常コメントも継続トークンを捨てて読み直す。
        """
        if self._chat_video_id and self._chat_mode:
            video_id = self._chat_video_id
            mode = self._chat_mode
            self._reset_chat(video_id, mode)
            self._start_live_chat(video_id)
        if self._comment_video_id and self._chat_mode != "live":
            self._load_comments(self._comment_video_id)

    def _refresh_chat_input(self):
        if not hasattr(self, "panel"):
            return
        remaining = max(0.0, self._chat_cooldown_until - time.monotonic())
        if remaining <= 0:
            self._chat_cooldown_until = 0.0
        enabled, reason = yt_core.chat_send_state(
            self.logged_in, self._chat_mode, self._chat_send_params,
            notice=self._chat_notice, cooldown_remaining=remaining,
            sending=self._chat_sending)
        self.panel.chat_input.setEnabled(enabled)
        self.panel.chat_send_btn.setEnabled(enabled)
        self.panel.chat_notice.setText(reason)
        self.panel.chat_notice.setVisible(bool(reason))

    def on_chat_send(self):
        text = self.panel.chat_input.text().strip()
        if not text or self._chat_sending:
            return
        if not self.logged_in:
            self.require_login("ライブチャットへの投稿")
            return
        if self._chat_mode != "live" or not self._chat_send_params:
            self._refresh_chat_input()
            return
        generation = self._chat_generation
        params = self._chat_send_params
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        self._chat_sending = True
        self._refresh_chat_input()

        def done(message):
            self._chat_sending = False
            if generation != self._chat_generation:
                return
            self.panel.chat_input.clear()
            slow = yt_core.slow_mode_seconds(self._chat_notice)
            if slow:
                self._chat_cooldown_until = time.monotonic() + slow
            if message:
                # 自分の投稿はDVR巻き戻し中でもすぐ見せる
                message = dict(message)
                message["offset"] = self._position()
                self._apply_chat_result(
                    {"messages": [message]}, live=True)
            self._refresh_chat_input()

        def failed(msg):
            self._chat_sending = False
            if generation != self._chat_generation:
                return
            self._refresh_chat_input()
            QMessageBox.warning(
                self, "ライブチャット",
                f"投稿に失敗しました。\n{msg}\n\n"
                "低速モードやメンバー／登録者限定などの制限の"
                "可能性があります。")

        self.run_worker(
            lambda: send_live_chat(
                cookies, params, text,
                brand_account_id=brand_id), done, failed)

    def toggle_pause(self):
        if self.player is None or self._waiting_playback:
            return
        try:
            self.player.pause = not self.player.pause
        except Exception:  # noqa: BLE001  # core shutdown後等
            return
        self._sync_play_button()

    def on_seek_released(self):
        self._seeking = False
        if self.player is None:
            return
        duration = self._duration()
        if duration:
            self._seek_to(duration * self.seek_slider.value() / 1000.0)

    def on_volume_changed(self, value):
        if self.player is not None:
            self.player.volume = value
        self.update_setting("volume", int(value))

    def on_speed_changed(self):
        speed = float(self.speed_combo.currentData())
        if self.player is not None:
            self.player.speed = speed
        self.update_setting("speed", speed)

    def toggle_fullscreen(self):
        """動画だけ全画面（nico-player寄せ）。

        上部バー・右パネル・操作バー・字幕バー本体・ステータスは
        全部隠し、字幕on/off（CC）だけ「戻す」と同じ右上半透明
        オーバーレイに残す。字幕本文は下部オーバーレイで出す。
        マウスが止まったらオーバーレイとカーソルを隠す。
        """
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self._was_maximized_before_fs = self.isMaximized()
            self.top_bar.setVisible(False)
            self.subtitle_bar.setVisible(False)
            self.ctrl_bar.setVisible(False)
            self.status_label.setVisible(False)
            if not self.panel.detached:
                self.panel.setVisible(False)
            self._root_layout.setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
            self._sync_fs_cc_button()
            QTimer.singleShot(80, self._fs_mouse_activity)
            if self.cc_on and self.cues:
                self._update_subtitle_overlay(
                    yt_core.cue_at(self.cues, self._position()))
        else:
            self._fs_idle_timer.stop()
            self.fs_overlay.hide()
            self.title_overlay.hide()
            self.subtitle_overlay.hide()
            self._set_fs_cursor_hidden(False)
            self._root_layout.setContentsMargins(4, 4, 4, 4)
            self.top_bar.setVisible(True)
            self.subtitle_bar.setVisible(True)
            self.ctrl_bar.setVisible(True)
            self.status_label.setVisible(True)
            if not self.panel.detached:
                self.panel.setVisible(True)
            # ジャケット⇔動画切り替えボタンの表示を戻す
            self.artwork_btn.setVisible(
                bool(getattr(self, "_current_is_music", False)))
            if self._was_maximized_before_fs:
                self.showMaximized()
            else:
                self.showNormal()

    def _fs_screen_geometry(self):
        screen = self.screen()
        return screen.geometry() if screen is not None else self.geometry()

    def _position_fs_overlays(self):
        scr = self._fs_screen_geometry()
        self.fs_overlay.adjustSize()
        self.fs_overlay.move(
            scr.right() - self.fs_overlay.width() - 18, scr.top() + 18)
        # タイトルは動画エリア左上（nico-playerと同じ）
        rect = QRect(self.video_wrap.mapToGlobal(QPoint(0, 0)),
                     self.video_wrap.size())
        title = str((self.current_info or {}).get("title")
                    or (self.current_entry or {}).get("title") or "")
        idle = time.monotonic() - self._fs_last_mouse_at
        show_title = yt_core.title_overlay_should_show(
            fullscreen=self._fullscreen, has_title=bool(title.strip()),
            cursor_in_video=rect.contains(QCursor.pos()),
            idle_seconds=idle)
        if show_title:
            self.title_overlay.set_text(
                title, max_width=int(rect.width() * 0.8) - 24)
            self.title_overlay.move(rect.x() + 12, rect.y() + 12)
            self.title_overlay.show()
            self.title_overlay.raise_()
        else:
            self.title_overlay.hide()
        self._position_subtitle_overlay()

    def _position_subtitle_overlay(self):
        if not self.subtitle_overlay.isVisible():
            return
        scr = self._fs_screen_geometry()
        ov = self.subtitle_overlay
        ov.adjustSize()
        ov.move(scr.center().x() - ov.width() // 2,
                scr.bottom() - ov.height() - 36)
        ov.raise_()

    def _update_subtitle_overlay(self, text):
        """全画面中の字幕本文を下部オーバーレイへ出す。"""
        overlay = getattr(self, "subtitle_overlay", None)
        if overlay is None:
            return
        if not self._fullscreen or not self.cc_on or not str(text or "").strip():
            overlay.hide()
            return
        scr = self._fs_screen_geometry()
        overlay.set_text(text, max_width=int(scr.width() * 0.85))
        overlay.show()
        self._position_subtitle_overlay()

    def _set_fs_cursor_hidden(self, hidden):
        for widget in (self, self.video_container, self.artwork_label):
            if hidden:
                widget.setCursor(Qt.BlankCursor)
            else:
                widget.unsetCursor()

    def _fs_mouse_activity(self):
        if not self._fullscreen:
            return
        self._fs_last_mouse_at = time.monotonic()
        self._set_fs_cursor_hidden(False)
        self._position_fs_overlays()
        self.fs_overlay.show()
        self.fs_overlay.raise_()
        # ジャケット⇔動画切り替えもマウスが動いている間だけ出す
        if getattr(self, "_current_is_music", False):
            self.artwork_btn.setVisible(True)
            self.artwork_btn.raise_()
        self._fs_idle_timer.start(
            int(yt_core.FULLSCREEN_OVERLAY_IDLE_SECONDS * 1000))

    def _fs_idle_timeout(self):
        if not self._fullscreen:
            return
        idle = time.monotonic() - self._fs_last_mouse_at
        if yt_core.fullscreen_overlay_visible(
                fullscreen=True, idle_seconds=idle):
            # まだ止まっていない（タイマーの取りこぼし）なら張り直す
            self._fs_idle_timer.start(500)
            return
        self.fs_overlay.hide()
        self.title_overlay.hide()
        self.artwork_btn.setVisible(False)
        self._set_fs_cursor_hidden(True)

    def keyPressEvent(self, event):
        # 通常はアプリ全体のeventFilterで処理済み。ここへ来た分だけ
        # 同じ判定で拾う（消費済みキーはここへ来ないので二重にならない）
        if not self._handle_playback_key(event, self):
            super().keyPressEvent(event)

    def on_chapter_clicked(self, item):
        if self.player is not None:
            self._seek_to(float(item.data(Qt.UserRole)))

    def _duration(self):
        # 通常動画はyt-dlpが知っている尺を最初から使う。
        # mpv側の尺は読み込みに合わせて伸びて見えるため。
        info = self.current_info or {}
        if not info.get("is_live") and self._known_duration:
            return self._known_duration
        if self.player is None:
            return 0.0
        try:
            return float(self.player.duration or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _position(self):
        if self.player is None:
            return 0.0
        try:
            raw = float(self.player.time_pos or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0
        if self._sabr_active:
            if self._sabr_rebased is None:
                detected = yt_core.sabr_detect_rebased(
                    raw, self._sabr_start_offset)
                if detected is not None:
                    self._sabr_rebased = detected
                    _log("[yt-player] sabr position:",
                          f"raw={raw:.1f} offset="
                          f"{self._sabr_start_offset:.1f} "
                          f"rebased={detected}", flush=True)
            return yt_core.sabr_position(
                raw, self._sabr_start_offset, self._sabr_rebased)
        return raw

    def on_tick(self):
        # 終了処理中・mpv core shutdown 後はプロパティ参照で
        # ShutdownError になるため、タイマーを止めた上でここでも弾く。
        if self._closing or self.player is None \
                or self.current_info is None:
            return
        if self._waiting_playback:
            return
        duration = self._duration()
        pos = self._position()
        # 最初の映像までの計測: 読み込み開始後に再生位置が0より大きくなった
        # 最初のtickで1回だけ出す（on_tick は250ms刻みなので±0.25秒の誤差あり）。
        # play_entry のたびに状態をリセットし、古い計測値は出さない。
        try:
            if (not self._first_frame_logged
                    and self._play_load_start is not None and pos > 0):
                self._first_frame_logged = True
                now_m = time.monotonic()
                load_s = now_m - self._play_load_start
                if self._play_click_time is not None:
                    click_s = now_m - self._play_click_time
                    _log(f"[yt-player] timing: "
                          f"load→first_frame={load_s:.2f}s | "
                          f"click→first_frame={click_s:.2f}s")
                else:
                    _log(f"[yt-player] timing: "
                          f"load→first_frame={load_s:.2f}s")
        except Exception:  # noqa: BLE001
            pass
        # 続きから再生のシークは尺が取れてから一度だけ
        mpv_duration = 0.0
        try:
            mpv_duration = float(self.player.duration or 0.0)
        except Exception:  # noqa: BLE001
            pass
        if self.pending_seek and mpv_duration and not self._sabr_active:
            try:
                self.player.seek(self.pending_seek, reference="absolute")
            except Exception:  # noqa: BLE001  # core shutdown 後等
                return
            self._on_chat_seek(self.pending_seek)
            self.pending_seek = 0.0
        # 音声URLが403等で開けないと、無音のまま進んだり同じ場所で
        # 止まったりする。コーデック未取得、または再生位置が6秒以上
        # 進まなければ、次の音声候補で読み直す。
        now = time.monotonic()
        if abs(pos - self._last_pos) > 0.25:
            self._last_pos = pos
            self._last_pos_time = now
        # バッファリング待ち（paused_for_cache）中は、読み込みに時間が
        # かかっただけの状態を音声URLの死亡（stalled）と誤判定しない。
        # 一時停止中も切り替えない。判定は yt_core.is_audio_stalled。
        try:
            paused = bool(self.player.pause)
        except Exception:  # noqa: BLE001
            paused = False
        # SABR張り替え等でこちら側が止めた場合もアイコンを合わせる
        # （状態が変わったときだけ描き直すのでtickで呼んでも軽い）
        self._sync_play_button()
        try:
            paused_for_cache = bool(self.player.paused_for_cache)
        except Exception:  # noqa: BLE001
            paused_for_cache = False
        stalled = yt_core.is_audio_stalled(
            now - self._last_pos_time, paused=paused,
            paused_for_cache=paused_for_cache)
        if (self._current_target and not self._throttle_retrying
                and not self._sabr_active):
            # 極低速スロットリング（通信速度が50KB/s未満）なら、音声候補の
            # 切り替えより前に、手元の info から別フォーマットへ1回だけ
            # 即座に切り替えて復旧を試す（再取得しないので0秒）。
            # 音声候補が残り0個でも試せるよう、候補数とは別に判定する。
            if stalled and not self._throttle_retry_done:
                diag = self._mpv_diag()
                cd = diag.get("demuxer_cache_state") or {}
                if yt_core.is_throttled(
                        diag.get("cache_speed"), cd.get("raw_input_rate")):
                    if self._retry_for_throttle(pos, diag):
                        return
            if (self._audio_candidate_index + 1
                    < len(self._audio_candidates)
                    and (stalled or pos > self._audio_retry_pos + 4)):
                try:
                    audio_codec = self.player.audio_codec
                except Exception:  # noqa: BLE001
                    audio_codec = None
                if stalled or not audio_codec:
                    reason = "stalled" if stalled else "no_codec"
                    if self._switch_audio_candidate(
                            reason, stalled=stalled, pos=pos, now=now):
                        return
        is_live = bool(self.current_info.get("is_live"))
        seekable = True
        try:
            seekable = bool(self.player.seekable)
        except Exception:  # noqa: BLE001
            pass
        # DVR不可のライブ等ではシークバー全体をグレーアウト
        self.seek_slider.setEnabled(seekable and duration > 0)
        if duration and not self._seeking:
            self.seek_slider.setValue(int(pos / duration * 1000))
        if is_live:
            # 遅れ秒数はセグメント到着で数秒揺れるため、単一閾値だと
            # 表示/非表示がちらつく。ヒステリシス＋平滑化で判定する。
            behind = max(duration - pos, 0)
            shown_behind, self._live_behind_state = (
                yt_core.update_live_behind(self._live_behind_state, behind))
            self.time_label.setText(
                f"ライブ（{yt_core.format_time(round(shown_behind))}遅れ）"
                if shown_behind is not None else "ライブ")
        else:
            self._live_behind_state = None
            self.time_label.setText(
                f"{yt_core.format_time(pos)} / {yt_core.format_time(duration)}")
        try:
            eof = bool(self.player.eof_reached)
        except Exception:  # noqa: BLE001
            eof = False
        if yt_core.sabr_shorts_loop_due(
                sabr_active=self._sabr_active,
                restarting=self._sabr_restarting,
                is_shorts=getattr(self, "_current_is_shorts", False),
                loop_enabled=self.settings.get("shorts_loop"),
                eof_reached=eof):
            _log("[yt-player] sabr shorts loop: restarting relay",
                  flush=True)
            self._restart_sabr_at(0.0)
            return
        if duration and pos < duration - 2.0:
            # 終端から離れたら次のEOFをまた処理できるようにする
            # （リピートで先頭へ戻った直後の再発火防止の解除）
            self._eof_handled = False
        if (eof and not self._eof_handled and not is_live
                and duration and pos > duration - 2.0):
            self._eof_handled = True
            self._on_queue_eof()
            return
        if not paused:
            self._check_sponsor_skip(pos)
        self._chat_tick(pos)
        if self._lyrics and self._lyrics.get("timed"):
            self.panel.set_lyric_current_row(
                yt_core.lyric_index_at(self._lyrics["lines"], pos))
        if self.cc_on and self.cues and not self._subtitle_loading:
            cue = yt_core.cue_at(self.cues, pos)
            self.subtitle_label.setText(cue)
            self._update_subtitle_overlay(cue)
        if self.panel.subtitle_list_mode and self.cues:
            self.panel.set_subtitle_current_row(
                yt_core.cue_row_at(self.cues, pos))
        # 履歴の再生位置を定期保存（約5秒ごと）
        self._pos_save_counter += 1
        if self._pos_save_counter >= 20:
            self._pos_save_counter = 0
            self._save_position()

    # ---- 極低速スロットリング時の自動復旧
    def _retry_for_throttle(self, pos, diag=None):
        """極低速スロットリングを検知したら、手元の info から別フォーマットへ
        即座に切り替える（0秒・ネットワーク再取得なし）。

        最初に取得した current_info には映像・音声の候補がすべて入っている。
        直前に使っていた format_id を除外して選び直し、その場で再生し直す。
        1再生につき最大1回（_throttle_retry_done）に制限する。
        別フォーマットが取れなければ False を返し、既存の音声候補切り替えへ
        フォールバックさせる。URL・Cookie等の機密はログに出さない。
        """
        if self.player is None or self.current_info is None:
            return False
        if self._sabr_active:
            return False
        if self._throttle_retry_done:
            return False
        self._throttle_retry_done = True
        info = self.current_info
        # 直前に使っていた映像・音声の format_id を除外して、
        # 同じ低速経路へ戻らないようにする。
        exclude_video_ids = ([self._current_video_format_id]
                             if self._current_video_format_id else [])
        exclude_audio_ids = ([self._current_audio_format_id]
                             if self._current_audio_format_id else [])
        diag = diag or {}
        cd = diag.get("demuxer_cache_state") or {}
        _log("[yt-player] throttle detected:",
              f"cache_speed={diag.get('cache_speed')}",
              f"raw_input_rate={cd.get('raw_input_rate')}",
              f"pos={pos:.2f}",
              "-> switching format locally (0s)", flush=True)
        # 同期処理の間だけ on_tick の音声切替や on_audio_error_403 を止める。
        # ネットワーク再取得をしないので終了時に必ず False に戻す。
        self._throttle_retrying = True
        try:
            video, audio = yt_core.select_formats(
                info,
                quality_cap=int(self.settings.get("quality_cap", 1080)),
                codec_pref=self.settings.get("codec_pref", "vp9"),
                exclude_video_ids=exclude_video_ids,
                exclude_audio_ids=exclude_audio_ids)
            video_ex = [str(x) for x in exclude_video_ids]
            audio_ex = [str(x) for x in exclude_audio_ids]
            _log("[yt-player] throttle fallback:",
                  f"excluding video={video_ex} audio={audio_ex}",
                  "-> selected:",
                  (video or {}).get("format_id"),
                  (video or {}).get("protocol"), "/",
                  (audio or {}).get("format_id"),
                  (audio or {}).get("protocol"),
                  (audio or {}).get("acodec"), flush=True)
            new_video_id = (video or {}).get("format_id")
            new_audio_id = (audio or {}).get("format_id")
            changed = (
                (new_video_id is not None
                 and str(new_video_id) != str(self._current_video_format_id))
                or (new_audio_id is not None
                    and str(new_audio_id)
                    != str(self._current_audio_format_id)))
            if not video or not video.get("url") or not changed:
                # 別フォーマットが残っていない場合は、既存の音声候補
                # 切り替えへフォールバックさせる。
                _log("[yt-player] throttle fallback:",
                      "no other format available -> audio candidate fallback",
                      flush=True)
                return False
            self.status_label.setText(
                "低速のため別画質/形式に切り替えています…")
            target = video["url"]
            audio_url = audio["url"] if audio else None
            prev_audio_id = self._current_audio_format_id
            self._current_target = target
            self._current_audio_url = audio_url
            self._current_video_format_id = new_video_id
            self._current_audio_format_id = new_audio_id
            # 音声候補の並びも選んだ音声を先頭にし、直前の音声は除いて
            # 作り直す（同じ候補を選び直さないように）。一体型に切り替えた
            # 場合は別音声なし。
            if audio:
                all_cands = yt_core.audio_candidates(info)
                chosen = [c for c in all_cands
                          if str(c.get("format_id")) == str(new_audio_id)]
                if not chosen:
                    chosen = [audio]
                rest = [c for c in all_cands
                        if str(c.get("format_id")) != str(new_audio_id)
                        and str(c.get("format_id"))
                        != str(prev_audio_id)]
                self._audio_candidates = chosen + rest
                self._audio_candidate_index = 0
            else:
                self._audio_candidates = []
                self._audio_candidate_index = 0
            now = time.monotonic()
            self._audio_retry_pos = pos
            self._audio_403_last_switch = now
            # 直後に連続で stalled が発火しないよう最終位置を更新する
            self._last_pos = pos
            self._last_pos_time = now
            if pos > 3.0:
                self.pending_seek = pos
            self._play_target(target, audio_url)
            self.player.pause = False
            self.status_label.setText(info.get("title") or "")
            return True
        finally:
            self._throttle_retrying = False

    # ---- 音声候補の切り替え（403 / 停止 / コーデック未取得）
    def _switch_audio_candidate(self, reason, stalled=False, pos=None,
                                now=None):
        """今の音声候補を捨て、次の候補で読み直す。切り替えたらTrue。"""
        if self._sabr_active:
            return False
        if self.player is None or not self._current_target:
            return False
        if self._audio_candidate_index + 1 >= len(self._audio_candidates):
            return False
        if now is None:
            now = time.monotonic()
        if pos is None:
            pos = self._position()
        try:
            audio_codec = self.player.audio_codec
        except Exception:  # noqa: BLE001
            audio_codec = None
        failed = self._audio_candidates[self._audio_candidate_index]
        self._audio_candidate_index += 1
        candidate = self._audio_candidates[self._audio_candidate_index]
        self._current_audio_url = candidate.get("url")
        self._audio_retry_pos = pos
        self._audio_403_last_switch = now
        self._last_pos = pos
        self._last_pos_time = now
        _log("[yt-player] audio switch:",
              f"reason={reason}",
              f"format_id={failed.get('format_id')}",
              f"acodec={failed.get('acodec')}",
              f"next_format_id={candidate.get('format_id')}",
              f"next_acodec={candidate.get('acodec')}",
              f"stalled={stalled}",
              f"audio_codec={audio_codec}",
              f"pos={pos:.2f}")
        # 切り替え（読み直し）で状態が消える前に、止まった瞬間のmpv内部状態を残す
        diag = self._mpv_diag()
        _log("[yt-player] mpv state:",
              f"paused_for_cache={diag['paused_for_cache']}",
              f"core_idle={diag['core_idle']}",
              f"eof_reached={diag['eof_reached']}",
              f"cache_dur={diag['cache_dur']}")
        _log("[yt-player] mpv tracks:", diag["tracks"])
        cd = diag.get("demuxer_cache_state") or {}
        _log("[yt-player] mpv diag2:",
              f"pause={diag['pause']}",
              f"cache_speed={diag['cache_speed']}",
              f"raw_input_rate={cd.get('raw_input_rate')}",
              f"fw_bytes={cd.get('fw_bytes')}",
              f"underrun={cd.get('underrun')}",
              f"eof={cd.get('eof')}",
              f"cache_end={cd.get('cache_end')}",
              f"reader_pts={cd.get('reader_pts')}",
              f"video_codec={diag['video_codec']}",
              f"audio_codec={diag['audio_codec']}",
              f"net={diag['demuxer_via_network']}")
        # 開始直後（数秒以内）なら頭から再生し直す。
        # 続きから再生の保留中シークがあればそれは残す。
        if pos > 3.0:
            self.pending_seek = pos
        self._play_target(self._current_target, self._current_audio_url)
        self.player.pause = False
        return True

    def on_audio_error_403(self, message):
        """mpvログでHTTP 403を検知したら次の音声候補へ切り替える。"""
        if self.player is None or self.current_info is None:
            return
        if self._waiting_playback:
            return
        if self._throttle_retrying:
            # 低速リトライでURLを取り直している最中は切替を重ねない
            _log("[yt-player] audio switch skipped:",
                  "reason=throttle retry in progress")
            return
        now = time.monotonic()
        if now - self._audio_403_last_switch < _AUDIO_403_COOLDOWN:
            _log("[yt-player] audio switch skipped:",
                  "reason=403 cooldown",
                  f"elapsed={now - self._audio_403_last_switch:.2f}")
            return
        if self._switch_audio_candidate("403", stalled=False, now=now):
            return
        _log("[yt-player] audio switch skipped:",
              "reason=403 no next candidate",
              f"pos={self._position():.2f}",
              f"message={message!r}")

    def _save_position(self):
        if self.current_info and self.player is not None:
            pos = self._position()
            if pos > 0:
                self.history.update_position(
                    self.current_info.get("id"), pos, self._duration() or None)

    # ---- Musicモード
    def set_music_mode(self, on):
        """右パネル全体をMusic／動画で切り替える。再生は止めない。"""
        on = bool(on)
        if not on and self.music_mode:
            # Musicを離れたらホームの続き読み込み状態をリセットする
            # （戻ったときに初回ページから取り直す。取得中の応答も捨てる）
            self._reset_music_home_state(clear_list=True)
        self.music_mode = on
        if on and self.panel.subtitle_list_mode:
            # 字幕一覧とMusicは排他。字幕一覧を閉じてから切り替える
            self.set_subtitle_list_mode(False)
        self.panel.set_music_mode(on)
        if on and not self._music_home_loaded:
            self.load_music_home()
        if on and self.panel.music_tabs.currentIndex() == 3 \
                and self._music_library_section is None:
            self.load_music_library("liked")

    def on_music_tab_changed(self, index):
        # ライブラリタブを初めて開いたら自動で高評価を取得する
        # （初期文言だけ残って未ログインに見える状態を避ける）
        if index == 3 and self._music_library_section is None:
            self.load_music_library("liked")

    def _music_cookies(self):
        return dict(self.cookies) if self.logged_in else None

    def _fill_music_list(self, list_widget, entries, shelf_headers=False):
        list_widget.clear()
        return self._append_music_items(
            list_widget, entries, shelf_headers=shelf_headers)

    def _append_music_items(self, list_widget, entries,
                            shelf_headers=False, last_shelf=None):
        """entriesをリスト末尾へ足し、最後の棚見出しを返す。

        続き読み込みで前ページと同じ棚が続く場合は見出しを繰り返さない。
        """
        for entry in entries:
            if shelf_headers and entry.get("shelf") \
                    and entry["shelf"] != last_shelf:
                last_shelf = entry["shelf"]
                header = QListWidgetItem(last_shelf)
                header.setFlags(Qt.ItemIsEnabled)
                f = QFont()
                f.setBold(True)
                header.setFont(f)
                header.setSizeHint(QSize(0, 26))
                list_widget.addItem(header)
            item = QListWidgetItem(yt_core.music_entry_label(entry))
            item.setData(Qt.UserRole, entry)
            parts = yt_core.video_row_parts(entry)
            item.setData(ROW_PARTS_ROLE, parts)
            item.setToolTip(parts["tooltip"])
            item.setIcon(self.thumb_loader.placeholder())
            list_widget.addItem(item)
            self.thumb_loader.queue(item, entry)
        return last_shelf

    @staticmethod
    def _list_entries(list_widget):
        entries = []
        for i in range(list_widget.count()):
            entry = list_widget.item(i).data(Qt.UserRole)
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    # ---- Musicホーム（続き読み込み付き）
    def _reset_music_home_state(self, clear_list=False):
        """ホームの続き読み込み状態を捨てる（取得中の応答も無効化）。"""
        self._music_home_generation = \
            getattr(self, "_music_home_generation", 0) + 1
        self._music_home_loaded = False
        self._music_home_entries = []
        self._music_home_continuation = None
        self._music_home_loading = False
        self._music_home_last_shelf = None
        self._music_home_retry_after = 0.0
        panel = getattr(self, "panel", None)
        btn = getattr(panel, "music_home_more_btn", None)
        if btn is not None:
            btn.setVisible(False)
            btn.setEnabled(True)
            btn.setText("もっと見る（続きを読み込む）")
        if clear_list and panel is not None:
            panel.music_home_list.clear()
            panel.music_home_status.setText("Musicホームは未取得です。")

    def _update_music_home_more_btn(self):
        btn = self.panel.music_home_more_btn
        btn.setVisible(bool(self._music_home_continuation))
        btn.setEnabled(not self._music_home_loading)
        btn.setText("続きを取得中…" if self._music_home_loading
                    else "もっと見る（続きを読み込む）")

    def load_music_home(self):
        """初回ページを取り直す（再読み込みでも続き状態はリセット）。"""
        self._reset_music_home_state()
        generation = self._music_home_generation
        self._music_home_loaded = True
        self._music_home_loading = True
        self.panel.music_home_status.setText("Musicホームを取得中…")
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(page):
            if generation != self._music_home_generation:
                return
            self._music_home_loading = False
            self._music_home_entries = list(page["items"])
            self._music_home_continuation = page["continuation"]
            self._music_home_last_shelf = self._fill_music_list(
                self.panel.music_home_list, self._music_home_entries,
                shelf_headers=True)
            self.panel.music_home_status.setText(
                yt_core.music_home_status_text(
                    len(self._music_home_entries),
                    bool(self._music_home_continuation)))
            self._update_music_home_more_btn()

        def failed(msg):
            if generation != self._music_home_generation:
                return
            self._music_home_loading = False
            self._music_home_loaded = False
            self._music_home_continuation = None
            self.panel.music_home_status.setText(
                f"Musicホームの取得に失敗しました。\n{msg}")
            self._update_music_home_more_btn()

        self.run_worker(
            lambda: fetch_music_home(
                cookies, brand_account_id=brand_id), done, failed)

    def load_more_music_home(self):
        """continuationで続きページを取得して末尾へ足す。

        失敗したらトークンを残し、「もっと見る」で再試行できる。
        """
        token = self._music_home_continuation
        if not token or self._music_home_loading or not self.music_mode:
            return
        generation = self._music_home_generation
        self._music_home_loading = True
        self.panel.music_home_status.setText(
            f"おすすめ: {len(self._music_home_entries)}件"
            "（続きを取得中…）")
        self._update_music_home_more_btn()
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(page):
            if generation != self._music_home_generation:
                return
            self._music_home_loading = False
            fresh = yt_core.new_music_entries(
                self._music_home_entries, page["items"])
            self._music_home_entries.extend(fresh)
            self._music_home_last_shelf = self._append_music_items(
                self.panel.music_home_list, fresh, shelf_headers=True,
                last_shelf=self._music_home_last_shelf)
            self._music_home_continuation = \
                yt_core.next_music_home_continuation(
                    token, page["continuation"])
            self.panel.music_home_status.setText(
                yt_core.music_home_status_text(
                    len(self._music_home_entries),
                    bool(self._music_home_continuation),
                    added=len(fresh)))
            self._update_music_home_more_btn()
            if fresh and self._music_home_continuation:
                # 追加後もまだ末尾近くなら続けて取る
                # （レイアウト更新後にスクロール位置で判定する）
                QTimer.singleShot(
                    0, lambda: generation
                    == self._music_home_generation
                    and self._maybe_load_more_music_home())

        def failed(msg):
            if generation != self._music_home_generation:
                return
            self._music_home_loading = False
            # トークンは残す。「もっと見る」で即再試行でき、スクロール
            # での自動再試行は少し待ってから（失敗の連打防止）
            self._music_home_retry_after = time.monotonic() + 5.0
            self.panel.music_home_status.setText(
                f"おすすめ: {len(self._music_home_entries)}件\n"
                f"続きの取得に失敗しました。"
                f"「もっと見る」で再試行できます。\n{msg}")
            self._update_music_home_more_btn()

        self.run_worker(
            lambda: fetch_music_home(
                cookies, continuation=token,
                brand_account_id=brand_id),
            done, failed)

    def on_music_home_scrolled(self, value):
        self._maybe_load_more_music_home(value)

    def _maybe_load_more_music_home(self, value=None):
        """末尾近くまでスクロールしていたら続きを自動取得する。"""
        if not getattr(self, "music_mode", False):
            return
        bar = self.panel.music_home_list.verticalScrollBar()
        if value is None:
            value = bar.value()
        if yt_core.music_home_should_load_more(
                value, bar.maximum(), bar.pageStep(),
                bool(getattr(self, "_music_home_continuation", None)),
                getattr(self, "_music_home_loading", False),
                now=time.monotonic(),
                retry_after=getattr(
                    self, "_music_home_retry_after", 0.0)):
            self.load_more_music_home()

    def on_panel_search(self):
        """常設検索バーからの検索。モードで検索先を切り替える。"""
        query = self.panel.panel_search_input.text().strip()
        if not query:
            return
        route = yt_core.search_bar_route(
            music_mode=self.music_mode,
            subtitle_list_mode=self.panel.subtitle_list_mode)
        if route["kind"] == "music":
            self.on_music_search()
        else:
            if route["close_subtitle_list"]:
                self.set_subtitle_list_mode(False)
            self.on_search()

    def on_music_search(self):
        query = self.panel.panel_search_input.text().strip()
        if not query:
            return
        # コレクション表示中でも検索タブへ移って結果を見せる
        self.panel.music_stack.setCurrentIndex(0)
        self.panel.music_tabs.setCurrentIndex(
            yt_core.search_bar_route(music_mode=True)["tab_index"])
        filter_key = self.panel.music_search_filter.currentData() or "all"
        self.panel.music_search_status.setText("検索中…")
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(result):
            entries, note = result
            self._fill_music_list(self.panel.music_search_list, entries)
            self.panel.music_search_status.setText(
                (note + "\n" if note else "") + f"{len(entries)}件")

        self.run_worker(
            lambda: fetch_music_search(
                cookies, query, filter_key,
                brand_account_id=brand_id),
            done,
            lambda msg: self.panel.music_search_status.setText(
                f"検索失敗: {msg}"))

    def load_music_library(self, section):
        self._music_library_section = section
        for key, btn in self.panel.music_library_buttons.items():
            btn.setChecked(key == section)
        labels = {"liked": "高評価した音楽", "albums": "アルバム",
                  "artists": "アーティスト", "playlists": "プレイリスト",
                  "history": "履歴"}
        label = labels.get(section, section)
        if not self.logged_in:
            if section == "history":
                # 未ログイン時は手元履歴で代替する
                entries = []
                for item_data in self.history.items:
                    entry = dict(item_data)
                    entry.setdefault("kind", "video")
                    entries.append(entry)
                self._fill_music_list(
                    self.panel.music_library_list, entries)
                self.panel.music_library_status.setText(
                    f"履歴（手元保存）: {len(entries)}件")
            else:
                self.panel.music_library_list.clear()
                self.panel.music_library_status.setText(
                    f"{label}はログイン連携後に表示されます。\n"
                    "マイページの「ログイン」から連携してください。")
            return
        self.panel.music_library_status.setText(f"{label}を取得中…")
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(result):
            if self._music_library_section != section:
                return
            entries, notice = result
            self._fill_music_list(self.panel.music_library_list, entries)
            if entries:
                self.panel.music_library_status.setText(
                    f"{label}: {len(entries)}件")
            elif notice:
                self.panel.music_library_status.setText(
                    f"{label}を取得できませんでした。\n"
                    f"Music側の案内: {notice}\n"
                    "ログイン済みでもこの表示の場合は、Music側で"
                    "ログインが認識されていない可能性があります。")
            else:
                self.panel.music_library_status.setText(
                    f"{label}は空でした。")

        def failed(msg):
            if self._music_library_section != section:
                return
            self.panel.music_library_status.setText(
                f"{label}の取得に失敗しました。\n{msg}")
            if "HTTP 401" in msg or "HTTP 403" in msg:
                self._mark_expired()

        self.run_worker(
            lambda: fetch_music_library(
                cookies, section, brand_account_id=brand_id),
            done, failed)

    def on_music_item_clicked(self, list_widget, item):
        entry = item.data(Qt.UserRole)
        if not isinstance(entry, dict):
            return
        kind = entry.get("kind")
        if kind in ("song", "video") or entry.get("video_id"):
            entries = [e for e in self._list_entries(list_widget)
                       if e.get("video_id") or e.get("id")]
            playable = [e for e in entries
                        if e.get("kind") in ("song", "video", None)
                        and (e.get("video_id") or e.get("id"))]
            self.play_from_list(playable, entry, origin="music")
        elif entry.get("browse_id") or entry.get("playlist_id"):
            browse_id = entry.get("browse_id") or \
                f"VL{entry['playlist_id']}"
            self.open_music_collection(entry.get("title") or "", browse_id)

    def open_music_collection(self, title, browse_id):
        if self.panel.music_stack.currentIndex() == 1:
            self._collection_stack.append(
                (self._collection_title, self._collection_browse_id))
        self._collection_title = title
        self._collection_browse_id = browse_id
        self._collection_entries = []
        self.panel.show_music_collection(title)
        self.panel.collection_list.clear()
        self.panel.collection_status.setText("取得中…")
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(page):
            if getattr(self, "_collection_browse_id", None) != browse_id:
                return
            self._collection_entries = page["items"]
            if page["title"]:
                self._collection_title = page["title"]
            self.panel.show_music_collection(
                self._collection_title, page["subtitle"])
            self._fill_music_list(
                self.panel.collection_list, page["items"],
                shelf_headers=True)
            self.panel.collection_status.setText(
                f"{len(page['items'])}件" if page["items"] else
                "中身を取得できませんでした（空の応答）。")

        def failed(msg):
            if getattr(self, "_collection_browse_id", None) != browse_id:
                return
            self.panel.collection_status.setText(
                f"取得に失敗しました。\n{msg}")

        self.run_worker(
            lambda: fetch_music_collection(
                cookies, browse_id, brand_account_id=brand_id),
            done, failed)

    def close_music_collection(self):
        if self._collection_stack:
            title, browse_id = self._collection_stack.pop()
            # 戻り先を開き直す（スタックへ積み直さないよう一旦隠す）
            self.panel.hide_music_collection()
            self.open_music_collection(title, browse_id)
        else:
            self.panel.hide_music_collection()

    def play_collection(self, shuffle=False):
        playable = [e for e in self._collection_entries
                    if e.get("kind") in ("song", "video")
                    and e.get("video_id")]
        if not playable:
            self.notice("再生できる曲がありません。")
            return
        self.set_shuffle(shuffle)
        self.panel.shuffle_btn.setChecked(shuffle)
        first = playable[random.randrange(len(playable))] if shuffle \
            else playable[0]
        self.play_from_list(playable, first, origin="music")

    # ---- キュー（連続再生はリスト内だけ。関連自動再生はしない）
    def play_from_list(self, entries, entry, resume=False,
                       origin="browse"):
        entries = [e for e in entries if e and (e.get("id")
                                                 or e.get("video_id"))]
        if entry not in entries:
            entries = [entry] + entries
        self.queue_entries = entries
        self.queue_index = entries.index(entry)
        self.queue_origin = origin
        self._refresh_queue_ui()
        self.play_entry(entry, resume=resume)

    def play_list_item(self, list_widget, item, resume=False,
                       origin="browse"):
        """動画リストのクリック。リスト全体をキューにする。

        origin はキューの出どころ（再生リストは "playlist"、
        おすすめ・検索・履歴・登録新着は既定の "browse"）。
        連続再生「自動」では明示的リストだけ次へ進む。
        """
        entry = item.data(Qt.UserRole)
        if not isinstance(entry, dict) or not entry.get("id"):
            return
        entries = [e for e in self._list_entries(list_widget)
                   if e.get("id")]
        self.play_from_list(entries, entry, resume=resume, origin=origin)

    def _refresh_queue_ui(self):
        panel = self.panel
        panel.queue_list.clear()
        for i, entry in enumerate(self.queue_entries):
            label = yt_core.music_entry_label(entry) \
                if entry.get("kind") else yt_core.entry_label(entry)
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, entry)
            item.setData(Qt.UserRole + 1, i)
            parts = yt_core.video_row_parts(entry)
            item.setData(ROW_PARTS_ROLE, parts)
            item.setData(ROW_NOW_PLAYING_ROLE, i == self.queue_index)
            item.setToolTip(parts["tooltip"])
            item.setIcon(self.thumb_loader.placeholder())
            panel.queue_list.addItem(item)
            self.thumb_loader.queue(item, entry)
        if self.queue_entries:
            panel.queue_list.setCurrentRow(max(0, self.queue_index))
            panel.queue_status.setText(
                f"キュー: {len(self.queue_entries)}件"
                f"（{self.queue_index + 1}件目）")
        else:
            panel.queue_status.setText("キューは空です。")
        entry = self.current_entry or {}
        if self.queue_entries and 0 <= self.queue_index < len(
                self.queue_entries):
            entry = self.queue_entries[self.queue_index]
        if entry.get("title"):
            artist = entry.get("artist") or entry.get("channel") or ""
            panel.music_now_title.setText(
                entry["title"] + (f"\n{artist}" if artist else ""))
        repeat_labels = {"off": "リピート: オフ", "all": "リピート: 全体",
                         "one": "リピート: 1曲"}
        panel.repeat_btn.setText(repeat_labels.get(
            self.queue_repeat, "リピート: オフ"))
        if panel.shuffle_btn.isChecked() != self.queue_shuffle:
            panel.shuffle_btn.blockSignals(True)
            panel.shuffle_btn.setChecked(self.queue_shuffle)
            panel.shuffle_btn.blockSignals(False)
        # 操作バーのリピートアイコンも同じ状態に合わせる
        self._sync_repeat_button()

    def set_shuffle(self, on):
        self.queue_shuffle = bool(on)
        self._refresh_queue_ui()

    def cycle_repeat(self):
        order = ("off", "all", "one")
        idx = order.index(self.queue_repeat) \
            if self.queue_repeat in order else 0
        self.queue_repeat = order[(idx + 1) % len(order)]
        self._refresh_queue_ui()

    def play_queue_step(self, direction):
        nxt = yt_core.queue_next_index(
            len(self.queue_entries), self.queue_index,
            repeat=self.queue_repeat if direction > 0 else
            ("all" if self.queue_repeat == "all" else "off"),
            shuffle=self.queue_shuffle, rand=random.random(),
            direction=direction)
        if nxt is None:
            self.status_label.setText(
                "キューの最後です。" if direction > 0 else "キューの先頭です。")
            return
        self.queue_index = nxt
        self._refresh_queue_ui()
        self.play_entry(self.queue_entries[nxt])

    def on_queue_clicked(self, item):
        index = item.data(Qt.UserRole + 1)
        if index is None or not (0 <= index < len(self.queue_entries)):
            return
        self.queue_index = index
        self._refresh_queue_ui()
        self.play_entry(self.queue_entries[index])

    def _on_queue_eof(self):
        """曲／動画の終了時。キュー内だけ次へ進む。

        キューが無い単体再生でも、操作バーのリピート（全体／1曲）が
        オンなら今の1本を繰り返す。mpvのloop-fileは使わない
        （SABR中継は1回限りのストリームで干渉するため）。
        Shortsループが優先で、その場合はここでは何もしない。
        """
        action = yt_core.eof_repeat_action(
            queue_length=len(self.queue_entries),
            repeat=self.queue_repeat,
            is_shorts=getattr(self, "_current_is_shorts", False),
            shorts_loop=bool(self.settings.get("shorts_loop")),
            sabr_active=self._sabr_active,
            continuous=yt_core.continuous_allowed(
                yt_core.continuous_mode_from_settings(self.settings),
                getattr(self, "queue_origin", None)))
        if action == "restart_relay":
            if self._sabr_restarting:
                return
            _log("[yt-player] repeat: restarting sabr relay",
                  flush=True)
            self._restart_sabr_at(0.0)
            return
        if action == "seek_zero":
            # _eof_handledは立てたままにする（位置が先頭へ戻るまで
            # tickごとにシークを繰り返さない。解除はon_tick側）
            self._seek_to(0.0)
            try:
                self.player.pause = False
            except Exception:  # noqa: BLE001
                pass
            self._sync_play_button()
            return
        if action != "queue":
            if action is None and self.queue_entries and not \
                    yt_core.continuous_allowed(
                        yt_core.continuous_mode_from_settings(
                            self.settings),
                        getattr(self, "queue_origin", None)):
                self.status_label.setText(
                    "連続再生の対象外のため、ここで止まりました。")
            return
        nxt = yt_core.queue_next_index(
            len(self.queue_entries), self.queue_index,
            repeat=self.queue_repeat, shuffle=self.queue_shuffle,
            rand=random.random(), direction=1)
        if nxt is None:
            self.status_label.setText("キューの再生が終わりました。")
            return
        self.queue_index = nxt
        self._refresh_queue_ui()
        self.play_entry(self.queue_entries[nxt])

    # ---- ジャケット／動画切り替えと歌詞
    def toggle_artwork(self):
        self._show_artwork = not self._show_artwork
        self._apply_artwork_visibility()

    def _apply_artwork_visibility(self):
        show = self._show_artwork and self._current_is_music
        self.video_stack.setCurrentIndex(1 if show else 0)
        self.artwork_btn.setText("▶ 動画" if show else "♪ 曲")
        self.artwork_btn.setVisible(self._current_is_music)
        self.artwork_btn.raise_()
        if show:
            self._refresh_artwork_pixmap()

    def _refresh_artwork_pixmap(self):
        if self._artwork_pixmap is None:
            return
        size = self.artwork_label.size()
        if size.width() < 10 or size.height() < 10:
            return
        self.artwork_label.setPixmap(self._artwork_pixmap.scaled(
            size, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _load_artwork(self, entry, info):
        url = (entry or {}).get("thumbnail") or (info or {}).get(
            "thumbnail")
        if not url and (info or {}).get("thumbnails"):
            thumbs = [t for t in info["thumbnails"] if t.get("url")]
            if thumbs:
                url = max(thumbs, key=lambda t: t.get("width") or 0)["url"]
        if not url:
            video_id = (info or {}).get("id") or (entry or {}).get("id")
            if video_id:
                url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        if not url or url == self._artwork_url:
            return
        self._artwork_url = url
        # 小さいサムネイルURLは大きめ表示用に差し替える
        big_url = re.sub(r"=w\d+-h\d+", "=w1080-h1080", url)

        def done(data):
            if self._artwork_url != url:
                return
            pixmap = QPixmap()
            if pixmap.loadFromData(data):
                self._artwork_pixmap = pixmap
                self._refresh_artwork_pixmap()

        self.run_worker(lambda: fetch_artwork(big_url), done,
                        lambda _msg: None)

    def _load_lyrics(self, video_id):
        if not video_id or video_id == self._lyrics_video_id:
            return
        self._lyrics_video_id = video_id
        self._lyrics = None
        self.panel.lyrics_status.setText("歌詞を取得中…")
        cookies = self._music_cookies()
        brand_id = self._brand_account_id()

        def done(lyrics):
            if self._lyrics_video_id != video_id:
                return
            self._lyrics = lyrics
            self.panel.set_lyrics(lyrics)

        self.run_worker(
            lambda: fetch_music_lyrics(
                cookies, video_id, brand_account_id=brand_id), done,
            lambda _msg: done(None))

    def on_lyric_clicked(self, item):
        start = item.data(Qt.UserRole)
        if start is not None and self.player is not None:
            self._seek_to(float(start))

    # ---- ホーム / リスト / 登録（公式）
    def _make_video_item(self, list_widget, entry, extra=""):
        """サムネイル付きの動画リスト行を作る（読み込みは非同期）。

        extraはメタ行の末尾に足す短い注記（履歴の「○○から」等）。
        """
        label = yt_core.entry_label(entry)
        if extra:
            label += f"（{extra}）"
        item = QListWidgetItem(label)
        item.setData(Qt.UserRole, entry)
        parts = yt_core.video_row_parts(entry, extra=extra)
        item.setData(ROW_PARTS_ROLE, parts)
        item.setToolTip(parts["tooltip"])
        item.setIcon(self.thumb_loader.placeholder())
        list_widget.addItem(item)
        self.thumb_loader.queue(item, entry)
        return item

    def _fill_video_list(self, list_widget, entries):
        list_widget.clear()
        for entry in entries:
            self._make_video_item(list_widget, entry)

    def load_home(self, shorts=False):
        if not self.logged_in:
            self._update_login_ui()
            return
        kind = "Shortsのおすすめ" if shorts else "おすすめ"
        self.panel.home_status.setText(f"{kind}を取得中…")
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()

        def done(entries):
            self._fill_video_list(self.panel.home_list, entries)
            self.panel.home_status.setText(
                f"{kind}: {len(entries)}件" if entries else
                f"{kind}を取得できませんでした（空の応答）。")

        def failed(msg):
            self.panel.home_status.setText(
                f"{kind}の取得に失敗しました。\n{msg}")
            if "HTTP 401" in msg or "HTTP 403" in msg:
                self._mark_expired()

        self.run_worker(
            lambda: fetch_home(
                cookies, shorts, brand_account_id=brand_id),
            done, failed)

    def load_my_playlists(self):
        if not self.logged_in:
            self._update_login_ui()
            return
        self.panel.lists_status.setText("再生リストを取得中…")
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()

        def done(playlists):
            self.panel.playlists_list.clear()
            for pl in playlists:
                label = pl["title"]
                if pl.get("count_text"):
                    label += f"（{pl['count_text']}）"
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, pl)
                self.panel.playlists_list.addItem(item)
            self.panel.lists_status.setText(
                f"再生リスト: {len(playlists)}件"
                "（クリックで中身を表示、右クリックで編集・削除）")

        self.run_worker(lambda: fetch_my_playlists(
                cookies, brand_account_id=brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "再生リストの取得"))

    def load_playlist_videos(self, playlist):
        if not playlist or not self.require_login("再生リストの表示"):
            return
        self._shown_playlist_id = playlist["id"]
        self.panel.playlist_videos_label.setText(
            f"{playlist['title']} を取得中…")
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        pid = playlist["id"]

        def done(entries):
            self._fill_video_list(self.panel.playlist_videos_list, entries)
            self.panel.playlist_videos_label.setText(
                f"{playlist['title']}: {len(entries)}件")
            if pid == "WL":
                self.watch_later_ids = {e["id"] for e in entries}

        self.run_worker(
            lambda: fetch_playlist_videos(
                cookies, pid, brand_account_id=brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "再生リストの中身の取得"))

    def load_subscriptions_feed(self):
        if not self.require_login("公式の登録チャンネル新着の表示"):
            return
        self.panel.feed_label.setText("新着（公式の登録チャンネル）取得中…")
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()

        def done(entries):
            self._fill_video_list(self.panel.feed_list, entries)
            self.panel.feed_label.setText(
                f"新着（公式の登録チャンネル）: {len(entries)}件")

        self.run_worker(lambda: fetch_subscriptions_feed(
                cookies, brand_account_id=brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "登録チャンネル新着の取得"))

    # ---- リスト行の見た目（VideoRowDelegate）
    def style_video_list(self, list_widget):
        """動画／Musicリストにカスタム行デリゲートを付ける。

        デリゲートは全リストで1つを共有し、表示中の行だけ描くので
        大量行でも行ウィジェットのような重さにならない。
        """
        delegate = getattr(self, "_video_row_delegate", None)
        if delegate is None:
            delegate = VideoRowDelegate(
                lambda: self.settings.get("theme", "dark") != "light",
                self._current_row_video_id, parent=self)
            self._video_row_delegate = delegate
        list_widget.setItemDelegate(delegate)
        list_widget.setIconSize(QSize(THUMB_W, THUMB_H))
        list_widget.setWordWrap(False)
        list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        list_widget.setMouseTracking(True)  # ホバー背景のため
        list_widget.setSpacing(0)
        return list_widget

    def _current_row_video_id(self):
        video_id = (self.current_info or {}).get("id")
        if video_id:
            return video_id
        return yt_core.entry_video_id(self.current_entry)

    def _refresh_video_row_views(self):
        """再生中表示・テーマ変更を全動画リストへ反映する。"""
        panel = getattr(self, "panel", None)
        if panel is None:
            return
        for attr in ("home_list", "search_list", "history_list",
                     "playlist_videos_list", "feed_list",
                     "music_home_list", "music_search_list",
                     "music_library_list", "collection_list",
                     "queue_list"):
            list_widget = getattr(panel, attr, None)
            if list_widget is not None:
                list_widget.viewport().update()

    # ---- 書き込み系（登録・高評価・あとで見る・再生リスト追加）
    def attach_video_menu(self, list_widget):
        list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        list_widget.customContextMenuRequested.connect(
            lambda pos, lw=list_widget: self._show_video_menu(lw, pos))

    def _show_video_menu(self, list_widget, pos):
        item = list_widget.itemAt(pos)
        if not item:
            return
        entry = item.data(Qt.UserRole)
        if not isinstance(entry, dict) or not entry.get("id"):
            return
        menu = QMenu(list_widget)
        in_wl = entry["id"] in self.watch_later_ids
        wl_action = menu.addAction(
            "あとで見るから削除" if in_wl else "あとで見るに追加")
        wl_action.triggered.connect(
            lambda: self.toggle_watch_later(entry))
        pl_action = menu.addAction("再生リストに追加…")
        pl_action.triggered.connect(
            lambda: self.show_playlist_picker(entry))
        menu.exec(list_widget.mapToGlobal(pos))

    def _write_action(self, endpoint, body, what, on_done=None):
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()

        def done(_result):
            self.status_label.setText(f"{what}が完了しました。")
            if on_done:
                on_done()

        self.run_worker(
            lambda: innertube_post(
                endpoint, body, cookies,
                brand_account_id=brand_id), done,
            lambda msg: self._handle_innertube_error(msg, what))

    def on_like_clicked(self):
        if not self.require_login("高評価"):
            return
        video_id = (self.current_info or {}).get("id") or \
            (self.current_entry or {}).get("id")
        if not video_id:
            return
        remove = bool(self._liked)
        endpoint = "like/removelike" if remove else "like/like"
        what = "高評価の取り消し" if remove else "高評価"

        def done():
            self._liked = not remove
            self._refresh_detail_buttons()

        self._write_action(endpoint, yt_core.like_body(video_id, remove),
                           what, done)

    def on_subscribe_clicked(self):
        if not self.require_login("チャンネル登録"):
            return
        info = self.current_info or {}
        channel_id = info.get("channel_id") or info.get("uploader_id")
        if not channel_id:
            self.notice("チャンネルIDが取得できていないため、"
                        "登録操作ができません。")
            return
        unsubscribe = bool(self._subscribed)
        endpoint = ("subscription/unsubscribe" if unsubscribe
                    else "subscription/subscribe")
        what = "チャンネル登録の解除" if unsubscribe else "チャンネル登録"

        def done():
            self._subscribed = not unsubscribe
            self._refresh_detail_buttons()

        self._write_action(
            endpoint, yt_core.subscribe_body(channel_id, unsubscribe),
            what, done)

    def _refresh_detail_buttons(self):
        self.panel.like_btn.setText(
            "高評価済み（取り消す）" if self._liked else "高評価")
        self.panel.subscribe_btn.setText(
            "登録済み（解除）" if self._subscribed else "チャンネル登録")
        video_id = (self.current_info or {}).get("id") or \
            (self.current_entry or {}).get("id")
        self.panel.watch_later_btn.setText(
            "あとで見るから削除"
            if video_id in self.watch_later_ids else "あとで見る")

    def toggle_watch_later(self, entry):
        if not entry or not entry.get("id"):
            return
        if not self.require_login("あとで見る"):
            return
        video_id = entry["id"]
        remove = video_id in self.watch_later_ids
        what = "あとで見るからの削除" if remove else "あとで見るへの追加"
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        entry = dict(entry)

        def done(_result):
            if remove:
                self.watch_later_ids.discard(video_id)
            else:
                self.watch_later_ids.add(video_id)
            self.status_label.setText(f"{what}が完了しました。")
            self._refresh_detail_buttons()

        self.run_worker(
            lambda: edit_watch_later(
                cookies, entry, remove,
                brand_account_id=brand_id), done,
            lambda msg: self._handle_innertube_error(msg, what))

    def show_playlist_picker(self, entry):
        if not entry or not entry.get("id"):
            return
        if not self.require_login("再生リストへの追加"):
            return
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        self.status_label.setText("再生リスト一覧を取得中…")

        def done(playlists):
            self.status_label.setText("")
            dialog = QDialog(self)
            dialog.setWindowTitle("再生リストに追加")
            lay = QVBoxLayout(dialog)
            lay.addWidget(QLabel(entry.get("title") or entry["id"]))
            list_widget = QListWidget()
            for pl in playlists:
                if pl["id"] in ("WL", "LL"):
                    continue
                item = QListWidgetItem(pl["title"])
                item.setData(Qt.UserRole, pl)
                list_widget.addItem(item)
            lay.addWidget(list_widget)

            def chosen(item):
                pl = item.data(Qt.UserRole)
                dialog.accept()
                body = yt_core.playlist_edit_body(
                    pl["id"], video_id=entry["id"], add=True)
                self._write_action(
                    "browse/edit_playlist", body,
                    f"再生リスト「{pl['title']}」への追加")

            list_widget.itemClicked.connect(chosen)
            new_btn = QPushButton("新規作成…（この動画入りで作ります）")
            new_btn.clicked.connect(
                lambda: self.show_create_playlist_dialog(
                    entry, on_created=dialog.accept))
            lay.addWidget(new_btn)
            close_btn = QPushButton("キャンセル")
            close_btn.clicked.connect(dialog.reject)
            lay.addWidget(close_btn)
            dialog.exec()

        self.run_worker(lambda: fetch_my_playlists(
                cookies, brand_account_id=brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "再生リスト一覧の取得"))

    def show_create_playlist_dialog(self, entry=None, on_created=None):
        """再生リスト新規作成ダイアログ（名前＋公開範囲）。

        entry を渡すとその動画入りで作成する（追加ダイアログ内
        「新規作成」用）。成功したら on_created を呼び、マイページの
        一覧も取り直す。失敗時はダイアログを開いたままエラー表示し、
        名前を直して再試行できる。
        """
        if not self.require_login("再生リストの作成"):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("再生リストを新規作成")
        lay = QVBoxLayout(dialog)
        if entry:
            lay.addWidget(QLabel(
                f"「{entry.get('title') or entry['id']}」入りの"
                "再生リストを作成します。"))
        name_input = QLineEdit()
        name_input.setPlaceholderText("再生リスト名")
        name_input.setMaxLength(yt_core.PLAYLIST_TITLE_MAX)
        lay.addWidget(name_input)
        privacy_row = QHBoxLayout()
        privacy_row.addWidget(QLabel("公開範囲"))
        privacy_combo = QComboBox()
        for value, label in yt_core.PLAYLIST_PRIVACY_OPTIONS:
            privacy_combo.addItem(label, value)
        privacy_row.addWidget(privacy_combo, 1)
        lay.addLayout(privacy_row)
        error_label = QLabel("")
        error_label.setWordWrap(True)
        lay.addWidget(error_label)
        btn_row = QHBoxLayout()
        create_btn = QPushButton("作成")
        cancel_btn = QPushButton("キャンセル")
        btn_row.addWidget(create_btn, 1)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)
        cancel_btn.clicked.connect(dialog.reject)
        name_input.setFocus()

        def submit():
            title, error = yt_core.validate_playlist_title(
                name_input.text())
            if error:
                error_label.setText(error)
                name_input.setFocus()
                return
            privacy = privacy_combo.currentData()
            cookies = dict(self.cookies)
            brand_id = self._brand_account_id()
            video_id = entry["id"] if entry else None
            create_btn.setEnabled(False)
            cancel_btn.setEnabled(False)
            error_label.setText("作成中…")

            def done(_playlist_id):
                dialog.accept()
                self.status_label.setText(
                    f"再生リスト「{title}」を作成しました"
                    f"（{yt_core.playlist_privacy_label(privacy)}）。")
                self.load_my_playlists()
                if on_created:
                    on_created()

            def failed(msg):
                create_btn.setEnabled(True)
                cancel_btn.setEnabled(True)
                error_label.setText("")
                self._handle_innertube_error(msg, "再生リストの作成")

            self.run_worker(
                lambda: create_playlist(
                    cookies, title, privacy, video_id,
                    brand_account_id=brand_id),
                done, failed)

        create_btn.clicked.connect(submit)
        name_input.returnPressed.connect(submit)
        dialog.exec()

    def attach_playlist_menu(self, list_widget):
        """マイページの再生リスト一覧に右クリック削除を付ける。"""
        list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        list_widget.customContextMenuRequested.connect(
            lambda pos, lw=list_widget: self._show_playlist_menu(lw, pos))

    def _show_playlist_menu(self, list_widget, pos):
        item = list_widget.itemAt(pos)
        if not item:
            return
        playlist = item.data(Qt.UserRole)
        if not isinstance(playlist, dict) or not playlist.get("id"):
            return
        menu = QMenu(list_widget)
        edit_action = menu.addAction("この再生リストを編集…")
        # あとで見る／高評価などは編集・削除対象外（選べない形で見せる）
        edit_action.setEnabled(
            yt_core.is_editable_playlist(playlist["id"]))
        edit_action.triggered.connect(
            lambda: self.show_edit_playlist_dialog(playlist))
        delete_action = menu.addAction("この再生リストを削除…")
        delete_action.setEnabled(
            yt_core.is_deletable_playlist(playlist["id"]))
        delete_action.triggered.connect(
            lambda: self.confirm_delete_playlist(playlist))
        menu.exec(list_widget.mapToGlobal(pos))

    def edit_selected_playlist(self):
        item = self.panel.playlists_list.currentItem()
        playlist = item.data(Qt.UserRole) if item else None
        if not playlist:
            self.notice("編集する再生リストを一覧から選んでください。")
            return
        self.show_edit_playlist_dialog(playlist)

    def show_edit_playlist_dialog(self, playlist):
        """再生リスト編集ダイアログ（名前・説明・公開範囲）。

        現在値は開いた後に取得して初期表示する。取得できなかった
        項目は「現在のまま」として送らない（説明を空で消したり、
        公開範囲を勝手に変えたりしない）。変更した項目だけ送る。
        """
        if not playlist or not playlist.get("id"):
            return
        if not yt_core.is_editable_playlist(playlist["id"]):
            self.notice(
                f"「{playlist.get('title') or playlist['id']}」は"
                "編集できません。\nあとで見る／高評価などのシステム系や、"
                "保存しただけの再生リストは対象外です。")
            return
        if not self.require_login("再生リストの編集"):
            return
        pid = playlist["id"]
        # 現在値（不明はNone。取得できたら埋める）
        initial = {"title": playlist.get("title") or "",
                   "description": playlist.get("description"),
                   "privacy": yt_core.normalize_playlist_privacy(
                       playlist.get("privacy"))}
        dialog = QDialog(self)
        dialog.setWindowTitle("再生リストを編集")
        lay = QVBoxLayout(dialog)
        lay.addWidget(QLabel("名前"))
        name_input = QLineEdit(initial["title"])
        name_input.setMaxLength(yt_core.PLAYLIST_TITLE_MAX)
        lay.addWidget(name_input)
        lay.addWidget(QLabel("説明"))
        desc_input = QPlainTextEdit(initial["description"] or "")
        desc_input.setPlaceholderText(
            "説明（現在の説明を取得中…"
            if initial["description"] is None else "説明")
        desc_input.setMaximumHeight(100)
        lay.addWidget(desc_input)
        privacy_row = QHBoxLayout()
        privacy_row.addWidget(QLabel("公開範囲"))
        privacy_combo = QComboBox()
        # 現在値不明の間は先頭が「現在のまま」（data=None＝送らない）
        privacy_combo.addItem("現在のまま（取得中…）", None)
        for value, label in yt_core.PLAYLIST_PRIVACY_OPTIONS:
            privacy_combo.addItem(label, value)
        if initial["privacy"]:
            privacy_combo.setCurrentIndex(
                privacy_combo.findData(initial["privacy"]))
        privacy_row.addWidget(privacy_combo, 1)
        lay.addLayout(privacy_row)
        error_label = QLabel("")
        error_label.setWordWrap(True)
        lay.addWidget(error_label)
        btn_row = QHBoxLayout()
        save_btn = QPushButton("保存")
        cancel_btn = QPushButton("キャンセル")
        btn_row.addWidget(save_btn, 1)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)
        cancel_btn.clicked.connect(dialog.reject)
        name_input.setFocus()
        touched = {"name": False, "desc": False, "privacy": False}
        name_input.textEdited.connect(
            lambda _t: touched.__setitem__("name", True))
        desc_input.textChanged.connect(
            lambda: touched.__setitem__("desc", True))
        privacy_combo.activated.connect(
            lambda _i: touched.__setitem__("privacy", True))

        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()

        def metadata_done(meta):
            if not isinstance(meta, dict):
                return
            if meta.get("title"):
                initial["title"] = meta["title"]
                if not touched["name"]:
                    name_input.setText(meta["title"])
                    touched["name"] = False
            if "description" in meta:
                initial["description"] = meta["description"]
                if not touched["desc"]:
                    desc_input.setPlainText(meta["description"])
                    touched["desc"] = False
            if initial["description"] is None:
                desc_input.setPlaceholderText(
                    "説明（現在の説明は取得できませんでした。"
                    "空のまま保存しても消えません）")
            else:
                desc_input.setPlaceholderText("説明")
            privacy = yt_core.normalize_playlist_privacy(
                meta.get("privacy"))
            if privacy:
                initial["privacy"] = privacy
                if not touched["privacy"]:
                    privacy_combo.setCurrentIndex(
                        privacy_combo.findData(privacy))
            if initial["privacy"]:
                privacy_combo.setItemText(0, "現在のまま")
            else:
                privacy_combo.setItemText(
                    0, "現在のまま（取得できませんでした）")

        def metadata_failed(_msg):
            # 現在値が取れなくても編集自体は続行できる
            # （不明項目は送らないので安全側）
            if initial["description"] is None:
                desc_input.setPlaceholderText(
                    "説明（現在の説明は取得できませんでした。"
                    "空のまま保存しても消えません）")
            if not initial["privacy"]:
                privacy_combo.setItemText(
                    0, "現在のまま（取得できませんでした）")

        self.run_worker(
            lambda: fetch_playlist_metadata(
                cookies, pid, brand_account_id=brand_id),
            metadata_done, metadata_failed)

        def submit():
            title, error = yt_core.validate_playlist_title(
                name_input.text())
            if error:
                error_label.setText(error)
                name_input.setFocus()
                return
            description, error = \
                yt_core.validate_playlist_description(
                    desc_input.toPlainText())
            if error:
                error_label.setText(error)
                desc_input.setFocus()
                return
            # 変更した項目だけ送る。不明だった説明は、入力された
            # 場合だけ送る（空のままなら現在の説明を消さない）
            send_title = title if title != initial["title"] else None
            if initial["description"] is None:
                send_desc = description if description else None
            else:
                send_desc = (description
                             if description != initial["description"]
                             else None)
            chosen = privacy_combo.currentData()
            send_privacy = (chosen if chosen
                            and chosen != initial["privacy"] else None)
            if (send_title is None and send_desc is None
                    and send_privacy is None):
                error_label.setText("変更がありません。")
                return
            save_btn.setEnabled(False)
            cancel_btn.setEnabled(False)
            error_label.setText("保存中…")

            def done(_result):
                dialog.accept()
                self.status_label.setText(
                    f"再生リスト「{title}」を更新しました。")
                self.load_my_playlists()

            def failed(msg):
                save_btn.setEnabled(True)
                cancel_btn.setEnabled(True)
                error_label.setText("")
                self._handle_innertube_error(msg, "再生リストの編集")

            self.run_worker(
                lambda: edit_playlist_metadata(
                    cookies, pid, title=send_title,
                    description=send_desc, privacy=send_privacy,
                    brand_account_id=brand_id),
                done, failed)

        save_btn.clicked.connect(submit)
        dialog.exec()

    def delete_selected_playlist(self):
        item = self.panel.playlists_list.currentItem()
        playlist = item.data(Qt.UserRole) if item else None
        if not playlist:
            self.notice("削除する再生リストを一覧から選んでください。")
            return
        self.confirm_delete_playlist(playlist)

    def confirm_delete_playlist(self, playlist):
        """確認ダイアログを経て自分の再生リストを削除する。"""
        if not playlist or not playlist.get("id"):
            return
        if not yt_core.is_deletable_playlist(playlist["id"]):
            self.notice(
                f"「{playlist.get('title') or playlist['id']}」は"
                "削除できません。\nあとで見る／高評価などのシステム系や、"
                "保存しただけの再生リストは対象外です。")
            return
        if not self.require_login("再生リストの削除"):
            return
        answer = QMessageBox.question(
            self, "再生リストの削除",
            f"再生リスト「{playlist.get('title') or playlist['id']}」を"
            "削除しますか？\n中身も含めて元に戻せません。")
        if answer != QMessageBox.Yes:
            return
        cookies = dict(self.cookies)
        brand_id = self._brand_account_id()
        pid = playlist["id"]
        title = playlist.get("title") or pid
        self.status_label.setText(f"再生リスト「{title}」を削除中…")

        def done(_result):
            self.status_label.setText(
                f"再生リスト「{title}」を削除しました。")
            if self._shown_playlist_id == pid:
                self._shown_playlist_id = None
                self.panel.playlist_videos_list.clear()
                self.panel.playlist_videos_label.setText("")
            self.load_my_playlists()

        self.run_worker(
            lambda: delete_playlist(
                cookies, pid, brand_account_id=brand_id), done,
                        lambda msg: self._handle_innertube_error(
                            msg, "再生リストの削除"))

    # ---- 検索
    def on_search(self):
        query = self.panel.panel_search_input.text().strip()
        if not query:
            return
        # どのタブ（字幕一覧含む）からでも検索タブへ移って結果を見せる
        if self.panel.subtitle_list_mode:
            self.set_subtitle_list_mode(False)
        self.panel.tabs.setCurrentIndex(
            yt_core.search_bar_route()["tab_index"])
        include = self.panel.include_shorts_chk.isChecked()
        self.panel.search_status.setText("検索中…")
        cookies = dict(self.cookies) if self.logged_in else None
        brand_id = self._brand_account_id()
        self.run_worker(
            lambda: search_videos(
                query, include, cookies,
                brand_account_id=brand_id),
            self.on_search_done,
            lambda msg: self.panel.search_status.setText(f"検索失敗: {msg}"))

    def on_search_done(self, entries):
        self.panel.search_list.clear()
        for entry in entries:
            self._make_video_item(self.panel.search_list, entry)
        self.panel.search_status.setText(f"{len(entries)}件")

    def on_include_shorts_toggled(self, _checked):
        # 切り替え時は現在の検索を自動でやり直す
        # （常設バーはモードで共用なので動画モードのときだけ）
        if not self.music_mode \
                and self.panel.panel_search_input.text().strip():
            self.on_search()

    # ---- マイページ
    def _refresh_history(self):
        self.panel.history_list.clear()
        for item_data in self.history.items:
            entry = dict(item_data)
            pos = yt_core.resume_position(entry)
            extra = f"{yt_core.format_time(pos)}から" if pos else ""
            self._make_video_item(self.panel.history_list, entry, extra)

    def _load_channels(self):
        import json
        try:
            with open(CHANNELS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_channels(self):
        import json
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(CHANNELS_PATH, "w", encoding="utf-8") as f:
            json.dump(self.channels, f, ensure_ascii=False, indent=2)

    def _refresh_channels(self):
        self.panel.channel_list.clear()
        for ch in self.channels:
            item = QListWidgetItem(ch.get("name") or ch["id"])
            item.setData(Qt.UserRole, ch)
            self.panel.channel_list.addItem(item)

    def on_add_channel(self):
        text = self.panel.channel_input.text()
        channel_id = yt_core.normalize_channel_id(text)
        if not channel_id:
            self.notice("チャンネルID（UCで始まる24文字）か、"
                        "チャンネルページのURLを入力してください。\n"
                        "ハンドル（@名前）からの登録は段階2以降で対応予定です。")
            return
        if any(ch["id"] == channel_id for ch in self.channels):
            self.notice("すでに登録されています。")
            return
        self.channels.append({"id": channel_id, "name": ""})
        self._save_channels()
        self._refresh_channels()
        self.panel.channel_input.clear()
        self._load_feed(channel_id)

    def on_remove_channel(self):
        item = self.panel.channel_list.currentItem()
        if not item:
            return
        ch = item.data(Qt.UserRole)
        self.channels = [c for c in self.channels if c["id"] != ch["id"]]
        self._save_channels()
        self._refresh_channels()
        self.panel.feed_list.clear()

    def on_channel_clicked(self, item):
        self._load_feed(item.data(Qt.UserRole)["id"])

    def _load_feed(self, channel_id):
        self.panel.feed_list.clear()
        self.panel.feed_list.addItem("新着を取得中…")
        self.run_worker(
            lambda: fetch_rss(channel_id),
            lambda items: self._on_feed_done(channel_id, items),
            self._on_feed_failed)

    def _on_feed_done(self, channel_id, items):
        self.panel.feed_list.clear()
        for entry in items:
            self._make_video_item(self.panel.feed_list, entry)
        # チャンネル名が取れたら登録名に反映
        if items and items[0].get("channel"):
            for ch in self.channels:
                if ch["id"] == channel_id and not ch.get("name"):
                    ch["name"] = items[0]["channel"]
                    self._save_channels()
                    self._refresh_channels()

    def _on_feed_failed(self, msg):
        self.panel.feed_list.clear()
        self.panel.feed_list.addItem(f"取得に失敗しました: {msg}")

    def closeEvent(self, event):
        # 閉じた後に待機タイマーが再生を始めないようにする。
        # on_tick も止め、mpv core shutdown 後の参照を防ぐ。
        self._closing = True
        timer = getattr(self, "timer", None)
        if timer is not None:
            timer.stop()
        chat_timer = getattr(self, "_chat_poll_timer", None)
        if chat_timer is not None:
            chat_timer.stop()
        self._chat_generation += 1
        self._play_token += 1
        self._waiting_playback = False
        self._save_position()
        self._abandon_sabr_prestart()
        self._stop_sabr_relay()
        if self.panel.detached:
            self.panel.detached = False
            self.panel.close()
        for attr in ("fs_overlay", "title_overlay", "subtitle_overlay"):
            overlay = getattr(self, attr, None)
            if overlay is not None:
                overlay.hide()
                overlay.close()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    icon = _app_icon()
    if not icon.isNull():
        # アプリ全体（設定・分離パネル等の別ウィンドウも含む）と
        # メインウィンドウの両方へ。タスクバー表示はウィンドウ側が効く。
        app.setWindowIcon(icon)
    window = MainWindow()
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
