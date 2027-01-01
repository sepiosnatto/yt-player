"""アプリ内アップデートの確認処理と、右パネル下の更新のお知らせ。

nico-player の nico_update_check.py と同じ作法。確認の状態
（確認中かどうか・状態文言・見つかった最新リリース）はこのクラス
だけが持ち、結果は必ず checking_changed(False) を経てから通知する。
確認はワーカースレッド、GUI へはシグナル経由だけ。
"""
import threading

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtWidgets import QPushButton, QSizePolicy

import yt_updater

CHECK_TIMEOUT_MS = 60000
STATUS_CHECKING = "確認中です。"
STATUS_UP_TO_DATE = "最新版です（v{}）。"
STATUS_NEW_VERSION = "新しいバージョン v{} があります。"


class UpdateChecker(QObject):
    checking_changed = Signal(bool)
    status_changed = Signal(str)
    new_version_available = Signal(object, bool)  # (release, manual)
    up_to_date = Signal(bool)                     # (manual)
    failed = Signal(str, bool)                    # (message, manual)

    def __init__(self, parent=None, fetch=None, current_version=None):
        if parent is not None and not isinstance(parent, QObject):
            if callable(parent) and fetch is None:
                parent, fetch = None, parent
            else:
                parent = None
        super().__init__(parent)
        self._fetch = fetch if callable(fetch) \
            else yt_updater.fetch_latest_release
        self._current_version = current_version \
            or yt_updater.current_version()
        self._checking = False
        self._status = ""
        self._latest_release = None
        self._manual = True
        self._token = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timer)
        self._timer_token = 0

    @property
    def checking(self):
        return self._checking

    @property
    def status_text(self):
        return self._status

    @property
    def latest_release(self):
        return self._latest_release

    @property
    def current_version(self):
        return self._current_version

    def set_status(self, text):
        self._status = text or ""
        self.status_changed.emit(self._status)

    def _set_checking(self, checking):
        self._checking = bool(checking)
        self.checking_changed.emit(self._checking)

    def check(self, manual=True):
        if self._checking:
            return False
        self._token += 1
        token = self._token
        self._manual = bool(manual)
        self._set_checking(True)
        self.set_status(STATUS_CHECKING)
        self._timer_token = token
        self._timer.start(CHECK_TIMEOUT_MS)

        def worker():
            try:
                release = self._fetch()
            except yt_updater.UpdateCheckError as e:
                self._finish(token, None, e.message, manual)
            except Exception as e:  # noqa: BLE001
                self._finish(token, None,
                             f"アップデートを確認できませんでした: {e}",
                             manual)
            else:
                self._finish(token, release, "", manual)

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_timer(self):
        if not self._checking or self._timer_token != self._token:
            return
        self._finish(
            self._token, None,
            "アップデートの確認が時間内に完了しませんでした。"
            "通信状況を確認して、もう一度お試しください。",
            self._manual)

    def _finish(self, token, release, error, manual):
        if token != self._token:
            return
        self._token += 1
        self._set_checking(False)
        if error:
            self._latest_release = None
            self.set_status(error)
            self.failed.emit(error, manual)
            return
        if not isinstance(release, dict):
            self._latest_release = None
            msg = "GitHub の応答を読み取れませんでした。"
            self.set_status(msg)
            self.failed.emit(msg, manual)
            return
        latest = release.get("version") or release.get("tag_name") or ""
        if yt_updater.is_newer_version(latest, self._current_version):
            self._latest_release = release
            self.set_status(STATUS_NEW_VERSION.format(latest))
            self.new_version_available.emit(release, manual)
            return
        self._latest_release = None
        self.set_status(STATUS_UP_TO_DATE.format(self._current_version))
        self.up_to_date.emit(manual)


class UpdateNotice(QPushButton):
    """右パネルの一番下に出す更新のお知らせ（通常時は非表示）。"""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("updateNotice")
        self.setFlat(True)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.apply_theme("dark")
        self.hide()

    def apply_theme(self, theme):
        if theme == "dark":
            color, hover = "#7ec0ff", "#a9d4ff"
        else:
            color, hover = "#0a66c2", "#084c8d"
        self.setStyleSheet(
            "QPushButton {"
            f"  color: {color}; background: transparent; border: none;"
            "  padding: 0 2px; font-size: 12px; text-align: right; }"
            f"QPushButton:hover {{ color: {hover};"
            "  text-decoration: underline; }")

    def show_version(self, version):
        version = (version or "").strip()
        self.setText(f"アップデートがあります（v{version}）")
        self.setToolTip(
            f"新しいバージョン v{version} が公開されています。"
            "クリックすると更新の確認を開きます。")
        self.show()

    def clear_version(self):
        self.setText("")
        self.setToolTip("")
        self.hide()
