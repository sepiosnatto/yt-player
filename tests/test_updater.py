"""yt_updater の単体テスト（GUI・ネットワーク不要）。"""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import yt_core  # noqa: E402
import yt_updater  # noqa: E402


def _release_payload(body="notes\n<!-- runtime-compat: 1 -->"):
    return {
        "tag_name": "v0.5.0",
        "name": "YT-player v0.5.0",
        "body": body,
        "html_url": "https://github.com/sepiosnatto/yt-player/releases/v0.5.0",
        "published_at": "2027-01-02T00:00:00Z",
        "assets": [
            {"name": "yt_player-windows-x64.zip",
             "browser_download_url": "https://example.invalid/full.zip",
             "url": "https://api.github.com/assets/1",
             "size": 1000, "digest": "sha256:" + "a" * 64},
            {"name": "yt_player-update.zip",
             "browser_download_url": "https://example.invalid/update.zip",
             "url": "https://api.github.com/assets/2",
             "size": 100, "digest": "sha256:" + "b" * 64},
            {"name": "notes.txt",
             "browser_download_url": "https://example.invalid/notes.txt",
             "url": "https://api.github.com/assets/3", "size": 1},
        ],
    }


def _make_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


class VersionTest(unittest.TestCase):
    def test_is_newer_version(self):
        self.assertTrue(yt_updater.is_newer_version("v0.5.0", "0.4.0"))
        self.assertTrue(yt_updater.is_newer_version("0.4.1", "0.4"))
        self.assertFalse(yt_updater.is_newer_version("0.4.0", "0.4.0"))
        self.assertFalse(yt_updater.is_newer_version("0.3.9", "0.4.0"))
        self.assertFalse(yt_updater.is_newer_version("", "0.4.0"))
        self.assertFalse(yt_updater.is_newer_version("vX", "0.4.0"))

    def test_current_version_prefers_installed_file_when_newer(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(yt_updater.current_version(d),
                             yt_core.APP_VERSION)
            with open(os.path.join(d, "installed_version.txt"), "w") as f:
                f.write("9.9.9\n")
            self.assertEqual(yt_updater.current_version(d), "9.9.9")
            with open(os.path.join(d, "installed_version.txt"), "w") as f:
                f.write("not-a-version")
            self.assertEqual(yt_updater.current_version(d),
                             yt_core.APP_VERSION)

    def test_installed_runtime_compat(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(yt_updater.installed_runtime_compat(d), "")
            with open(os.path.join(d, "runtime_compat.txt"), "w") as f:
                f.write("2\n")
            self.assertEqual(yt_updater.installed_runtime_compat(d), "2")
            with open(os.path.join(d, "runtime_compat.txt"), "w") as f:
                f.write("bad value!")
            self.assertEqual(yt_updater.installed_runtime_compat(d), "")

    def test_update_settings_defaults_on(self):
        self.assertTrue(yt_core.DEFAULT_SETTINGS["check_updates_on_startup"])
        self.assertTrue(yt_core.DEFAULT_SETTINGS["auto_update_on_startup"])


class ReleaseParseTest(unittest.TestCase):
    def test_parse_release_payload(self):
        rel = yt_updater.parse_release_payload(_release_payload())
        self.assertEqual(rel["version"], "0.5.0")
        self.assertEqual(rel["runtime_compat"], "1")
        self.assertEqual(rel["zip_name"], "yt_player-windows-x64.zip")
        self.assertEqual(rel["update_zip_name"], "yt_player-update.zip")
        self.assertEqual(rel["update_zip_size"], 100)
        self.assertEqual(rel["zip_api_url"],
                         "https://api.github.com/assets/1")

    def test_parse_release_payload_rejects_garbage(self):
        with self.assertRaises(yt_updater.UpdateCheckError):
            yt_updater.parse_release_payload(None)
        with self.assertRaises(yt_updater.UpdateCheckError):
            yt_updater.parse_release_payload({"assets": []})

    def test_fetch_latest_release_with_fake_opener(self):
        payload = json.dumps(_release_payload()).encode()

        class FakeRes(io.BytesIO):
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        class FakeOpener:
            def __init__(self):
                self.request = None

            def open(self, req, timeout=None):
                self.request = req
                return FakeRes(payload)

        opener = FakeOpener()
        rel = yt_updater.fetch_latest_release(
            opener=opener, env={"YT_PLAYER_GITHUB_TOKEN": "secret"})
        self.assertEqual(rel["version"], "0.5.0")
        self.assertEqual(opener.request.get_header("Authorization"),
                         "Bearer secret")
        self.assertIn("api.github.com", opener.request.full_url)

    def test_select_asset_light_only_when_compat_matches(self):
        rel = yt_updater.parse_release_payload(_release_payload())
        asset = yt_updater.select_update_asset(rel, "1")
        self.assertEqual(asset["kind"], "update")
        # 世代が上がっていたら全部入り
        asset = yt_updater.select_update_asset(rel, "0")
        self.assertEqual(asset["kind"], "full")
        # 手元の世代が読めない・マーカー無しは全部入り（安全側）
        self.assertEqual(
            yt_updater.select_update_asset(rel, "")["kind"], "full")
        rel2 = yt_updater.parse_release_payload(
            _release_payload(body="no marker"))
        self.assertEqual(
            yt_updater.select_update_asset(rel2, "1")["kind"], "full")

    def test_startup_update_action(self):
        asset = {"url": "https://example.invalid/x.zip"}
        self.assertEqual(
            yt_updater.startup_update_action(True, False, False, asset),
            yt_updater.STARTUP_ACTION_DIALOG)
        self.assertEqual(
            yt_updater.startup_update_action(False, True, True, asset),
            yt_updater.STARTUP_ACTION_AUTO)
        # ソース版・自動OFF・zip無しは通知だけ
        for args in [(False, False, True, asset),
                     (False, True, False, asset),
                     (False, True, True, {"url": "", "api_url": ""}),
                     (False, True, True, None)]:
            self.assertEqual(
                yt_updater.startup_update_action(*args),
                yt_updater.STARTUP_ACTION_NOTICE, args)


class ZipTest(unittest.TestCase):
    def test_verify_downloaded_zip_size_and_digest(self):
        with tempfile.TemporaryDirectory() as d:
            path = _make_zip(os.path.join(d, "x.zip"),
                             {"yt_player/yt_player.exe": b"MZ"})
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                digest = "sha256:" + hashlib.sha256(fh.read()).hexdigest()
            yt_updater.verify_downloaded_zip(path, size, digest)
            with self.assertRaises(yt_updater.UpdateError):
                yt_updater.verify_downloaded_zip(path, size + 1, digest)
            with self.assertRaises(yt_updater.UpdateError):
                yt_updater.verify_downloaded_zip(
                    path, size, "sha256:" + "0" * 64)
            # digest 無し・形式違いはサイズと zip 検証だけ
            yt_updater.verify_downloaded_zip(path, size, "")
            yt_updater.verify_downloaded_zip(path, size, "md5:abc")

    def test_extract_zip_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as d:
            path = _make_zip(os.path.join(d, "x.zip"), {
                "yt_player/yt_player.exe": b"MZ",
                "../evil.txt": b"evil",
                "/abs.txt": b"evil",
                "C:/evil.txt": b"evil",
            })
            dest = os.path.join(d, "pkg")
            yt_updater.extract_zip(path, dest)
            self.assertTrue(os.path.isfile(
                os.path.join(dest, "yt_player", "yt_player.exe")))
            self.assertFalse(os.path.exists(os.path.join(d, "evil.txt")))
            root = yt_updater.find_package_root(dest)
            self.assertEqual(os.path.basename(root), "yt_player")
            self.assertEqual(yt_updater.validate_package(root, "update"),
                             [])
            self.assertEqual(
                sorted(yt_updater.validate_package(root, "full")),
                ["deno.exe", "libmpv-2.dll"])

    def test_prepare_update_with_fake_downloader(self):
        with tempfile.TemporaryDirectory() as d:
            rel = yt_updater.parse_release_payload(_release_payload())

            def fake_download(asset, dest, progress=None, cancel=None):
                self.assertEqual(asset["kind"], "update")
                _make_zip(dest, {
                    "yt_player/yt_player.exe": b"MZ-new",
                    "yt_player/runtime_compat.txt": "1",
                    "yt_player/README.md": "readme",
                })
                if progress:
                    progress(10, 10)

            # サイズ/digest は実物と合わないので外して検証を通す
            rel["update_zip_size"] = 0
            rel["update_zip_digest"] = ""
            info = yt_updater.prepare_update(
                rel, local_runtime_compat="1", base_dir=d,
                downloader=fake_download)
            self.assertEqual(info["asset"]["kind"], "update")
            self.assertEqual(info["runtime_compat"], "1")
            self.assertEqual(info["target_dir"], os.path.abspath(d))
            self.assertTrue(os.path.isfile(os.path.join(
                info["package_root"], "yt_player.exe")))

    def test_prepare_update_missing_zip_raises(self):
        rel = yt_updater.parse_release_payload(
            {"tag_name": "v9.9.9", "body": "", "assets": []})
        with self.assertRaises(yt_updater.UpdateError):
            yt_updater.prepare_update(rel, local_runtime_compat="1")


class ScriptTest(unittest.TestCase):
    def test_build_update_script_preserves_user_data(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "yt_player")
            source = os.path.join(d, "pkg", "yt_player")
            os.makedirs(target)
            os.makedirs(source)
            # 軽量 zip 相当（_internal 無し）
            with open(os.path.join(source, "yt_player.exe"), "wb") as f:
                f.write(b"MZ")
            script = yt_updater.build_update_script(
                target, source, pid=12345, work_dir=os.path.join(d, "work"),
                version="0.5.0", runtime_compat="1")
            try:
                with open(script, encoding="utf-8-sig") as f:
                    text = f.read()
            finally:
                os.remove(script)
            self.assertIn("$ReplaceInternal = $false", text)
            self.assertIn(os.path.join(target, "data"), text)
            self.assertIn(os.path.join(target, "downloads"), text)
            self.assertIn("installed_version.txt", text)
            self.assertIn("runtime_compat.txt", text)
            self.assertIn("robocopy", text)
            self.assertIn("Restore-Backup", text)

    def test_build_update_script_full_replaces_internal(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "yt_player")
            source = os.path.join(d, "pkg", "yt_player")
            os.makedirs(os.path.join(source, "_internal"))
            os.makedirs(target)
            script = yt_updater.build_update_script(
                target, source, pid=999, version="0.6.0",
                runtime_compat="2")
            try:
                with open(script, encoding="utf-8-sig") as f:
                    text = f.read()
            finally:
                os.remove(script)
            self.assertIn("$ReplaceInternal = $true", text)
            self.assertIn("_internal.old-update", text)


if __name__ == "__main__":
    unittest.main()
