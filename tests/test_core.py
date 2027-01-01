"""yt_core の単体テスト（GUI・ネットワーク不要）。

実行: py -m unittest discover -s tests -v   （prototypeフォルダで）
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import yt_core  # noqa: E402


class PlayerClientsPrefTest(unittest.TestCase):
    def test_unset_defaults_to_tv_downgraded(self):
        self.assertEqual(yt_core.player_clients_pref({}), ["tv_downgraded"])
        self.assertEqual(yt_core.DEFAULT_PLAYER_CLIENTS, ("tv_downgraded",))

    def test_empty_and_auto_escape_to_yt_dlp_default(self):
        for value in ("", "   ", "default", "DEFAULT", "auto", "Auto"):
            self.assertEqual(yt_core.player_clients_pref(
                {yt_core.PLAYER_CLIENT_ENV: value}), [], value)

    def test_single(self):
        self.assertEqual(yt_core.player_clients_pref(
            {yt_core.PLAYER_CLIENT_ENV: "tv_downgraded"}),
            ["tv_downgraded"])
        self.assertEqual(yt_core.player_clients_pref(
            {yt_core.PLAYER_CLIENT_ENV: " web "}), ["web"])

    def test_multiple_comma_with_spaces(self):
        self.assertEqual(yt_core.player_clients_pref(
            {yt_core.PLAYER_CLIENT_ENV: "web, tv , android_vr,"}),
            ["web", "tv", "android_vr"])

    def test_reads_os_environ_when_env_omitted(self):
        with mock.patch.dict(os.environ, {yt_core.PLAYER_CLIENT_ENV: "web"}):
            self.assertEqual(yt_core.player_clients_pref(), ["web"])
        with mock.patch.dict(os.environ, {yt_core.PLAYER_CLIENT_ENV: "default"}):
            self.assertEqual(yt_core.player_clients_pref(), [])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(yt_core.PLAYER_CLIENT_ENV, None)
            self.assertEqual(yt_core.player_clients_pref(), ["tv_downgraded"])


class PotProviderTest(unittest.TestCase):
    def test_enabled_pref_setting_and_env_override(self):
        self.assertTrue(yt_core.pot_enabled_pref(True, {}))
        self.assertFalse(yt_core.pot_enabled_pref(False, {}))
        self.assertFalse(yt_core.pot_enabled_pref(
            True, {yt_core.POT_ENV: "0"}))
        self.assertTrue(yt_core.pot_enabled_pref(
            False, {yt_core.POT_ENV: "on"}))
        # 不明な値は設定値に従う
        self.assertFalse(yt_core.pot_enabled_pref(
            False, {yt_core.POT_ENV: "maybe"}))

    def test_server_home_requires_script_and_node_modules(self):
        base = os.path.join("C:", "yt-player")
        home = os.path.join(base, yt_core.POT_SERVER_REL)
        both = {os.path.join(home, "src", "generate_once.ts"),
                os.path.join(home, "node_modules")}
        self.assertEqual(
            yt_core.pot_server_home(base, {}, exists=both.__contains__),
            home)
        # 片方だけでは有効化しない
        self.assertIsNone(yt_core.pot_server_home(
            base, {}, exists=lambda p: p.endswith("generate_once.ts")))
        self.assertIsNone(yt_core.pot_server_home(
            base, {}, exists=lambda p: False))

    def test_server_home_env_override(self):
        home = os.path.join("D:", "bgutil", "server")
        self.assertEqual(
            yt_core.pot_server_home(
                "C:\\yt-player", {yt_core.POT_HOME_ENV: home},
                exists=lambda p: True),
            home)

    def test_player_clients_switch_to_mweb_only_for_default(self):
        # tv_downgraded では PO Token が要求されないため mweb へ
        self.assertEqual(
            yt_core.pot_player_clients(["tv_downgraded"]), ["mweb"])
        self.assertEqual(yt_core.pot_player_clients([]), ["mweb"])
        self.assertEqual(yt_core.pot_player_clients(None), ["mweb"])
        # 明示指定は尊重する
        self.assertEqual(
            yt_core.pot_player_clients(["web_safari", "tv"]),
            ["web_safari", "tv"])

    def test_build_extractor_args(self):
        self.assertIsNone(yt_core.build_extractor_args())
        self.assertEqual(
            yt_core.build_extractor_args(
                use_ad_context=True, player_clients=["mweb"],
                pot_home="C:\\bgutil\\server"),
            {"youtube": {"use_ad_playback_context": ["true"],
                         "player_client": ["mweb"]},
             "youtubepot-bgutilscript":
                 {"server_home": ["C:\\bgutil\\server"]},
             # http provider の ping 待ちを避けるため閉じたポートへ
             "youtubepot-bgutilhttp":
                 {"base_url": ["http://127.0.0.1:9"]}})
        self.assertEqual(
            yt_core.build_extractor_args(player_clients=["tv_downgraded"]),
            {"youtube": {"player_client": ["tv_downgraded"]}})

    def test_default_setting_enabled(self):
        self.assertFalse(yt_core.DEFAULT_SETTINGS["pot_enabled"])

    @staticmethod
    def _fmt(height, vcodec="vp9", acodec="none"):
        return {"format_id": str(height), "url": "https://example.invalid/v",
                "height": height, "vcodec": vcodec, "acodec": acodec}

    def test_fallback_reason_sabr_only_360p_combined(self):
        # 実機: mweb+POT でも SABR-only で format 18（360p一体）だけ
        info = {"formats": [self._fmt(360, "avc1.42001E", "mp4a.40.2")]}
        self.assertEqual(
            yt_core.pot_fallback_reason(info, 1080), "low_height")
        self.assertTrue(yt_core.pot_result_insufficient(info, 1080))

    def test_fallback_reason_respects_low_quality_cap(self):
        # 上限360p設定なら360p一体形式で十分（誤判定しない）
        info = {"formats": [self._fmt(360, "avc1.42001E", "mp4a.40.2")]}
        self.assertIsNone(yt_core.pot_fallback_reason(info, 360))
        # 上限480pなら360pでは不足
        self.assertEqual(
            yt_core.pot_fallback_reason(info, 480), "low_height")

    def test_fallback_reason_sufficient_720p_with_audio(self):
        info = {"formats": [
            self._fmt(720), self._fmt(1080),
            {"format_id": "251", "url": "https://example.invalid/a",
             "vcodec": "none", "acodec": "opus"}]}
        self.assertIsNone(yt_core.pot_fallback_reason(info, 1080))

    def test_fallback_reason_no_audio(self):
        info = {"formats": [self._fmt(1080)]}
        self.assertEqual(
            yt_core.pot_fallback_reason(info, 1080), "no_audio")

    def test_fallback_reason_no_formats_and_live(self):
        self.assertEqual(yt_core.pot_fallback_reason(None), "no_formats")
        self.assertEqual(
            yt_core.pot_fallback_reason({"formats": []}), "no_formats")
        # ストーリーボードのみ
        self.assertEqual(yt_core.pot_fallback_reason(
            {"formats": [self._fmt(90, "none", "none")]}), "no_formats")
        # ライブは画質判定の対象外
        self.assertIsNone(yt_core.pot_fallback_reason(
            {"is_live": True, "formats": [self._fmt(360)]}))


class SabrRelayTest(unittest.TestCase):
    def test_enabled_pref(self):
        self.assertTrue(yt_core.sabr_enabled_pref(True, {}))
        self.assertFalse(yt_core.sabr_enabled_pref(False, {}))
        self.assertFalse(yt_core.sabr_enabled_pref(
            True, {yt_core.SABR_ENV: "0"}))
        self.assertTrue(yt_core.sabr_enabled_pref(
            False, {yt_core.SABR_ENV: "on"}))
        self.assertTrue(yt_core.DEFAULT_SETTINGS["sabr_enabled"])

    def test_relay_dir_requires_marker(self):
        exists = lambda p: p.endswith("main.ts")
        self.assertIsNone(yt_core.sabr_relay_dir("/base", exists=exists))
        exists = lambda p: True
        self.assertEqual(
            yt_core.sabr_relay_dir("/base", exists=exists),
            os.path.join("/base", "tools", "sabr-relay"))

    def test_skip_reason(self):
        info = {"id": "abcdefghijk"}
        base = dict(enabled=True, relay_ready=True, logged_in=True)
        self.assertIsNone(yt_core.sabr_skip_reason(info, **base))
        self.assertEqual(yt_core.sabr_skip_reason(
            info, **{**base, "enabled": False}), "disabled")
        self.assertEqual(yt_core.sabr_skip_reason(
            info, **{**base, "relay_ready": False}), "not_fetched")
        self.assertEqual(yt_core.sabr_skip_reason(
            info, **{**base, "logged_in": False}), "not_logged_in")
        self.assertEqual(yt_core.sabr_skip_reason(
            {"id": "x", "is_live": True}, **base), "live")
        self.assertEqual(yt_core.sabr_skip_reason(
            {}, **base), "no_video_id")
        self.assertEqual(yt_core.sabr_skip_reason(
            None, **base), "no_video_id")

    def test_prestart_skip_reason(self):
        base = dict(enabled=True, relay_ready=True, logged_in=True)
        entry = {"id": "abcdefghijk",
                 "url": "https://www.youtube.com/watch?v=abcdefghijk"}
        self.assertIsNone(yt_core.sabr_prestart_skip_reason(entry, **base))
        # Shortsも先行起動対象
        self.assertIsNone(yt_core.sabr_prestart_skip_reason(
            {"id": "abcdefghijk",
             "url": "https://www.youtube.com/shorts/abcdefghijk"}, **base))
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            entry, **{**base, "enabled": False}), "disabled")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            entry, **{**base, "relay_ready": False}), "not_fetched")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            entry, **{**base, "logged_in": False}), "not_logged_in")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            {"url": "https://www.youtube.com/watch?v=abcdefghijk"},
            **base), "no_video_id")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            {**entry, "is_live": True}, **base), "live")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            {"id": "abcdefghijk",
             "url": "https://www.youtube.com/live/abcdefghijk"},
            **base), "live")
        self.assertEqual(yt_core.sabr_prestart_skip_reason(
            {"id": "abcdefghijk",
             "url": "https://www.youtube.com/watch?v=abcdefghijk&list=PLx"},
            **base), "playlist")

    def test_shorts_loop_due(self):
        base = dict(sabr_active=True, restarting=False, is_shorts=True,
                    loop_enabled=True, eof_reached=True)
        self.assertTrue(yt_core.sabr_shorts_loop_due(**base))
        for key in ("sabr_active", "is_shorts", "loop_enabled",
                    "eof_reached"):
            self.assertFalse(yt_core.sabr_shorts_loop_due(
                **{**base, key: False}), key)
        self.assertFalse(yt_core.sabr_shorts_loop_due(
            **{**base, "restarting": True}))

    def test_attempts_h264_first(self):
        self.assertEqual(
            yt_core.sabr_attempts(1080),
            [("h264/mp4", 1080), ("vp9/webm", 1080),
             ("h264/mp4", 720), ("vp9/webm", 720)])
        self.assertEqual(
            yt_core.sabr_attempts(480),
            [("h264/mp4", 480), ("vp9/webm", 480)])
        self.assertEqual(yt_core.sabr_attempts("x")[0], ("h264/mp4", 1080))

    def test_seek_needs_restart(self):
        self.assertFalse(yt_core.sabr_seek_needs_restart(100, 130))
        self.assertFalse(yt_core.sabr_seek_needs_restart(100, 80))
        self.assertTrue(yt_core.sabr_seek_needs_restart(100, 200))
        self.assertTrue(yt_core.sabr_seek_needs_restart(100, 10))
        self.assertFalse(yt_core.sabr_seek_needs_restart(None, "x"))

    def test_position_offset(self):
        self.assertEqual(yt_core.sabr_position(605, 600, False), 605)
        self.assertEqual(yt_core.sabr_position(5, 600, True), 605)
        self.assertEqual(yt_core.sabr_position(5, 600, None), 5)
        self.assertTrue(yt_core.sabr_detect_rebased(5, 600))
        self.assertFalse(yt_core.sabr_detect_rebased(605, 600))
        self.assertIsNone(yt_core.sabr_detect_rebased(0, 600))
        self.assertIsNone(yt_core.sabr_detect_rebased(3, 0))

    def test_actual_offset_and_mismatch(self):
        # 実配信開始位置があればそれを正とする（要求位置を信じない）
        self.assertEqual(
            yt_core.sabr_actual_offset({"actualStart": 490.5}, 492), 490.5)
        self.assertEqual(
            yt_core.sabr_actual_offset({"actualStart": None}, 492), 492)
        self.assertEqual(yt_core.sabr_actual_offset({}, 492), 492)
        self.assertEqual(yt_core.sabr_actual_offset(None, "x"), 0.0)
        # 先頭から配信されたら不一致（表示だけずらさない）
        self.assertTrue(yt_core.sabr_start_mismatch(492, 0))
        self.assertFalse(yt_core.sabr_start_mismatch(492, 490.5))
        self.assertFalse(yt_core.sabr_start_mismatch(492, None))
        self.assertFalse(yt_core.sabr_start_mismatch(10, 0))

    def test_parse_event(self):
        ready = yt_core.parse_sabr_event(
            '{"event":"ready","port":12345,"videoItag":137}')
        self.assertEqual(ready["port"], 12345)
        err = yt_core.parse_sabr_event(
            '{"event":"error","message":"LOGIN_REQUIRED"}')
        self.assertEqual(err["message"], "LOGIN_REQUIRED")
        self.assertIsNone(yt_core.parse_sabr_event("[sabr-relay] log"))
        self.assertIsNone(yt_core.parse_sabr_event("{broken"))
        self.assertIsNone(yt_core.parse_sabr_event(""))

    def test_build_command(self):
        cmd = yt_core.build_sabr_command(
            "deno", os.path.join("tools", "sabr-relay"),
            "abcdefghijk", "data/cookies.txt",
            quality_cap=720, start_seconds=90)
        self.assertEqual(cmd[0], "deno")
        self.assertIn("--allow-net", cmd)
        self.assertIn("--allow-read=data/cookies.txt", cmd)
        self.assertIn("abcdefghijk", cmd)
        self.assertEqual(cmd[cmd.index("--height") + 1], "720")
        self.assertEqual(cmd[cmd.index("--start") + 1], "90.000")
        self.assertEqual(cmd[cmd.index("--port") + 1], "0")

class TestShorts(unittest.TestCase):
    def test_shorts_url(self):
        self.assertTrue(yt_core.is_shorts_entry(
            {"url": "https://www.youtube.com/shorts/abcdefghijk"}))
        self.assertTrue(yt_core.is_shorts_url(
            "https://www.youtube.com/shorts/abcdefghijk"))

    def test_vertical_short(self):
        self.assertTrue(yt_core.is_shorts_entry(
            {"duration": 60, "width": 1080, "height": 1920}))
        self.assertTrue(yt_core.is_shorts_entry(
            {"duration": 180, "width": 1000, "height": 1000}))

    def test_normal_video(self):
        self.assertFalse(yt_core.is_shorts_entry(
            {"duration": 60, "width": 1920, "height": 1080}))
        self.assertFalse(yt_core.is_shorts_entry(
            {"duration": 600, "width": 1080, "height": 1920}))

    def test_unknown_dims_not_judged(self):
        # 寸法不明の短い通常動画を誤判定しない
        self.assertFalse(yt_core.is_shorts_entry({"duration": 30}))

    def test_video_id(self):
        self.assertEqual(
            yt_core.video_id_from_url(
                "https://www.youtube.com/watch?v=abcdefghijk&t=10"),
            "abcdefghijk")
        self.assertEqual(
            yt_core.video_id_from_url("https://youtu.be/abcdefghijk"),
            "abcdefghijk")
        self.assertIsNone(yt_core.video_id_from_url("https://example.com/"))


class TestChannelRss(unittest.TestCase):
    def test_normalize(self):
        cid = "UC" + "a" * 22
        self.assertEqual(yt_core.normalize_channel_id(cid), cid)
        self.assertEqual(
            yt_core.normalize_channel_id(
                f"https://www.youtube.com/channel/{cid}/videos"), cid)
        self.assertIsNone(yt_core.normalize_channel_id("@somehandle"))
        self.assertIsNone(yt_core.normalize_channel_id(""))

    def test_playlist_id(self):
        cid = "UC" + "a" * 22
        self.assertEqual(yt_core.uploads_playlist_id(cid, "videos"),
                         "UULF" + "a" * 22)
        self.assertEqual(yt_core.uploads_playlist_id(cid, "shorts"),
                         "UUSH" + "a" * 22)
        self.assertIn("playlist_id=UULF", yt_core.rss_url_for_channel(cid))

    def test_parse_rss(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
 <title>テストチャンネル</title>
 <entry>
  <yt:videoId>abcdefghijk</yt:videoId>
  <title>動画その1</title>
  <published>2026-12-26T00:00:00+00:00</published>
  <author><name>テストチャンネル</name></author>
 </entry>
 <entry>
  <yt:videoId>lmnopqrstuv</yt:videoId>
  <title>動画その2</title>
  <published>2026-12-25T00:00:00+00:00</published>
  <author><name>テストチャンネル</name></author>
 </entry>
</feed>"""
        items = yt_core.parse_rss(xml)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["id"], "abcdefghijk")
        self.assertEqual(items[0]["title"], "動画その1")
        self.assertEqual(items[0]["channel"], "テストチャンネル")
        self.assertEqual(items[0]["url"],
                         "https://www.youtube.com/watch?v=abcdefghijk")

    def test_parse_rss_broken(self):
        self.assertEqual(yt_core.parse_rss("not xml"), [])


class TestHistorySettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_history_roundtrip(self):
        path = os.path.join(self.dir, "history.json")
        store = yt_core.HistoryStore(path)
        store.record("abcdefghijk", "題名", "チャンネル",
                     "https://www.youtube.com/watch?v=abcdefghijk",
                     position=120, duration=600)
        store.record("lmnopqrstuv", "題名2", "チャンネル2", "")
        # 同じ動画を再記録すると先頭へ移動し重複しない
        store.record("abcdefghijk", "題名", "チャンネル", "",
                     position=200, duration=600)
        self.assertEqual(len(store.items), 2)
        self.assertEqual(store.items[0]["id"], "abcdefghijk")
        again = yt_core.HistoryStore(path)
        self.assertEqual(again.get("abcdefghijk")["position"], 200)
        again.update_position("abcdefghijk", 300)
        self.assertEqual(
            yt_core.HistoryStore(path).get("abcdefghijk")["position"], 300)

    def test_resume_position(self):
        self.assertEqual(yt_core.resume_position(
            {"position": 120, "duration": 600}), 120)
        self.assertEqual(yt_core.resume_position(
            {"position": 5, "duration": 600}), 0.0)
        self.assertEqual(yt_core.resume_position(
            {"position": 595, "duration": 600}), 0.0)
        self.assertEqual(yt_core.resume_position(None), 0.0)

    def test_settings_roundtrip_and_broken(self):
        path = os.path.join(self.dir, "settings.json")
        settings = yt_core.load_settings(path)  # 無ければ既定値
        self.assertEqual(settings["quality_cap"], 1080)
        settings["quality_cap"] = 720
        yt_core.save_settings(path, settings)
        self.assertEqual(yt_core.load_settings(path)["quality_cap"], 720)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(yt_core.load_settings(path)["quality_cap"], 1080)

    def test_cc_on_setting_persisted(self):
        # 字幕ON/OFFは既定ONで、OFFが次回起動（再読み込み）へ残る
        self.assertFalse(yt_core.DEFAULT_SETTINGS["cc_on"])
        path = os.path.join(self.dir, "settings.json")
        self.assertFalse(yt_core.load_settings(path)["cc_on"])
        settings = yt_core.load_settings(path)
        settings["cc_on"] = False
        yt_core.save_settings(path, settings)
        self.assertFalse(yt_core.load_settings(path)["cc_on"])
        # 真偽値でない壊れた値は既定のONへ戻す
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"cc_on": "off"}, f)
        self.assertFalse(yt_core.load_settings(path)["cc_on"])

    def test_cc_on_wiring_in_player(self):
        # 起動時復元・字幕バー/全画面CC/設定画面の連動が結線されている
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "youtube_player.py"),
                  encoding="utf-8") as f:
            src = f.read()
        self.assertIn('self.cc_on = bool(self.settings.get("cc_on", False))',
                      src)
        self.assertIn("self.cc_btn.setChecked(self.cc_on)", src)
        self.assertIn('self.update_setting("cc_on", self.cc_on)', src)
        self.assertIn("self._sync_fs_cc_button()", src)
        self.assertIn("self.host.cc_btn.setChecked(bool(v))", src)

    def test_setting_choices_keep_saved_values(self):
        # 選択式UIにしても保存値はプルダウン時代と同じ
        self.assertEqual(
            [v for _label, v in yt_core.SETTING_CHOICES["theme"]],
            ["light", "dark"])
        self.assertEqual(
            [v for _label, v in yt_core.SETTING_CHOICES["quality_cap"]],
            [360, 480, 720, 1080, 1440, 2160])
        for key, choices in yt_core.SETTING_CHOICES.items():
            for _label, value in choices:
                self.assertEqual(
                    yt_core.setting_choice_value(key, value), value)
            # 不正値・未設定は既定値に寄せる
            self.assertEqual(
                yt_core.setting_choice_value(key, "bogus"),
                yt_core.DEFAULT_SETTINGS[key])
            self.assertEqual(
                yt_core.setting_choice_value(key, None),
                yt_core.DEFAULT_SETTINGS[key])


def _fmt(**kw):
    base = {"url": "https://example.com/x", "vcodec": "none",
            "acodec": "none", "height": None, "fps": 30, "tbr": 1000,
            "abr": None}
    base.update(kw)
    return base


class TestFormatSelect(unittest.TestCase):
    def setUp(self):
        self.info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, url="v-vp9-1080"),
            _fmt(vcodec="avc1.640028", height=1080, url="v-avc-1080"),
            _fmt(vcodec="vp09.00.51.08", height=2160, url="v-vp9-2160"),
            _fmt(vcodec="vp09.00.31.08", height=720, url="v-vp9-720"),
            _fmt(acodec="opus", abr=160, url="a-opus"),
            _fmt(acodec="mp4a.40.2", abr=128, url="a-aac"),
        ]}

    def test_vp9_1080_cap(self):
        video, audio = yt_core.select_formats(self.info, 1080, "vp9")
        self.assertEqual(video["url"], "v-vp9-1080")
        self.assertEqual(audio["url"], "a-opus")

    def test_avc_pref(self):
        video, _ = yt_core.select_formats(self.info, 1080, "avc")
        self.assertEqual(video["url"], "v-avc-1080")

    def test_cap_720(self):
        video, _ = yt_core.select_formats(self.info, 720, "vp9")
        self.assertEqual(video["url"], "v-vp9-720")

    def test_default_prefers_m3u8_video(self):
        # 環境変数なし（既定 auto）: 音声にも m3u8 があるので
        # 従来どおり m3u8 映像・音声で揃える
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-https", format_id="137", protocol="https"),
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=128, url="a-m3u8", format_id="251",
                 protocol="m3u8_native"),
            _fmt(acodec="opus", abr=160, url="a-https", format_id="252",
                 protocol="https"),
        ]}
        clean = {yt_core.VIDEO_PROTO_ENV: "",
                 yt_core.PREFER_HTTPS_ENV: ""}
        with mock.patch.dict(os.environ, clean):
            video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-m3u8")
        self.assertEqual(audio["url"], "a-m3u8")

    def test_default_aligns_https_when_audio_is_https_only(self):
        # HVScH48KGGA と同じケース: 映像は m3u8 / https 両方あるが、
        # 音声は https のみ。既定（auto）で https + https に揃う。
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-https", format_id="248", protocol="https"),
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=160, url="a-https", format_id="251",
                 protocol="https"),
        ]}
        clean = {yt_core.VIDEO_PROTO_ENV: "",
                 yt_core.PREFER_HTTPS_ENV: ""}
        with mock.patch.dict(os.environ, clean):
            video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-https")
        self.assertEqual(video["protocol"], "https")
        self.assertEqual(audio["url"], "a-https")
        self.assertEqual(audio["protocol"], "https")

    def test_explicit_m3u8_allows_m3u8_video_with_https_only_audio(self):
        # YT_PLAYER_VIDEO_PROTO=m3u8 の明示指定は音声が https のみでも優先
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-https", format_id="248", protocol="https"),
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=160, url="a-https", format_id="251",
                 protocol="https"),
        ]}
        env = {yt_core.VIDEO_PROTO_ENV: "m3u8",
               yt_core.PREFER_HTTPS_ENV: ""}
        with mock.patch.dict(os.environ, env):
            video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-m3u8")
        self.assertEqual(video["protocol"], "m3u8_native")
        self.assertEqual(audio["url"], "a-https")

    def test_auto_falls_back_to_other_protocol_when_target_missing(self):
        clean = {yt_core.VIDEO_PROTO_ENV: "",
                 yt_core.PREFER_HTTPS_ENV: ""}
        # 音声が https のみ（auto -> https）でも、https 映像が無ければ
        # m3u8 映像にフォールバックする
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=160, url="a-https", format_id="251",
                 protocol="https"),
        ]}
        with mock.patch.dict(os.environ, clean):
            video, _ = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-m3u8")
        # 逆に音声が m3u8 のみ（auto -> m3u8）でも、m3u8 映像が無ければ
        # https 映像にフォールバックする
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-https", format_id="137", protocol="https"),
            _fmt(acodec="opus", abr=128, url="a-m3u8", format_id="251",
                 protocol="m3u8_native"),
        ]}
        with mock.patch.dict(os.environ, clean):
            video, _ = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-https")

    def test_https_video_pref_env_selects_https(self):
        # YT_PLAYER_VIDEO_PROTO=https で https 映像を優先する
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-https", format_id="137", protocol="https"),
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=128, url="a-m3u8", format_id="251",
                 protocol="m3u8_native"),
            _fmt(acodec="opus", abr=160, url="a-https", format_id="252",
                 protocol="https"),
        ]}
        env = {yt_core.VIDEO_PROTO_ENV: "https",
               yt_core.PREFER_HTTPS_ENV: ""}
        with mock.patch.dict(os.environ, env):
            video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-https")
        self.assertEqual(video["protocol"], "https")
        # 音声候補は https 優先時も m3u8 優先のまま
        self.assertEqual(audio["url"], "a-m3u8")

    def test_prefer_https_flag_env_selects_https(self):
        # YT_PLAYER_PREFER_HTTPS_VIDEO=1 の別名でも https 映像を優先
        # （音声に m3u8 があっても https 映像）
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-https", format_id="137", protocol="https"),
            _fmt(vcodec="vp09.00.40.08", height=1080,
                 url="v-m3u8", format_id="614", protocol="m3u8_native"),
            _fmt(acodec="opus", abr=128, url="a-m3u8", format_id="251",
                 protocol="m3u8_native"),
        ]}
        env = {yt_core.VIDEO_PROTO_ENV: "",
               yt_core.PREFER_HTTPS_ENV: "1"}
        with mock.patch.dict(os.environ, env):
            video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-https")
        self.assertEqual(audio["url"], "a-m3u8")

    def test_video_proto_pref_values(self):
        # 未指定は auto（音声候補に合わせて自動で揃える）
        self.assertEqual(yt_core.video_proto_pref({}), "auto")
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.VIDEO_PROTO_ENV: "m3u8"}), "m3u8")
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.VIDEO_PROTO_ENV: "https"}), "https")
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.VIDEO_PROTO_ENV: " HTTPS "}), "https")
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.PREFER_HTTPS_ENV: "1"}), "https")
        # 明示した m3u8 がフラグより優先される
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.VIDEO_PROTO_ENV: "m3u8",
             yt_core.PREFER_HTTPS_ENV: "1"}), "m3u8")
        # 知らない値は既定（auto）に落とす
        self.assertEqual(yt_core.video_proto_pref(
            {yt_core.VIDEO_PROTO_ENV: "ftp"}), "auto")

    def test_resolve_video_proto_auto_and_log(self):
        both = {"formats": [
            _fmt(vcodec="vp09", height=1080, url="v",
                 protocol="m3u8_native"),
            _fmt(acodec="opus", url="a1", protocol="m3u8_native"),
        ]}
        self.assertTrue(yt_core.audio_has_m3u8(both))
        self.assertEqual(yt_core.resolve_video_proto(both, env={}),
                         ("m3u8", "auto -> m3u8"))
        https_only = {"formats": [
            _fmt(vcodec="vp09", height=1080, url="v", protocol="https"),
            _fmt(acodec="opus", url="a1", protocol="https"),
        ]}
        self.assertFalse(yt_core.audio_has_m3u8(https_only))
        self.assertEqual(
            yt_core.resolve_video_proto(https_only, env={}),
            ("https", "auto -> https (audio has no m3u8)"))
        # 明示指定は環境変数の出どころ付きで返す
        self.assertEqual(
            yt_core.resolve_video_proto(
                both, env={yt_core.VIDEO_PROTO_ENV: "https"}),
            ("https", "https (env YT_PLAYER_VIDEO_PROTO='https')"))
        self.assertEqual(
            yt_core.resolve_video_proto(
                both, env={yt_core.PREFER_HTTPS_ENV: "1"}),
            ("https", "https (env YT_PLAYER_PREFER_HTTPS_VIDEO='1')"))

    def test_combined_only(self):
        info = {"formats": [_fmt(vcodec="avc1", acodec="mp4a",
                                  height=720, url="combined")]}
        video, audio = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "combined")
        self.assertIsNone(audio)

    def test_no_formats(self):
        self.assertEqual(yt_core.select_formats({}, 1080, "vp9"), (None, None))

    def test_audio_candidates_interleave_codecs(self):
        info = {"formats": [
            _fmt(acodec="opus", abr=128, url="opus-high",
                 format_id="251"),
            _fmt(acodec="opus", abr=64, url="opus-low",
                 format_id="250"),
            _fmt(acodec="mp4a.40.2", abr=128, url="aac",
                 format_id="140"),
        ]}
        urls = [f["url"] for f in yt_core.audio_candidates(info)]
        self.assertEqual(urls, ["opus-high", "aac", "opus-low"])

    def test_edl(self):
        edl = yt_core.build_edl("https://v.example/abc", "https://a.example/de")
        self.assertTrue(edl.startswith("edl://!new_stream;!no_clip;"))
        self.assertIn("media_type=video;%21%https://v.example/abc", edl)
        self.assertIn("media_type=audio;%20%https://a.example/de", edl)


class FormatExcludeTest(unittest.TestCase):
    """低速リトライ時に同じ format_id を除いて選び直すための除外引数"""

    def setUp(self):
        self.info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 format_id="248", protocol="https", url="v-248"),
            _fmt(vcodec="avc1.640028", height=1080, tbr=2500,
                 format_id="137", protocol="https", url="v-137"),
            _fmt(vcodec="av01.0.08M.08", height=1080, tbr=2500,
                 format_id="399", protocol="https", url="v-399"),
            _fmt(vcodec="avc1.64001F", height=720, tbr=1500,
                 format_id="136", protocol="https", url="v-136"),
            _fmt(acodec="opus", abr=160, format_id="251",
                 protocol="https", url="a-251"),
            _fmt(acodec="mp4a.40.2", abr=128, format_id="140",
                 protocol="https", url="a-140"),
            _fmt(acodec="opus", abr=64, format_id="250",
                 protocol="https", url="a-250"),
        ]}
        self.clean_env = {yt_core.VIDEO_PROTO_ENV: "",
                          yt_core.PREFER_HTTPS_ENV: ""}

    def _select(self, **kw):
        with mock.patch.dict(os.environ, self.clean_env):
            return yt_core.select_formats(self.info, 1080, "vp9", **kw)

    def test_default_none_keeps_previous_behavior(self):
        # 引数未指定なら従来どおり VP9(248) / Opus(251) が先頭
        video, audio = self._select()
        self.assertEqual(video["format_id"], "248")
        self.assertEqual(audio["format_id"], "251")
        # 明示 None と空リストでも同じ
        for kw in ({"exclude_video_ids": None,
                    "exclude_audio_ids": None},
                   {"exclude_video_ids": [], "exclude_audio_ids": []}):
            video, audio = self._select(**kw)
            self.assertEqual(video["format_id"], "248")
            self.assertEqual(audio["format_id"], "251")

    def test_excludes_same_video_and_audio_ids(self):
        # 248(VP9) と 251(Opus 160k) を除外すると 137(H.264) に変わり、
        # 音声は Opus 優先のまま次点の 250(Opus 64k) になる
        video, audio = self._select(exclude_video_ids=["248"],
                                    exclude_audio_ids=["251"])
        self.assertEqual(video["format_id"], "137")
        self.assertEqual(audio["format_id"], "250")
        # Opus を全部除外すれば AAC(140) に変わる
        _, audio = self._select(exclude_audio_ids=["251", "250"])
        self.assertEqual(audio["format_id"], "140")
        # 137 も除外すれば次点の 399(AV1)
        video, _ = self._select(exclude_video_ids=["248", "137"])
        self.assertEqual(video["format_id"], "399")

    def test_exclude_compares_format_id_as_string(self):
        # 数値で渡されても文字列の format_id と一致させて除外する
        video, audio = self._select(exclude_video_ids=[248],
                                    exclude_audio_ids=[251, 250])
        self.assertEqual(video["format_id"], "137")
        self.assertEqual(audio["format_id"], "140")

    def test_safety_valve_restores_original_when_all_excluded(self):
        # 映像・音声とも全件除外されても再生不能にせず元の候補から選ぶ
        video, audio = self._select(
            exclude_video_ids=["248", "137", "399", "136"],
            exclude_audio_ids=["251", "140", "250"])
        self.assertEqual(video["format_id"], "248")
        self.assertEqual(audio["format_id"], "251")

    def test_safety_valve_applies_per_side(self):
        # 音声だけ全件除外された場合、音声だけ元に戻し映像は除外を続ける
        video, audio = self._select(
            exclude_video_ids=["248"],
            exclude_audio_ids=["251", "140", "250"])
        self.assertEqual(video["format_id"], "137")
        self.assertEqual(audio["format_id"], "251")

    def test_falls_back_to_combined_when_video_only_all_excluded(self):
        # 映像単体を全件除外しても、一体型(18)が残っていればそれで再生する
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, format_id="248",
                 protocol="https", url="v-248"),
            _fmt(vcodec="avc1.42001E", acodec="mp4a.40.2", height=360,
                 format_id="18", protocol="https", url="v-18"),
            _fmt(acodec="opus", abr=160, format_id="251",
                 protocol="https", url="a-251"),
        ]}
        with mock.patch.dict(os.environ, self.clean_env):
            video, audio = yt_core.select_formats(
                info, 1080, "vp9", exclude_video_ids=["248"])
        self.assertEqual(video["format_id"], "18")
        self.assertIsNone(audio)


class TestSubtitles(unittest.TestCase):
    def test_parse_json3(self):
        text = json.dumps({"events": [
            {"tStartMs": 0, "dDurationMs": 2000,
             "segs": [{"utf8": "こんにちは"}]},
            {"tStartMs": 2000, "dDurationMs": 2000,
             "segs": [{"utf8": "世界"}, {"utf8": "です"}]},
            {"tStartMs": 5000, "segs": [{"utf8": "\n"}]},
        ]})
        cues = yt_core.parse_json3(text)
        self.assertEqual(len(cues), 2)
        self.assertEqual(yt_core.cue_at(cues, 0.5), "こんにちは")
        self.assertEqual(yt_core.cue_at(cues, 2.5), "世界です")
        self.assertEqual(yt_core.cue_at(cues, 10), "")

    def test_parse_vtt(self):
        text = ("WEBVTT\n\n"
                "00:00:01.000 --> 00:00:03.000\n"
                "<c>hello</c> world\n\n"
                "00:00:04.500 --> 00:00:06.000\n"
                "second line\n")
        cues = yt_core.parse_vtt(text)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].text, "hello world")
        self.assertEqual(yt_core.cue_at(cues, 5.0), "second line")

    def test_track_choice(self):
        info = {
            "subtitles": {"en": [{"ext": "json3", "url": "u-en",
                                   "name": "English"}]},
            "automatic_captions": {
                "ja": [{"ext": "json3", "url": "u-ja-auto", "name": "日本語"}],
                "en": [{"ext": "vtt", "url": "u-en-auto", "name": "English"}],
            },
        }
        tracks = yt_core.list_subtitle_tracks(info)
        chosen = yt_core.choose_subtitle_track(tracks, "ja", "en")
        self.assertEqual(chosen.url, "u-ja-auto")
        # 投稿者字幕の日本語があればそちらが最優先
        info["subtitles"]["ja"] = [{"ext": "json3", "url": "u-ja",
                                     "name": "日本語"}]
        tracks = yt_core.list_subtitle_tracks(info)
        self.assertEqual(
            yt_core.choose_subtitle_track(tracks, "ja", "en").url, "u-ja")

    def test_subtitle_controls_no_tracks_disabled(self):
        state = yt_core.subtitle_control_state(has_video=True)
        self.assertFalse(state["lang_enabled"])
        self.assertFalse(state["cc_enabled"])
        self.assertFalse(state["list_enabled"])
        self.assertEqual(state["placeholder"], "字幕なし")
        self.assertEqual(state["status"], "字幕なし")
        # 字幕欄の「字幕なし」は数秒で消す一時表示（言語欄は残る）
        self.assertTrue(state["status_transient"])
        self.assertGreater(yt_core.SUBTITLE_NONE_STATUS_MS, 0)
        self.assertIn("字幕データがありません", state["tooltip"])

    def test_subtitle_controls_loading_disabled(self):
        state = yt_core.subtitle_control_state(
            has_video=True, loading=True, track_count=3, cue_count=10)
        self.assertFalse(state["lang_enabled"])
        self.assertFalse(state["cc_enabled"])
        self.assertFalse(state["list_enabled"])
        self.assertEqual(state["placeholder"], "字幕取得中…")
        self.assertEqual(state["status"], "字幕取得中…")

    def test_subtitle_controls_ready_enabled(self):
        state = yt_core.subtitle_control_state(
            has_video=True, track_count=2, cue_count=10)
        self.assertTrue(state["lang_enabled"])
        self.assertTrue(state["cc_enabled"])
        self.assertTrue(state["list_enabled"])
        self.assertEqual(state["status"], "")

    def test_subtitle_controls_tracks_but_no_cues(self):
        # トラックはあるが本文が取れない: 言語だけ選び直せる
        state = yt_core.subtitle_control_state(
            has_video=True, track_count=2, cue_count=0)
        self.assertTrue(state["lang_enabled"])
        self.assertFalse(state["cc_enabled"])
        self.assertFalse(state["list_enabled"])
        self.assertEqual(state["status"], "字幕を取得できません")
        self.assertFalse(state.get("status_transient", False))

    def test_subtitle_controls_live_waiting_then_ready(self):
        waiting = yt_core.subtitle_control_state(
            has_video=True, track_count=1, cue_count=0,
            live_waiting=True)
        self.assertTrue(waiting["lang_enabled"])
        self.assertFalse(waiting["cc_enabled"])
        self.assertFalse(waiting["list_enabled"])
        self.assertEqual(waiting["status"], "字幕取得中…")
        # 字幕が後から来たら有効化される
        ready = yt_core.subtitle_control_state(
            has_video=True, track_count=1, cue_count=5,
            live_waiting=True)
        self.assertTrue(ready["cc_enabled"])
        self.assertTrue(ready["list_enabled"])

    def test_subtitle_controls_idle_before_playback(self):
        state = yt_core.subtitle_control_state()
        self.assertFalse(state["lang_enabled"])
        self.assertFalse(state["cc_enabled"])
        self.assertFalse(state["list_enabled"])
        self.assertEqual(state["status"], "")


class TestLabels(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(yt_core.format_time(65), "1:05")
        self.assertEqual(yt_core.format_time(3661), "1:01:01")
        self.assertEqual(yt_core.format_time(None), "--:--")

    def test_live_behind_hysteresis_no_flicker(self):
        # 通常遅延が旧閾値5秒付近で揺れても表示は出ない
        state = None
        for behind in (4.6, 5.4, 4.8, 5.6, 5.0, 5.9, 4.7):
            shown, state = yt_core.update_live_behind(state, behind)
            self.assertIsNone(shown)
        # 明確に巻き戻したら表示され、閾値付近へ戻ってもすぐ消えない
        for _ in range(20):
            shown, state = yt_core.update_live_behind(state, 30.0)
        self.assertIsNotNone(shown)
        self.assertAlmostEqual(shown, 30.0, delta=1.0)
        for behind in (6.0, 5.5, 6.5, 5.2):
            shown, state = yt_core.update_live_behind(state, behind)
        # 平滑化が進んでも5秒以下に落ちるまでは表示が残る
        for _ in range(40):
            shown, state = yt_core.update_live_behind(state, 3.0)
        self.assertIsNone(shown)

    def test_live_behind_invalid_input(self):
        shown, state = yt_core.update_live_behind(None, None)
        self.assertIsNone(shown)
        shown, state = yt_core.update_live_behind(state, -10)
        self.assertIsNone(shown)

    def test_entry_label_shorts_badge(self):
        label = yt_core.entry_label(
            {"title": "短い動画", "channel": "ch", "duration": 45,
             "is_shorts": True})
        self.assertTrue(label.startswith("[Shorts]"))
        self.assertIn("短い動画", label)

    def test_chapters(self):
        chapters = yt_core.chapters_from_info({"chapters": [
            {"start_time": 60, "title": "本編"},
            {"start_time": 0, "title": "導入"},
        ]})
        self.assertEqual([c.title for c in chapters], ["導入", "本編"])



class ShareTest(unittest.TestCase):
    """共有ボタン・再生中URL表示の純関数。"""

    VID = "dQw4w9WgXcQ"

    def test_canonical_watch_and_shorts(self):
        self.assertEqual(
            yt_core.canonical_video_url(self.VID),
            f"https://www.youtube.com/watch?v={self.VID}")
        self.assertEqual(
            yt_core.canonical_video_url(self.VID, is_shorts=True),
            f"https://www.youtube.com/shorts/{self.VID}")
        self.assertIsNone(yt_core.canonical_video_url("short"))
        self.assertIsNone(yt_core.canonical_video_url(None))

    def test_canonical_start_position(self):
        self.assertEqual(
            yt_core.canonical_video_url(self.VID, start_seconds=83.9),
            f"https://www.youtube.com/watch?v={self.VID}&t=83s")
        self.assertEqual(
            yt_core.canonical_video_url(
                self.VID, is_shorts=True, start_seconds=5),
            f"https://www.youtube.com/shorts/{self.VID}?t=5s")
        # 先頭・不正値は付けない
        self.assertNotIn("t=", yt_core.canonical_video_url(
            self.VID, start_seconds=0))
        self.assertNotIn("t=", yt_core.canonical_video_url(
            self.VID, start_seconds="x"))

    def test_share_url_from_entry_and_info(self):
        self.assertEqual(
            yt_core.share_url(entry={"id": self.VID}),
            f"https://www.youtube.com/watch?v={self.VID}")
        self.assertEqual(
            yt_core.share_url(entry={"id": self.VID, "is_shorts": True}),
            f"https://www.youtube.com/shorts/{self.VID}")
        # info が entry より優先（プレイリスト先頭再生など）
        self.assertEqual(
            yt_core.share_url(entry={"id": "aaaaaaaaaaa"},
                              info={"id": self.VID}),
            f"https://www.youtube.com/watch?v={self.VID}")
        self.assertIsNone(yt_core.share_url())
        self.assertIsNone(yt_core.share_url(entry={"kind": "album",
                                                  "browse_id": "MPREb_x"}))

    def test_share_url_music_is_watch(self):
        # Musicの曲は縦長でも watch 形式
        self.assertEqual(
            yt_core.share_url(entry={"id": self.VID, "kind": "song",
                                     "is_shorts": True}),
            f"https://www.youtube.com/watch?v={self.VID}")

    def test_embed_code(self):
        code = yt_core.embed_code(self.VID, title='a"b<c>')
        self.assertIn(
            f'src="https://www.youtube.com/embed/{self.VID}"', code)
        self.assertIn("allowfullscreen", code)
        self.assertIn("&quot;", code)
        self.assertIn("?start=30", yt_core.embed_code(
            self.VID, start_seconds=30))
        self.assertIsNone(yt_core.embed_code("bad"))

    def test_share_destinations(self):
        url = f"https://www.youtube.com/watch?v={self.VID}&t=83s"
        x = yt_core.share_destination_url("x", url, "題名 テスト")
        self.assertTrue(x.startswith("https://twitter.com/intent/tweet?"))
        self.assertIn("url=https%3A%2F%2Fwww.youtube.com", x)
        line = yt_core.share_destination_url("line", url)
        self.assertTrue(line.startswith(
            "https://social-plugins.line.me/lineit/share?url="))
        mail = yt_core.share_destination_url("email", url, "題名")
        self.assertTrue(mail.startswith("mailto:?"))
        self.assertIn("subject=", mail)
        self.assertIsNone(yt_core.share_destination_url("myspace", url))
        self.assertIsNone(yt_core.share_destination_url("x", ""))


if __name__ == "__main__":
    unittest.main()


class TestLoginCookies(unittest.TestCase):
    def test_has_login_cookies(self):
        self.assertTrue(yt_core.has_login_cookies(
            {"SAPISID": "x", "SID": "y"}))
        self.assertTrue(yt_core.has_login_cookies(
            {"__Secure-3PAPISID": "x", "__Secure-3PSID": "y"}))
        self.assertFalse(yt_core.has_login_cookies({"SAPISID": "x"}))
        self.assertFalse(yt_core.has_login_cookies({}))

    def test_sapisidhash(self):
        import hashlib
        expected = hashlib.sha1(
            b"1700000000 dummy https://www.youtube.com").hexdigest()
        self.assertEqual(
            yt_core.sapisidhash("dummy", timestamp=1700000000),
            f"SAPISIDHASH 1700000000_{expected}")

    def test_cookie_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cookies.txt")
            yt_core.write_cookies_netscape(path, [
                {"name": "SAPISID", "value": "dummy1",
                 "domain": ".youtube.com", "path": "/",
                 "secure": True, "expires": 2000000000},
                {"name": "SID", "value": "dummy2",
                 "domain": ".google.com", "path": "/",
                 "secure": True, "expires": 0},
                {"name": "OTHER", "value": "dummy3",
                 "domain": ".example.com", "path": "/",
                 "secure": False, "expires": 0},
            ])
            cookies = yt_core.load_cookies_file(path)
            self.assertEqual(cookies["SAPISID"], "dummy1")
            self.assertEqual(cookies["SID"], "dummy2")
            self.assertNotIn("OTHER", cookies)  # youtube/google系のみ
            self.assertTrue(yt_core.has_login_cookies(cookies))

    def test_innertube_headers(self):
        headers = yt_core.innertube_headers(
            {"SAPISID": "dummy", "SID": "dummy2"}, timestamp=1700000000)
        self.assertTrue(headers["Authorization"].startswith(
            "SAPISIDHASH 1700000000_"))
        self.assertIn("SAPISID=dummy", headers["Cookie"])
        self.assertEqual(headers["X-Origin"], "https://www.youtube.com")


class TestPremiumAdContext(unittest.TestCase):
    def test_should_use_ad_context(self):
        # 非Premium確定時のみ付ける
        self.assertTrue(yt_core.should_use_ad_context(True, False))
        self.assertFalse(yt_core.should_use_ad_context(True, True))
        self.assertFalse(yt_core.should_use_ad_context(True, None))
        self.assertFalse(yt_core.should_use_ad_context(False, False))
        # 上書き
        self.assertTrue(yt_core.should_use_ad_context(
            True, None, "non_premium"))
        self.assertFalse(yt_core.should_use_ad_context(
            True, False, "premium"))

    def test_premium_format_preferred(self):
        info = {"formats": [
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2500,
                 url="v-normal", format_note="1080p"),
            _fmt(vcodec="vp09.00.40.08", height=1080, tbr=2400,
                 url="v-premium", format_note="1080p Premium"),
            _fmt(acodec="opus", abr=160, url="a-opus"),
        ]}
        video, _ = yt_core.select_formats(info, 1080, "vp9")
        self.assertEqual(video["url"], "v-premium")
        self.assertTrue(yt_core.is_premium_format(info["formats"][1]))
        self.assertFalse(yt_core.is_premium_format(info["formats"][0]))


class TestInnerTubeParsers(unittest.TestCase):
    def test_browse_videos(self):
        data = {"contents": [
            {"richItemRenderer": {"content": {"videoRenderer": {
                "videoId": "abcdefghijk",
                "title": {"runs": [{"text": "通常動画"}]},
                "ownerText": {"runs": [{
                    "text": "チャンネルA",
                    "navigationEndpoint": {"browseEndpoint": {
                        "browseId": "UC" + "a" * 22}}}]},
                "lengthText": {"simpleText": "12:34"}}}}},
            {"playlistVideoRenderer": {
                "videoId": "lmnopqrstuv", "setVideoId": "set123",
                "title": {"runs": [{"text": "リスト内動画"}]},
                "shortBylineText": {"runs": [{"text": "チャンネルB"}]},
                "lengthText": {"simpleText": "3:00"}}},
            {"reelItemRenderer": {"videoId": "xyz12345678",
                                  "headline": {"simpleText": "ショート"}}},
            {"lockupViewModel": {
                "contentId": "lockup12345",
                "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                "metadata": {"lockupMetadataViewModel": {
                    "title": {"content": "新しい形式の動画"},
                    "metadata": {"contentMetadataViewModel": {
                        "metadataRows": [{"metadataParts": [
                            {"text": {"content": "チャンネルC"}}]}]}}}},
                "contentImage": {"thumbnailViewModel": {"overlays": [
                    {"thumbnailBottomOverlayViewModel": {"badges": [
                        {"thumbnailBadgeViewModel": {"text": "5:30"}}]}}]}}}},
        ]}
        entries = yt_core.parse_innertube_videos(data)
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0]["channel"], "チャンネルA")
        self.assertEqual(entries[0]["channel_id"], "UC" + "a" * 22)
        self.assertEqual(entries[0]["duration"], 754)
        self.assertEqual(entries[1]["set_video_id"], "set123")
        self.assertTrue(entries[2]["is_shorts"])
        self.assertEqual(entries[3]["title"], "新しい形式の動画")
        self.assertEqual(entries[3]["duration"], 330)

    def test_playlists(self):
        data = {"contents": [
            {"gridPlaylistRenderer": {
                "playlistId": "PLabc123",
                "title": {"runs": [{"text": "マイリスト"}]},
                "videoCountShortText": {"simpleText": "12 本"}}},
            {"lockupViewModel": {
                "contentId": "PLdef456",
                "contentType": "LOCKUP_CONTENT_TYPE_PLAYLIST",
                "metadata": {"lockupMetadataViewModel": {
                    "title": {"content": "新しいリスト"}}}}},
        ]}
        playlists = yt_core.parse_innertube_playlists(data)
        self.assertEqual([p["id"] for p in playlists],
                         ["PLabc123", "PLdef456"])
        self.assertEqual(playlists[0]["title"], "マイリスト")

    def test_account_info_and_premium(self):
        data = {
            "header": {"activeAccountHeaderRenderer": {
                "accountName": {"simpleText": "テスト太郎"},
                "channelHandle": {"simpleText": "@testtaro"}}},
            "sections": [{"items": [
                {"compactLinkRenderer": {
                    "title": {"runs": [{"text": "Premium の特典"}]}}}]}],
        }
        account = yt_core.parse_account_info(data)
        self.assertEqual(account["name"], "テスト太郎")
        self.assertEqual(account["handle"], "@testtaro")
        self.assertIs(account["premium"], True)

        data2 = {"header": {"activeAccountHeaderRenderer": {
            "accountName": {"simpleText": "テスト花子"}}},
            "items": [{"title": {"simpleText": "YouTube Premium を試す"}}]}
        self.assertIs(yt_core.parse_account_info(data2)["premium"], False)
        self.assertIsNone(yt_core.parse_account_info({"contents": []}))

    def _accounts_list_data(self):
        def item(name, handle, page_id=None, selected=False,
                 datasync=None):
            endpoint = {"selectActiveIdentityEndpoint": {
                "supportedTokens": []}}
            tokens = endpoint["selectActiveIdentityEndpoint"][
                "supportedTokens"]
            if page_id is not None:
                tokens.append({"pageIdToken": {"pageId": page_id}})
            if datasync is not None:
                tokens.append({"datasyncIdToken": {
                    "datasyncIdToken": datasync}})
            return {"accountItemRenderer": {
                "accountName": {"simpleText": name},
                "channelHandle": {"simpleText": handle},
                "accountByline": {"simpleText": "チャンネル"},
                "isSelected": selected,
                "hasChannel": True,
                "serviceEndpoint": endpoint,
            }}
        return {"actions": [{"getMultiPageMenuAction": {"menu": {
            "multiPageMenuRenderer": {"sections": [
                {"multiPageMenuSectionRenderer": {"items": [
                    item("メイン", "@main", selected=True,
                         datasync="111111111111111111111||"),
                    item("サブ", "@sub",
                         page_id="222222222222222222222",
                         datasync="111111111111111111111||"
                                  "222222222222222222222"),
                    item("サブ2", "@sub2",
                         datasync="111111111111111111111||"
                                  "333333333333333333333"),
                ]}},
            ]}}}}]}

    def test_brand_account_list_parse(self):
        accounts = yt_core.parse_account_list(
            self._accounts_list_data())
        self.assertEqual([a["name"] for a in accounts],
                         ["メイン", "サブ", "サブ2"])
        # 主アカウントは既定（空ID）、ブランドはpageId、
        # pageIdが無ければdatasyncの委任側を使う
        self.assertEqual(
            [a["brand_account_id"] for a in accounts],
            ["", "222222222222222222222", "333333333333333333333"])
        self.assertTrue(accounts[0]["is_selected"])
        self.assertEqual(accounts[1]["handle"], "@sub")
        # 重複項目は畳む
        data = self._accounts_list_data()
        items = data["actions"][0]["getMultiPageMenuAction"]["menu"][
            "multiPageMenuRenderer"]["sections"][0][
            "multiPageMenuSectionRenderer"]["items"]
        items.append(items[1])
        self.assertEqual(
            len(yt_core.parse_account_list(data)), 3)
        self.assertEqual(yt_core.parse_account_list({}), [])
        self.assertEqual(yt_core.parse_account_list(None), [])

    def test_brand_account_choices_single_hidden(self):
        accounts = yt_core.parse_account_list(
            self._accounts_list_data())
        self.assertEqual(
            len(yt_core.brand_account_choices(accounts)), 3)
        # 単一チャンネルでは選択UIを出さない
        self.assertEqual(
            yt_core.brand_account_choices(accounts[:1]), [])
        self.assertEqual(yt_core.brand_account_choices([]), [])
        self.assertEqual(yt_core.brand_account_choices(None), [])
        # IDが読めず区別できない複数項目でも出さない
        unreadable = [
            {"name": "A", "brand_account_id": ""},
            {"name": "B", "brand_account_id": ""},
        ]
        self.assertEqual(
            yt_core.brand_account_choices(unreadable), [])
        # 同じIDの重複は畳んでから判定する
        dup = [
            {"name": "A", "brand_account_id": "123"},
            {"name": "A2", "brand_account_id": "123"},
            {"name": "B", "brand_account_id": ""},
        ]
        choices = yt_core.brand_account_choices(dup)
        self.assertEqual([c["name"] for c in choices], ["A", "B"])

    def test_brand_account_effective_and_info(self):
        accounts = yt_core.parse_account_list(
            self._accounts_list_data())
        brand = "222222222222222222222"
        self.assertEqual(
            yt_core.effective_brand_account_id(accounts, brand),
            brand)
        self.assertEqual(
            yt_core.effective_brand_account_id(accounts, ""), "")
        # 一覧に無い保存ID（別アカウントへ切り替え等）は既定へ
        self.assertEqual(
            yt_core.effective_brand_account_id(
                accounts, "999999999999999999999"), "")
        # 一覧不明のときは保存選択を消さない
        self.assertEqual(
            yt_core.effective_brand_account_id(
                [], brand, accounts_known=False), brand)
        info = yt_core.account_info_from_list(
            accounts, brand, premium=False)
        self.assertEqual(info["name"], "サブ")
        self.assertEqual(info["handle"], "@sub")
        self.assertIs(info["premium"], False)
        self.assertEqual(info["brand_account_id"], brand)
        self.assertEqual(len(info["accounts"]), 3)
        # 無効な保存IDでは既定チャンネルの名前になる
        info = yt_core.account_info_from_list(
            accounts, "999999999999999999999", premium=True)
        self.assertEqual(info["name"], "メイン")
        self.assertEqual(info["brand_account_id"], "")
        self.assertIsNone(
            yt_core.account_info_from_list([], brand))

    def test_brand_account_context_and_bodies(self):
        brand = "222222222222222222222"
        self.assertNotIn("user", yt_core.innertube_context())
        self.assertEqual(
            yt_core.innertube_context(brand)["user"],
            {"onBehalfOfUser": brand})
        # 不正なIDは付けない
        self.assertNotIn(
            "user", yt_core.innertube_context("bad id!"))
        self.assertEqual(yt_core.normalize_brand_account_id(123), "123")
        self.assertEqual(yt_core.normalize_brand_account_id(None), "")
        self.assertEqual(
            yt_core.normalize_brand_account_id("x" * 65), "")
        # 書き込み系・ライブチャット送信のボディにも入る
        for body in (
                yt_core.like_body("abcdefghijk",
                                  on_behalf_of_user=brand),
                yt_core.subscribe_body("UCx",
                                       on_behalf_of_user=brand),
                yt_core.playlist_edit_body(
                    "WL", video_id="abcdefghijk",
                    on_behalf_of_user=brand),
                yt_core.playlist_create_body(
                    "リスト", on_behalf_of_user=brand),
                yt_core.playlist_delete_body(
                    "PLx", on_behalf_of_user=brand),
                yt_core.live_chat_poll_body(
                    "TOK", on_behalf_of_user=brand),
                yt_core.live_chat_send_body(
                    "P", "やあ", "1", on_behalf_of_user=brand),
        ):
            self.assertEqual(body["context"]["user"],
                             {"onBehalfOfUser": brand})
        # Music context（通常・同期歌詞用Android名義の両方）
        self.assertEqual(
            yt_core.music_context(on_behalf_of_user=brand)["user"],
            {"onBehalfOfUser": brand})
        self.assertEqual(
            yt_core.music_context(
                mobile=True, on_behalf_of_user=brand)["user"],
            {"onBehalfOfUser": brand})
        self.assertNotIn("user", yt_core.music_context())

    def test_apply_on_behalf_of_user(self):
        brand = "222222222222222222222"
        body = {"context": yt_core.innertube_context(),
                "browseId": "FEwhat_to_watch"}
        applied = yt_core.apply_on_behalf_of_user(body, brand)
        self.assertEqual(applied["context"]["user"],
                         {"onBehalfOfUser": brand})
        # 元のボディは変更しない
        self.assertNotIn("user", body["context"])
        # 空IDでは取り除く（既定チャンネルへ戻す）
        removed = yt_core.apply_on_behalf_of_user(applied, "")
        self.assertNotIn("user", removed["context"])
        # contextが無いボディには作らない
        self.assertEqual(
            yt_core.apply_on_behalf_of_user({"query": "x"}, brand),
            {"query": "x"})
        self.assertIsNone(
            yt_core.apply_on_behalf_of_user(None, brand))

    def test_brand_account_default_setting(self):
        self.assertEqual(
            yt_core.DEFAULT_SETTINGS["brand_account_id"], "")

    def test_video_state(self):
        data = {"contents": [
            {"toggleButtonRenderer": {"targetId": "watch-like",
                                      "isToggled": True}},
            {"subscribeButtonRenderer": {"subscribed": True,
                                         "channelId": "UC" + "b" * 22}},
        ]}
        state = yt_core.parse_video_state(data)
        self.assertTrue(state["liked"])
        self.assertTrue(state["subscribed"])
        self.assertEqual(state["channel_id"], "UC" + "b" * 22)

    def test_payloads(self):
        self.assertEqual(
            yt_core.like_body("abcdefghijk")["target"],
            {"videoId": "abcdefghijk"})
        self.assertEqual(
            yt_core.subscribe_body("UCx")["channelIds"], ["UCx"])
        add = yt_core.playlist_edit_body("WL", video_id="abcdefghijk")
        self.assertEqual(add["actions"][0]["action"], "ACTION_ADD_VIDEO")
        remove = yt_core.playlist_edit_body(
            "WL", video_id="abcdefghijk", add=False,
            set_video_id="set123")
        self.assertEqual(remove["actions"][0]["action"],
                         "ACTION_REMOVE_VIDEO")
        self.assertEqual(remove["actions"][0]["setVideoId"], "set123")
        # 公式形は removedVideoId も併記する
        self.assertEqual(remove["actions"][0]["removedVideoId"],
                         "abcdefghijk")
        # setVideoIdが無い場合は動画ID指定の専用アクション
        by_id = yt_core.playlist_edit_body(
            "WL", video_id="abcdefghijk", add=False)
        self.assertEqual(by_id["actions"][0], {
            "action": "ACTION_REMOVE_VIDEO_BY_VIDEO_ID",
            "removedVideoId": "abcdefghijk"})
        self.assertEqual(
            yt_core.playlist_edit_status(
                {"status": "STATUS_SUCCEEDED"}), (True, ""))
        self.assertEqual(yt_core.playlist_edit_status({}), (True, ""))
        ok, _reason = yt_core.playlist_edit_status(
            {"status": "STATUS_FAILED"})
        self.assertFalse(ok)

    def test_find_set_video_id(self):
        # メニューの削除アクションを優先する
        node = {"menu": {"items": [{"menuServiceItemRenderer": {
            "serviceEndpoint": {"playlistEditEndpoint": {
                "playlistId": "WL", "actions": [{
                    "action": "ACTION_REMOVE_VIDEO",
                    "setVideoId": "menuSet"}]}}}}]},
            "watchEndpoint": {"playlistSetVideoId": "watchSet"}}
        self.assertEqual(yt_core.find_set_video_id(node), "menuSet")
        self.assertEqual(yt_core.find_set_video_id(
            {"watchEndpoint": {"playlistSetVideoId": "watchSet"}}),
            "watchSet")
        self.assertIsNone(yt_core.find_set_video_id({"x": 1}))
        self.assertIsNone(yt_core.find_set_video_id(None))
        # lockupViewModel形式でもsetVideoIdを保持する
        data = {"contents": [{"lockupViewModel": {
            "contentId": "lockup12345",
            "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "metadata": {"lockupMetadataViewModel": {
                "title": {"content": "動画"}}},
            "menu": {"items": [{"serviceEndpoint": {
                "playlistEditEndpoint": {"actions": [{
                    "action": "ACTION_REMOVE_VIDEO",
                    "setVideoId": "lockupSet"}]}}}]}}}]}
        entries = yt_core.parse_innertube_videos(data)
        self.assertEqual(entries[0]["set_video_id"], "lockupSet")

    def test_playlist_create_body(self):
        body = yt_core.playlist_create_body("マイリスト")
        self.assertEqual(body["title"], "マイリスト")
        self.assertEqual(body["privacyStatus"], "PRIVATE")  # 既定は非公開
        self.assertNotIn("videoIds", body)
        body = yt_core.playlist_create_body(
            "公開リスト", "PUBLIC", video_id="abcdefghijk")
        self.assertEqual(body["privacyStatus"], "PUBLIC")
        self.assertEqual(body["videoIds"], ["abcdefghijk"])
        body = yt_core.playlist_create_body("限定", "UNLISTED")
        self.assertEqual(body["privacyStatus"], "UNLISTED")
        # 不正な公開範囲は意図せず公開しないよう非公開へ落とす
        body = yt_core.playlist_create_body("x", "EVERYONE")
        self.assertEqual(body["privacyStatus"], "PRIVATE")
        self.assertEqual(
            [v for v, _ in yt_core.PLAYLIST_PRIVACY_OPTIONS],
            ["PRIVATE", "UNLISTED", "PUBLIC"])
        self.assertEqual(yt_core.playlist_privacy_label("UNLISTED"),
                         "限定公開")
        self.assertEqual(yt_core.playlist_privacy_label("?"), "非公開")

    def test_playlist_delete_body_and_created_id(self):
        body = yt_core.playlist_delete_body("PLabc123")
        self.assertEqual(body["playlistId"], "PLabc123")
        self.assertEqual(
            yt_core.parse_created_playlist_id({"playlistId": "PLnew"}),
            "PLnew")
        self.assertIsNone(yt_core.parse_created_playlist_id({}))
        self.assertIsNone(
            yt_core.parse_created_playlist_id({"playlistId": ""}))
        self.assertIsNone(yt_core.parse_created_playlist_id(None))

    def test_playlist_title_validation(self):
        self.assertEqual(yt_core.validate_playlist_title("  猫  動画 "),
                         ("猫 動画", ""))
        title, error = yt_core.validate_playlist_title("   ")
        self.assertEqual(title, "")
        self.assertIn("入力", error)
        title, error = yt_core.validate_playlist_title(
            "あ" * (yt_core.PLAYLIST_TITLE_MAX + 1))
        self.assertEqual(title, "")
        self.assertIn("文字以内", error)
        title, error = yt_core.validate_playlist_title(
            "あ" * yt_core.PLAYLIST_TITLE_MAX)
        self.assertEqual(error, "")
        self.assertEqual(len(title), yt_core.PLAYLIST_TITLE_MAX)

    def test_is_deletable_playlist(self):
        self.assertTrue(yt_core.is_deletable_playlist("PLabc123"))
        # あとで見る／高評価などのシステム系は対象外
        for pid in ("WL", "LL", "LM", "RDabc", "OLAK5uy_abc",
                    "", None, 123):
            self.assertFalse(yt_core.is_deletable_playlist(pid), pid)
            self.assertFalse(yt_core.is_editable_playlist(pid), pid)
        self.assertTrue(yt_core.is_editable_playlist("PLabc123"))

    def test_playlist_metadata_edit_body(self):
        body = yt_core.playlist_metadata_edit_body(
            "PLabc123", title="新しい名前", description="説明",
            privacy="UNLISTED")
        self.assertEqual(body["playlistId"], "PLabc123")
        self.assertEqual(body["actions"], [
            {"action": "ACTION_SET_PLAYLIST_NAME",
             "playlistName": "新しい名前"},
            {"action": "ACTION_SET_PLAYLIST_DESCRIPTION",
             "playlistDescription": "説明"},
            {"action": "ACTION_SET_PLAYLIST_PRIVACY",
             "playlistPrivacy": "UNLISTED"}])
        # 変更項目だけ送る（説明の空文字は消去として送る）
        body = yt_core.playlist_metadata_edit_body(
            "PLabc123", description="")
        self.assertEqual(body["actions"], [
            {"action": "ACTION_SET_PLAYLIST_DESCRIPTION",
             "playlistDescription": ""}])
        # 変更なし・不正な公開範囲はアクション無し
        self.assertEqual(
            yt_core.playlist_metadata_edit_body("PLabc123")["actions"],
            [])
        self.assertEqual(yt_core.playlist_metadata_edit_body(
            "PLabc123", privacy="EVERYONE")["actions"], [])
        # 公開範囲の表記ゆれ
        self.assertEqual(yt_core.normalize_playlist_privacy("限定公開"),
                         "UNLISTED")
        self.assertIsNone(yt_core.normalize_playlist_privacy("?"))
        self.assertIsNone(yt_core.normalize_playlist_privacy(None))
        desc, error = yt_core.validate_playlist_description(
            "あ" * (yt_core.PLAYLIST_DESCRIPTION_MAX + 1))
        self.assertEqual(desc, "")
        self.assertIn("文字以内", error)

    def test_parse_playlist_metadata(self):
        data = {"header": {"playlistHeaderRenderer": {
            "title": {"simpleText": "マイリスト"},
            "descriptionText": {"runs": [{"text": "猫の"}]},
            "privacy": "UNLISTED"}}}
        self.assertEqual(yt_core.parse_playlist_metadata(data), {
            "title": "マイリスト", "description": "猫の",
            "privacy": "UNLISTED"})
        # 取れない項目はキー無し（不明＝現在のまま）
        self.assertEqual(yt_core.parse_playlist_metadata({}), {})
        self.assertEqual(yt_core.parse_playlist_metadata(None), {})
        data = {"x": {"privacyStatus": "公開"}}
        self.assertEqual(yt_core.parse_playlist_metadata(data),
                         {"privacy": "PUBLIC"})

    def test_playback_tracking(self):
        data = {"playbackTracking": {"videostatsPlaybackUrl": {
            "baseUrl": "https://www.youtube.com/api/stats/playback?x=1"}}}
        self.assertIn("stats/playback",
                      yt_core.parse_playback_tracking_url(data))
        self.assertIsNone(yt_core.parse_playback_tracking_url({}))
        self.assertEqual(len(yt_core.make_cpn()), 16)


class TestPlaybackWait(unittest.TestCase):
    def test_none_and_empty(self):
        self.assertEqual(yt_core.playback_wait_seconds(None, None), 0.0)
        self.assertEqual(yt_core.playback_wait_seconds({}, {}, {}), 0.0)

    def test_past_is_zero(self):
        now = 1000.0
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": 999}, None, now=now), 0.0)
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": 1000}, None, now=now), 0.0)

    def test_future_adds_margin(self):
        now = 1000.0
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            {"available_at": 1005}, None, now=now, margin=0.25), 5.25)
        # info の available_at も見る
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            None, None, {"available_at": 1003}, now=now, margin=0.25),
            3.25)

    def test_uses_max_of_video_audio_info(self):
        now = 1000.0
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            {"available_at": 1002}, {"available_at": 1007},
            {"available_at": 1004}, now=now, margin=0), 7.0)
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            {"available_at": 1009}, {"available_at": 1003}, None,
            now=now, margin=0), 9.0)

    def test_max_wait_cap(self):
        now = 1000.0
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": 9999}, None, now=now, max_wait=30.0), 30.0)

    def test_invalid_values_ignored(self):
        now = 1000.0
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": "abc"}, None, now=now), 0.0)
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": None}, None, now=now), 0.0)
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": float("nan")}, None, now=now), 0.0)
        self.assertEqual(yt_core.playback_wait_seconds(
            {"available_at": True}, None, now=now), 0.0)
        # 不正値と有効値が混ざったら有効値を使う
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            {"available_at": "x"}, {"available_at": 1004},
            now=now, margin=0), 4.0)
        # 数値文字列は数値として読む
        self.assertAlmostEqual(yt_core.playback_wait_seconds(
            {"available_at": "1006"}, None, now=now, margin=0), 6.0)

    def test_remaining_wait_after_sabr_attempt(self):
        # SABR起動に3秒かけて失敗したら、待ちは残りだけ
        self.assertAlmostEqual(
            yt_core.remaining_wait_seconds(1005.67, now=1003.0), 2.67)
        # 期限を過ぎていれば待たない
        self.assertEqual(
            yt_core.remaining_wait_seconds(1005.67, now=1010.0), 0.0)
        self.assertEqual(yt_core.remaining_wait_seconds(None), 0.0)
        self.assertEqual(
            yt_core.remaining_wait_seconds(float("nan")), 0.0)

    def test_effective_ad_wait_sabr_skips(self):
        self.assertEqual(yt_core.effective_ad_wait(5.67, True), 0.0)
        self.assertAlmostEqual(yt_core.effective_ad_wait(5.67, False), 5.67)
        self.assertEqual(yt_core.effective_ad_wait(-1, False), 0.0)
        self.assertEqual(yt_core.effective_ad_wait("x", False), 0.0)


class CookielessRetryTest(unittest.TestCase):
    def test_https_video_and_audio_no_retry(self):
        # m3u8映像が無くても、httpsの映像と音声があれば取り直さない
        info = {"formats": [
            {"url": "https://x/v", "vcodec": "avc1.6400",
             "acodec": "none", "protocol": "https"},
            {"url": "https://x/a", "vcodec": "none",
             "acodec": "mp4a.40.2", "protocol": "https"},
        ]}
        self.assertTrue(yt_core.has_playable_formats(info))
        self.assertFalse(yt_core.needs_cookieless_retry(info))

    def test_m3u8_video_no_retry(self):
        info = {"formats": [
            {"url": "https://x/v", "vcodec": "vp9",
             "acodec": "none", "protocol": "m3u8_native"},
        ]}
        self.assertFalse(yt_core.needs_cookieless_retry(info))

    def test_storyboard_only_needs_retry(self):
        info = {"formats": [
            {"url": "https://x/sb", "vcodec": "none",
             "acodec": "none", "protocol": "mhtml"},
        ]}
        self.assertFalse(yt_core.has_playable_formats(info))
        self.assertTrue(yt_core.needs_cookieless_retry(info))

    def test_empty_or_none_needs_retry(self):
        self.assertTrue(yt_core.needs_cookieless_retry(None))
        self.assertTrue(yt_core.needs_cookieless_retry({}))
        self.assertTrue(yt_core.needs_cookieless_retry({"formats": []}))

    def test_entries_checked(self):
        ok = {"entries": [None, {"formats": [
            {"url": "u", "vcodec": "vp9"}]}]}
        self.assertFalse(yt_core.needs_cookieless_retry(ok))
        bad = {"entries": [{"formats": [
            {"url": "u", "vcodec": "none"}]}]}
        self.assertTrue(yt_core.needs_cookieless_retry(bad))


class MinAvailableAtTest(unittest.TestCase):
    def test_earliest_among_playable(self):
        info = {"formats": [
            {"url": "u1", "vcodec": "avc1", "acodec": "none",
             "available_at": 1010},
            {"url": "u2", "vcodec": "none", "acodec": "mp4a",
             "available_at": 1004},
            # ストーリーボード（vcodec/acodecともnone）は対象外
            {"url": "u3", "vcodec": "none", "acodec": "none",
             "available_at": 1001},
            # urlが無いものは対象外
            {"url": "", "vcodec": "avc1", "available_at": 1001},
            # 数値として読めないものは対象外
            {"url": "u4", "vcodec": "vp9", "available_at": "bad"},
        ]}
        secs, n = yt_core.min_available_at_seconds(info, now=1000.0)
        self.assertAlmostEqual(secs, 4.0)
        self.assertEqual(n, 2)

    def test_none_when_no_available_at(self):
        info = {"formats": [{"url": "u", "vcodec": "avc1"}]}
        self.assertEqual(
            yt_core.min_available_at_seconds(info, now=1000.0), (None, 0))
        self.assertEqual(yt_core.min_available_at_seconds(None), (None, 0))

    def test_past_is_negative(self):
        info = {"formats": [
            {"url": "u", "vcodec": "avc1", "available_at": 998},
        ]}
        secs, n = yt_core.min_available_at_seconds(info, now=1000.0)
        self.assertAlmostEqual(secs, -2.0)
        self.assertEqual(n, 1)

    def test_invalid_values_ignored(self):
        info = {"formats": [
            {"url": "u1", "vcodec": "avc1", "available_at": True},
            {"url": "u2", "vcodec": "avc1", "available_at": float("nan")},
            {"url": "u3", "vcodec": "avc1", "available_at": "1006"},
        ]}
        secs, n = yt_core.min_available_at_seconds(info, now=1000.0)
        self.assertAlmostEqual(secs, 6.0)
        self.assertEqual(n, 1)


class PremiumGuideTest(unittest.TestCase):
    def test_guide_premium_link_means_non_premium(self):
        data = {"items": [{"guideEntryRenderer": {
            "formattedTitle": {"simpleText": "YouTube Premium"}}}]}
        self.assertIs(yt_core.detect_premium_guide(data), False)

    def test_guide_without_marker_is_unknown(self):
        data = {"items": [{"guideEntryRenderer": {
            "formattedTitle": {"simpleText": "ホーム"}}}]}
        self.assertIsNone(yt_core.detect_premium_guide(data))


class CueIndexTest(unittest.TestCase):
    def test_index(self):
        cues = [yt_core.Cue(0, 2, "a"), yt_core.Cue(2, 4, "b"),
                yt_core.Cue(10, 12, "c")]
        self.assertEqual(yt_core.cue_index_at(cues, 0.5), 0)
        self.assertEqual(yt_core.cue_index_at(cues, 3.0), 1)
        self.assertIsNone(yt_core.cue_index_at(cues, 6.0))
        self.assertIsNone(yt_core.cue_index_at([], 1.0))
        self.assertEqual(yt_core.cue_at(cues, 11.0), "c")
        # 間では字幕ラベルは空のまま
        self.assertEqual(yt_core.cue_at(cues, 6.0), "")

    def test_row_at_uses_last_started_cue(self):
        cues = [yt_core.Cue(0, 2, "a"), yt_core.Cue(2, 4, "b"),
                yt_core.Cue(10, 12, "c")]
        self.assertEqual(yt_core.cue_row_at(cues, 0.5), 0)
        self.assertEqual(yt_core.cue_row_at(cues, 4.0), 1)
        # 字幕と字幕の間は直前の字幕を指す
        self.assertEqual(yt_core.cue_row_at(cues, 6.0), 1)
        self.assertEqual(yt_core.cue_row_at(cues, 10.0), 2)
        # 最後の字幕が終わったあとも最後の字幕のまま
        self.assertEqual(yt_core.cue_row_at(cues, 30.0), 2)
        # 最初の字幕が始まる前と空リストはNone
        self.assertIsNone(yt_core.cue_row_at(cues, -1.0))
        self.assertIsNone(yt_core.cue_row_at([], 1.0))
        self.assertIsNone(yt_core.cue_row_at(cues, None))


class SubtitleScrollTest(unittest.TestCase):
    def test_already_near_target_returns_none(self):
        # viewport 400 -> desired 320。ずれ4px以内は動かさない
        self.assertIsNone(yt_core.subtitle_scroll_value(
            1000, 0, 5000, 320, 400))
        self.assertIsNone(yt_core.subtitle_scroll_value(
            1000, 0, 5000, 316, 400))
        self.assertIsNone(yt_core.subtitle_scroll_value(
            1000, 0, 5000, 324, 400))

    def test_moves_by_pixel_difference(self):
        # 現在行が上（120）にあるので、下に来るよう200px戻す
        self.assertEqual(yt_core.subtitle_scroll_value(
            1000, 0, 5000, 120, 400), 800)
        # 現在行が下（600）にあるので、上に来るよう280px進める
        self.assertEqual(yt_core.subtitle_scroll_value(
            1000, 0, 5000, 600, 400), 1280)
        # 何度呼んでも同じ着地になる（目標に着いたらNone）
        self.assertIsNone(yt_core.subtitle_scroll_value(
            800, 0, 5000, 320, 400))

    def test_clamped_to_scrollbar_range(self):
        # 先頭付近は最小値で止まる
        self.assertEqual(yt_core.subtitle_scroll_value(
            0, 0, 5000, 30, 400), 0)
        # 末尾付近は最大値で止まる
        self.assertEqual(yt_core.subtitle_scroll_value(
            4990, 0, 5000, 420, 400), 5000)


class SponsorBlockTest(unittest.TestCase):
    DATA = [
        {"segment": [30.0, 45.5], "category": "sponsor", "UUID": "u1"},
        {"segment": [5.0, 8.0], "category": "intro", "UUID": "u2"},
        {"segment": [50.0, 40.0], "category": "sponsor", "UUID": "bad"},
        {"segment": ["x", 9], "category": "sponsor", "UUID": "bad2"},
        {"segment": [60.0, 61.0], "category": "unknown_cat", "UUID": "u3"},
    ]

    def test_parse_filters_and_sorts(self):
        segs = yt_core.parse_sponsor_segments(
            self.DATA, ["sponsor", "intro"])
        self.assertEqual([s.uuid for s in segs], ["u2", "u1"])
        self.assertEqual(segs[1].category, "sponsor")

    def test_segment_at(self):
        segs = yt_core.parse_sponsor_segments(self.DATA, ["sponsor"])
        self.assertIsNotNone(yt_core.sponsor_segment_at(segs, 30.0))
        self.assertIsNotNone(yt_core.sponsor_segment_at(segs, 45.4))
        self.assertIsNone(yt_core.sponsor_segment_at(segs, 45.5))
        self.assertIsNone(yt_core.sponsor_segment_at(segs, 10.0))
        self.assertIsNone(yt_core.sponsor_segment_at([], 30.0))

    def test_url(self):
        url = yt_core.sponsorblock_url("abc123", ["sponsor", "bogus"])
        self.assertIn("videoID=abc123", url)
        self.assertIn("sponsor", url)
        self.assertNotIn("bogus", url)


class CommentParseTest(unittest.TestCase):
    def test_comment_renderer_and_token(self):
        data = {"contents": {"itemSectionRenderer": {
            "sectionIdentifier": "comment-item-section",
            "contents": [
                {"commentThreadRenderer": {"comment": {"commentRenderer": {
                    "authorText": {"simpleText": "@alice"},
                    "publishedTimeText": {"runs": [{"text": "2日前"}]},
                    "contentText": {"runs": [{"text": "いい動画"}]},
                    "voteCount": {"simpleText": "123"},
                    "authorIsChannelOwner": True,
                }}}},
                {"continuationItemRenderer": {"continuationEndpoint": {
                    "continuationCommand": {"token": "TOKEN1"}}}},
            ]}}}
        result = yt_core.parse_comments(data)
        self.assertEqual(result["continuation"], "TOKEN1")
        self.assertEqual(len(result["comments"]), 1)
        c = result["comments"][0]
        self.assertEqual(c["author"], "@alice")
        self.assertEqual(c["text"], "いい動画")
        self.assertEqual(c["likes"], "123")
        self.assertTrue(c["is_creator"])

    def test_comment_entity_payload(self):
        data = {"frameworkUpdates": {"entityBatchUpdate": {"mutations": [
            {"payload": {"commentEntityPayload": {
                "properties": {
                    "content": {"content": "新形式のコメント"},
                    "publishedTime": "1時間前",
                },
                "author": {"displayName": "@bob", "isCreator": False},
                "toolbar": {"likeCountNotliked": "4", "replyCount": "2"},
            }}},
        ]}}}
        result = yt_core.parse_comments(data)
        self.assertEqual(len(result["comments"]), 1)
        c = result["comments"][0]
        self.assertEqual(c["author"], "@bob")
        self.assertEqual(c["text"], "新形式のコメント")
        self.assertEqual(c["likes"], "4")
        self.assertEqual(c["replies"], "2")
        self.assertIsNone(result["continuation"])

    def test_sort_menu_token_not_picked(self):
        data = {"commentsHeaderRenderer": {"sortMenu": {
            "continuationItemRenderer": {"continuationEndpoint": {
                "continuationCommand": {"token": "SORT"}}}}}}
        self.assertIsNone(yt_core.parse_comments(data)["continuation"])


class AudioStalledTest(unittest.TestCase):
    def test_normal_stall_after_6s(self):
        self.assertFalse(yt_core.is_audio_stalled(5.9))
        self.assertFalse(yt_core.is_audio_stalled(6.0))
        self.assertTrue(yt_core.is_audio_stalled(6.1))
        self.assertTrue(yt_core.is_audio_stalled(100))

    def test_paused_never_stalled(self):
        self.assertFalse(yt_core.is_audio_stalled(5.0, paused=True))
        self.assertFalse(yt_core.is_audio_stalled(999, paused=True))
        self.assertFalse(yt_core.is_audio_stalled(
            999, paused=True, paused_for_cache=True))

    def test_paused_for_cache_waits_until_20s(self):
        # バッファリング待ちは6秒では切らず、20秒を超えたときだけ切る
        self.assertFalse(yt_core.is_audio_stalled(
            6.1, paused_for_cache=True))
        self.assertFalse(yt_core.is_audio_stalled(
            19.9, paused_for_cache=True))
        self.assertFalse(yt_core.is_audio_stalled(
            20.0, paused_for_cache=True))
        self.assertTrue(yt_core.is_audio_stalled(
            20.1, paused_for_cache=True))

    def test_custom_thresholds(self):
        self.assertFalse(yt_core.is_audio_stalled(
            3.9, paused_for_cache=True, cache_stall_secs=4.0))
        self.assertTrue(yt_core.is_audio_stalled(
            4.1, paused_for_cache=True, cache_stall_secs=4.0))
        self.assertTrue(yt_core.is_audio_stalled(3.1, stall_secs=3.0))

    def test_bad_elapsed_is_false(self):
        self.assertFalse(yt_core.is_audio_stalled(None))
        self.assertFalse(yt_core.is_audio_stalled("bad"))


class ThrottledTest(unittest.TestCase):
    def test_threshold_constant(self):
        self.assertEqual(yt_core.THROTTLE_SPEED_BPS, 50_000)

    def test_real_log_values_are_throttled(self):
        # 実機ログ: 14875 / 19831 B/s の極低速
        self.assertTrue(yt_core.is_throttled(14875, 14875))
        self.assertTrue(yt_core.is_throttled(19831, 19831))
        self.assertTrue(yt_core.is_throttled(14875, 19831))

    def test_both_none_is_false(self):
        self.assertFalse(yt_core.is_throttled())
        self.assertFalse(yt_core.is_throttled(None, None))

    def test_one_valid_low_is_true(self):
        self.assertTrue(yt_core.is_throttled(14875, None))
        self.assertTrue(yt_core.is_throttled(None, 14875))
        self.assertTrue(yt_core.is_throttled(0, None))
        self.assertTrue(yt_core.is_throttled(None, 0))

    def test_one_high_is_false(self):
        self.assertFalse(yt_core.is_throttled(14875, 60000))
        self.assertFalse(yt_core.is_throttled(60000, 14875))
        self.assertFalse(yt_core.is_throttled(60000, None))
        self.assertFalse(yt_core.is_throttled(None, 60000))

    def test_boundary_50000_is_false(self):
        self.assertFalse(yt_core.is_throttled(50000, 50000))
        self.assertFalse(yt_core.is_throttled(50000, None))
        self.assertTrue(yt_core.is_throttled(49999.9, 49999.9))

    def test_custom_threshold(self):
        self.assertTrue(yt_core.is_throttled(
            14875, None, threshold_bps=20000))
        self.assertFalse(yt_core.is_throttled(
            14875, None, threshold_bps=10000))

    def test_negative_nan_bool_and_non_numeric_ignored(self):
        # bool は数値扱いしない（True=1 で誤検知しない）
        self.assertFalse(yt_core.is_throttled(True, None))
        self.assertFalse(yt_core.is_throttled(False, None))
        self.assertFalse(yt_core.is_throttled(True, True))
        # 負値・NaN・inf は無視（片方が有効な低速なら True）
        self.assertFalse(yt_core.is_throttled(-1, None))
        self.assertFalse(yt_core.is_throttled(float("nan"), None))
        self.assertFalse(yt_core.is_throttled(float("inf"), None))
        self.assertTrue(yt_core.is_throttled(-1, 14875))
        self.assertTrue(yt_core.is_throttled(float("nan"), 14875))
        self.assertTrue(yt_core.is_throttled(True, 14875))
        # 文字列など非数値は無視
        self.assertFalse(yt_core.is_throttled("14875", None))
        self.assertTrue(yt_core.is_throttled("14875", 14875))


class YtdlTimingLogTest(unittest.TestCase):
    def test_enabled_default_and_env_off(self):
        # 既定は詳細ログに従い、詳細ログOFFでは工程ログも出ない
        self.assertFalse(yt_core.ytdl_timing_enabled(None))
        self.assertTrue(yt_core.ytdl_timing_enabled(None, verbose=True))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(yt_core.YTDL_TIMING_ENV, None)
            self.assertFalse(yt_core.ytdl_timing_enabled())
            self.assertTrue(yt_core.ytdl_timing_enabled(verbose=True))
        for v in ("0", "false", "OFF", " no "):
            self.assertFalse(yt_core.ytdl_timing_enabled(v, verbose=True))
        for v in ("1", "true", "on", "yes"):
            self.assertTrue(yt_core.ytdl_timing_enabled(v))
        # 空文字は未指定扱いで詳細ログに従う
        self.assertFalse(yt_core.ytdl_timing_enabled(""))
        self.assertTrue(yt_core.ytdl_timing_enabled("", verbose=True))

    def test_verbose_log_default_off_and_env_override(self):
        self.assertFalse(yt_core.DEFAULT_SETTINGS["verbose_log"])
        self.assertFalse(yt_core.verbose_log_enabled({}, env={}))
        self.assertFalse(yt_core.verbose_log_enabled(None, env={}))
        self.assertTrue(yt_core.verbose_log_enabled(
            {"verbose_log": True}, env={}))
        # 環境変数が設定より優先される
        self.assertTrue(yt_core.verbose_log_enabled(
            {"verbose_log": False},
            env={yt_core.VERBOSE_LOG_ENV: "1"}))
        self.assertFalse(yt_core.verbose_log_enabled(
            {"verbose_log": True},
            env={yt_core.VERBOSE_LOG_ENV: "0"}))
        # 読めない環境変数は設定に従う
        self.assertTrue(yt_core.verbose_log_enabled(
            {"verbose_log": True},
            env={yt_core.VERBOSE_LOG_ENV: "maybe"}))

    def test_mask_url_and_secrets(self):
        line = ("[youtube] Extracting URL: "
                "https://www.youtube.com/watch?v=abc123&sig=SECRETSIG")
        masked = yt_core.mask_ytdl_log_text(line)
        self.assertIn("<url>", masked)
        self.assertNotIn("SECRETSIG", masked)
        self.assertNotIn("https://", masked)

        for secret in ("sig=AAAA", "signature=BBBB", "lsig=CCCC",
                       "n=DDDD", "token=EEEE", "pot=FFFF"):
            out = yt_core.mask_ytdl_log_text(f"some message {secret}&x=1")
            self.assertNotIn(secret.split("=")[1], out)
            self.assertIn("<redacted>", out)

    def test_mask_proxy_credentials_and_long_token(self):
        out = yt_core.mask_ytdl_log_text(
            "Proxy map: //user:pass@127.0.0.1:8080")
        self.assertNotIn("pass", out)
        long_tok = "A" * 80
        out = yt_core.mask_ytdl_log_text(f"challenge {long_tok} done")
        self.assertNotIn(long_tok, out)
        self.assertIn("<redacted>", out)

    def test_mask_cookie_header_whole(self):
        out = yt_core.mask_ytdl_log_text(
            "Cookie: SID=abc123; HSID=def456; SSID=ghi789")
        self.assertNotIn("abc123", out)
        self.assertNotIn("def456", out)
        self.assertNotIn("ghi789", out)
        self.assertIn("<redacted>", out)

    def test_mask_cookie_names_and_visitor_data(self):
        out = yt_core.mask_ytdl_log_text(
            "SAPISID=aaa111 __Secure-3PSID=bbb222 "
            "visitor_data=ccc333 Authorization: Bearer ddd444")
        for secret in ("aaa111", "bbb222", "ccc333", "ddd444"):
            self.assertNotIn(secret, out)
        self.assertIn("<redacted>", out)

    def test_mask_truncates_and_never_raises(self):
        out = yt_core.mask_ytdl_log_text("ab cd " * 100, max_len=50)
        self.assertLessEqual(len(out), 50)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(yt_core.mask_ytdl_log_text(None), "None")

    def test_should_log_filters_noise(self):
        self.assertFalse(yt_core.should_log_ytdl_line(
            "debug", "[debug] params: {'quiet': True}"))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "debug", "[debug] Proxy map: {'pickle_forward': '...'}"))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "debug", "[debug] Encodings: locale UTF-8"))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "debug", "[debug] Loaded 1744 extractors"))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "error", '  File "/x/common.py", line 764, in extract'))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "error", "    ie_result = self._real_extract(url)"))
        self.assertFalse(yt_core.should_log_ytdl_line(
            "debug", "    ^^^^^^"))

    def test_should_log_keeps_stages_and_warnings(self):
        self.assertTrue(yt_core.should_log_ytdl_line(
            "debug", "[youtube] aqz-KE-bpKQ: Downloading webpage"))
        self.assertTrue(yt_core.should_log_ytdl_line(
            "debug", "[debug] [youtube] Downloading player e03ac44d"))
        self.assertTrue(yt_core.should_log_ytdl_line(
            "debug", "[debug] [youtube] [jsc] JS Challenge Providers: deno"))
        self.assertTrue(yt_core.should_log_ytdl_line(
            "warning", "[youtube] No supported JavaScript runtime"))
        self.assertTrue(yt_core.should_log_ytdl_line(
            "error", "ERROR: [youtube] aqz-KE-bpKQ: Sign in to confirm"))

    def test_format_line(self):
        line = yt_core.format_ytdl_log_line(
            0.42, 0.41, "debug", "[youtube] Downloading webpage")
        self.assertEqual(
            line, "[yt-player] ydl 0.42s (+0.41s): [youtube] Downloading webpage")
        warn = yt_core.format_ytdl_log_line(
            1.85, 1.43, "warning", "WARN https://example.com/x?sig=abc")
        self.assertIn("1.85s (+1.43s) WARNING:", warn)
        self.assertNotIn("example.com", warn)
        self.assertNotIn("abc", warn)
        self.assertEqual(
            yt_core.format_ytdl_log_line(0.1, 0.1, "debug", ""), "")
        err = yt_core.format_ytdl_log_line(
            0.96, 0.02, "error", "ERROR: [youtube] abc: Sign in")
        self.assertEqual(
            err, "[yt-player] ydl 0.96s (+0.02s) ERROR: [youtube] abc: Sign in")
        self.assertNotIn("ERROR: ERROR", err)


class MpvDiagTest(unittest.TestCase):
    def test_extract_cache_diag_keeps_numbers_and_bools(self):
        state = {
            "raw-input-rate": 12345,
            "fw-bytes": 4096,
            "underrun": True,
            "eof": False,
            "cache-end": 12.5,
            "reader-pts": 3.25,
            # 以下は出してはいけない（文字列・未知キー）
            "cache-start": 1.0,
            "url": "https://example.com/video?sig=secret",
            "filename": "C:\\Users\\user\\secret.txt",
        }
        got = yt_core.extract_mpv_cache_diag(state)
        self.assertEqual(got, {
            "raw_input_rate": 12345,
            "fw_bytes": 4096,
            "underrun": True,
            "eof": False,
            "cache_end": 12.5,
            "reader_pts": 3.25,
        })
        self.assertNotIn("example.com", repr(got))
        self.assertNotIn("secret", repr(got))

    def test_extract_cache_diag_drops_string_values(self):
        state = {
            "raw-input-rate": "12345",
            "fw-bytes": "https://example.com/?token=abc",
            "underrun": "yes",
            "eof": None,
            "cache-end": float("nan"),
            "reader-pts": float("inf"),
        }
        got = yt_core.extract_mpv_cache_diag(state)
        self.assertEqual(got, {
            "raw_input_rate": None,
            "fw_bytes": None,
            "underrun": None,
            "eof": None,
            "cache_end": None,
            "reader_pts": None,
        })

    def test_extract_cache_diag_handles_non_dict(self):
        for bad in (None, "text", [], 5):
            got = yt_core.extract_mpv_cache_diag(bad)
            self.assertEqual(set(got.keys()), {
                "raw_input_rate", "fw_bytes", "underrun", "eof",
                "cache_end", "reader_pts",
            })
            self.assertTrue(all(v is None for v in got.values()))

    def test_mpv_loglevel_defaults_to_warn(self):
        # 既定は警告以上のみ、詳細ログ有効時だけ info
        self.assertEqual(yt_core.mpv_loglevel({}), "warn")
        self.assertEqual(yt_core.mpv_loglevel({}, verbose=True), "info")
        self.assertEqual(yt_core.mpv_loglevel({"YT_PLAYER_MPV_LOGLEVEL": ""}), "warn")
        self.assertEqual(yt_core.mpv_loglevel({"YT_PLAYER_MPV_LOGLEVEL": "  "}), "warn")
        self.assertEqual(yt_core.mpv_loglevel({"YT_PLAYER_MPV_LOGLEVEL": "v"}), "v")
        self.assertEqual(yt_core.mpv_loglevel({"YT_PLAYER_MPV_LOGLEVEL": " debug "}), "debug")
        with mock.patch.dict(os.environ, {"YT_PLAYER_MPV_LOGLEVEL": "v"}):
            self.assertEqual(yt_core.mpv_loglevel(), "v")


class TestThumbnails(unittest.TestCase):
    def test_url_from_video_id(self):
        self.assertEqual(
            yt_core.thumbnail_url({"id": "HVScH48KGGA"}),
            "https://i.ytimg.com/vi/HVScH48KGGA/mqdefault.jpg")

    def test_url_shorts_is_portrait(self):
        self.assertEqual(
            yt_core.thumbnail_url({"id": "HVScH48KGGA", "is_shorts": True}),
            "https://i.ytimg.com/vi/HVScH48KGGA/oardefault.jpg")
        self.assertEqual(
            yt_core.thumbnail_url(
                {"url": "https://www.youtube.com/shorts/HVScH48KGGA"}),
            "https://i.ytimg.com/vi/HVScH48KGGA/oardefault.jpg")

    def test_url_prefers_entry_thumbnail(self):
        entry = {"id": "HVScH48KGGA",
                 "thumbnail": "https://example.test/t.jpg"}
        self.assertEqual(yt_core.thumbnail_url(entry),
                         "https://example.test/t.jpg")

    def test_url_invalid(self):
        self.assertIsNone(yt_core.thumbnail_url(None))
        self.assertIsNone(yt_core.thumbnail_url({}))
        self.assertIsNone(yt_core.thumbnail_url({"id": "short"}))
        self.assertIsNone(yt_core.thumbnail_url({"id": "../etc/passwd"}))

    def test_fallback_url(self):
        self.assertEqual(
            yt_core.thumbnail_fallback_url({"id": "HVScH48KGGA"}),
            "https://i.ytimg.com/vi/HVScH48KGGA/hqdefault.jpg")
        self.assertIsNone(yt_core.thumbnail_fallback_url({}))

    def test_cache_filename(self):
        self.assertEqual(
            yt_core.thumbnail_cache_filename(
                "https://i.ytimg.com/vi/HVScH48KGGA/mqdefault.jpg"),
            "HVScH48KGGA_mqdefault.jpg")
        name = yt_core.thumbnail_cache_filename("https://example.test/a.jpg")
        self.assertTrue(name.startswith("ext_"))
        self.assertEqual(
            name,
            yt_core.thumbnail_cache_filename("https://example.test/a.jpg"))
        self.assertIsNone(yt_core.thumbnail_cache_filename(""))

    def test_prune_cache_by_count_and_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(5):
                path = os.path.join(d, f"{i}.jpg")
                with open(path, "wb") as f:
                    f.write(b"x" * 100)
                os.utime(path, (1000 + i, 1000 + i))
            removed = yt_core.prune_thumbnail_cache(
                d, max_files=3, max_bytes=10 ** 9)
            self.assertEqual(removed, 2)
            self.assertEqual(sorted(os.listdir(d)),
                             ["2.jpg", "3.jpg", "4.jpg"])
            removed = yt_core.prune_thumbnail_cache(
                d, max_files=100, max_bytes=150)
            self.assertEqual(removed, 2)
            self.assertEqual(os.listdir(d), ["4.jpg"])

    def test_prune_missing_dir(self):
        self.assertEqual(
            yt_core.prune_thumbnail_cache("/nonexistent-dir-xyz"), 0)


class TestPublishedLabel(unittest.TestCase):
    def test_format_published_relative_text_passthrough(self):
        self.assertEqual(yt_core.format_published("3日前"), "3日前")
        self.assertEqual(yt_core.format_published(""), "")
        self.assertEqual(yt_core.format_published(None), "")

    def test_format_published_iso_to_relative(self):
        from datetime import datetime, timezone
        now = datetime(2027, 1, 4, tzinfo=timezone.utc)
        self.assertEqual(
            yt_core.format_published("2027-01-01T00:00:00+00:00", now),
            "3日前")
        self.assertEqual(
            yt_core.format_published("2027-01-03T23:00:00+00:00", now),
            "1時間前")
        self.assertEqual(yt_core.format_published("20261205", now),
                         "1か月前")
        old = yt_core.format_published("2020-05-06T00:00:00+00:00", now)
        self.assertRegex(old, r"^2020/05/0[56]$")

    def test_entry_label_includes_duration_and_published(self):
        label = yt_core.entry_label(
            {"title": "動画", "channel": "ch", "duration": 754,
             "published": "3日前"})
        self.assertEqual(label, "動画 — ch / 12:34 / 3日前")
        # 投稿日だけ・再生時間だけでも崩れない
        self.assertIn("3日前", yt_core.entry_label(
            {"title": "動画", "published": "3日前"}))
        self.assertNotIn("/", yt_core.entry_label({"title": "動画"}))

    def test_published_from_info(self):
        self.assertEqual(
            yt_core.published_from_info({"upload_date": "20261226"}),
            "2026-12-26")
        self.assertTrue(yt_core.published_from_info(
            {"timestamp": 1798810763}).startswith("202"))
        # 相対表記は履歴保存用には使わない
        self.assertEqual(yt_core.published_from_info(
            {}, {"published": "3日前"}), "")
        self.assertEqual(yt_core.published_from_info(
            {}, {"published": "2026-12-26T00:00:00+00:00"}),
            "2026-12-26T00:00:00+00:00")

    def test_history_keeps_published_and_old_format(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "history.json")
            # 既存形式（published無し）が読める
            with open(path, "w", encoding="utf-8") as f:
                json.dump([{"id": "abcdefghijk", "title": "旧",
                            "position": 10, "duration": 600}], f)
            store = yt_core.HistoryStore(path)
            self.assertEqual(store.items[0]["title"], "旧")
            store.record("abcdefghijk", "新", "ch", "",
                         duration=600, published="2026-12-26")
            # 再記録で投稿日が取れなくても消えない
            store.record("abcdefghijk", "新", "ch", "", duration=600)
            again = yt_core.HistoryStore(path)
            self.assertEqual(again.get("abcdefghijk")["published"],
                             "2026-12-26")

    def test_browse_and_search_published_and_duration(self):
        data = {"contents": [
            {"videoRenderer": {
                "videoId": "abcdefghijk",
                "title": {"runs": [{"text": "通常"}]},
                "ownerText": {"runs": [{"text": "ch"}]},
                "publishedTimeText": {"simpleText": "3日前"},
                # lengthText無し→サムネイル時間バッジから拾う
                "thumbnailOverlays": [
                    {"thumbnailOverlayTimeStatusRenderer": {
                        "text": {"simpleText": "12:34"}}}]}},
            {"lockupViewModel": {
                "contentId": "lockup12345",
                "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                "metadata": {"lockupMetadataViewModel": {
                    "title": {"content": "新しい形式"},
                    "metadata": {"contentMetadataViewModel": {
                        "metadataRows": [{"metadataParts": [
                            {"text": {"content": "チャンネルC"}},
                            {"text": {"content": "1.2万 回視聴"}},
                            {"text": {"content": "2週間前"}},
                        ]}]}}}},
                "contentImage": {"thumbnailViewModel": {"overlays": [
                    {"thumbnailBottomOverlayViewModel": {"badges": [
                        {"thumbnailBadgeViewModel": {"text": "5:30"}}]}}]}}}},
        ]}
        entries = yt_core.parse_innertube_videos(data)
        self.assertEqual(entries[0]["published"], "3日前")
        self.assertEqual(entries[0]["duration"], 754)
        self.assertEqual(entries[1]["channel"], "チャンネルC")
        self.assertEqual(entries[1]["published"], "2週間前")
        self.assertEqual(entries[1]["duration"], 330)
        search = yt_core.parse_innertube_search(data)
        self.assertEqual(search[0]["published"], "3日前")
        self.assertEqual(search[0]["duration"], 754)


class LiveChatTest(unittest.TestCase):
    def _next_data(self, is_replay=False):
        return {"contents": {"twoColumnWatchNextResults": {
            "conversationBar": {"liveChatRenderer": {
                "isReplay": is_replay,
                "continuations": [
                    {"reloadContinuationData": {"continuation": "FIRST"}}],
                "actionPanel": {"liveChatMessageInputRenderer": {
                    "sendButton": {"buttonRenderer": {
                        "serviceEndpoint": {
                            "sendLiveChatMessageEndpoint": {
                                "params": "SEND"}}}}}}}}}}}

    def test_entry_live_and_replay(self):
        entry = yt_core.parse_live_chat_entry(self._next_data())
        self.assertEqual(entry["continuation"], "FIRST")
        self.assertFalse(entry["is_replay"])
        self.assertEqual(entry["send_params"], "SEND")
        entry = yt_core.parse_live_chat_entry(self._next_data(True))
        self.assertTrue(entry["is_replay"])
        self.assertIsNone(yt_core.parse_live_chat_entry({"contents": {}}))
        self.assertIsNone(yt_core.parse_live_chat_entry(None))

    def test_mode_from_info(self):
        self.assertEqual(yt_core.chat_mode_from_info(
            {"is_live": True}), "live")
        self.assertEqual(yt_core.chat_mode_from_info(
            {"live_status": "is_upcoming"}), "live")
        self.assertEqual(yt_core.chat_mode_from_info(
            {"was_live": True}), "replay")
        self.assertEqual(yt_core.chat_mode_from_info(
            {"live_status": "post_live"}), "replay")
        self.assertIsNone(yt_core.chat_mode_from_info(
            {"live_status": "not_live"}))
        self.assertIsNone(yt_core.chat_mode_from_info(None))

    def _chat_data(self):
        return {"continuationContents": {"liveChatContinuation": {
            "continuations": [
                {"invalidationContinuationData": {
                    "timeoutMs": 10000, "continuation": "NEXT"}}],
            "actions": [
                {"addChatItemAction": {"item": {
                    "liveChatTextMessageRenderer": {
                        "id": "m1",
                        "authorName": {"simpleText": "@alice"},
                        "authorExternalChannelId": "UC1",
                        "message": {"runs": [
                            {"text": "こんにちは"},
                            {"emoji": {"shortcuts": [":_wave:"]}}]},
                        "authorBadges": [
                            {"liveChatAuthorBadgeRenderer": {
                                "icon": {"iconType": "MODERATOR"}}},
                            {"liveChatAuthorBadgeRenderer": {
                                "customThumbnail": {"thumbnails": []}}}]}}}},
                {"addChatItemAction": {"item": {
                    "liveChatPaidMessageRenderer": {
                        "id": "m2",
                        "authorName": {"simpleText": "@bob"},
                        "message": {"runs": [{"text": "応援"}]},
                        "purchaseAmountText": {"simpleText": "¥500"},
                        "authorBadges": [
                            {"liveChatAuthorBadgeRenderer": {
                                "icon": {"iconType": "OWNER"}}}]}}}},
                {"addChatItemAction": {"item": {
                    "liveChatPlaceholderItemRenderer": {"id": "m3"}}}},
                {"removeChatItemAction": {"targetItemId": "m0"}},
                {"removeChatItemByAuthorAction": {
                    "externalChannelId": "UC9"}},
            ],
            "actionPanel": {"liveChatMessageInputRenderer": {
                "sendButton": {"buttonRenderer": {"serviceEndpoint": {
                    "sendLiveChatMessageEndpoint": {
                        "params": "SEND2"}}}}}}}}}

    def test_parse_live_chat(self):
        result = yt_core.parse_live_chat(self._chat_data())
        self.assertEqual([m["id"] for m in result["messages"]],
                         ["m1", "m2"])
        first = result["messages"][0]
        self.assertEqual(first["author"], "@alice")
        self.assertEqual(first["text"], "こんにちは:_wave:")
        self.assertTrue(first["roles"]["moderator"])
        self.assertTrue(first["roles"]["member"])
        self.assertEqual(yt_core.chat_role_label(first["roles"]),
                         "モデレーター・メンバー")
        paid = result["messages"][1]
        self.assertEqual(paid["kind"], "paid")
        self.assertEqual(paid["amount"], "¥500")
        self.assertTrue(paid["roles"]["owner"])
        self.assertEqual(result["continuation"], "NEXT")
        self.assertEqual(result["timeout_ms"], 10000)
        self.assertEqual(result["send_params"], "SEND2")
        self.assertEqual(result["removed_ids"], ["m0"])
        self.assertEqual(result["removed_author_ids"], ["UC9"])

    def test_parse_replay_offsets_and_continuations(self):
        data = {"continuationContents": {"liveChatContinuation": {
            "continuations": [
                {"liveChatReplayContinuationData": {
                    "continuation": "PAGE2"}},
                {"playerSeekContinuationData": {
                    "continuation": "SEEK"}}],
            "actions": [
                {"replayChatItemAction": {
                    "videoOffsetTimeMsec": "65000",
                    "actions": [{"addChatItemAction": {"item": {
                        "liveChatTextMessageRenderer": {
                            "id": "r1",
                            "authorName": {"simpleText": "@carol"},
                            "message": {"runs": [{"text": "リプレイ"}]},
                        }}}}]}}]}}}
        result = yt_core.parse_live_chat(data)
        self.assertEqual(result["continuation"], "PAGE2")
        self.assertEqual(result["seek_continuation"], "SEEK")
        self.assertEqual(result["messages"][0]["offset"], 65.0)
        due, rest = yt_core.replay_due_messages(
            result["messages"] + [{"id": "x", "offset": 100.0}], 64.0)
        self.assertEqual([m["id"] for m in due], ["r1"])
        self.assertEqual([m["id"] for m in rest], ["x"])

    def test_bodies_and_poll_delay(self):
        body = yt_core.live_chat_poll_body("TOK")
        self.assertEqual(body["continuation"], "TOK")
        self.assertNotIn("currentPlayerState", body)
        body = yt_core.live_chat_poll_body("TOK", 12345)
        self.assertEqual(body["currentPlayerState"]["playerOffsetMs"],
                         "12345")
        send = yt_core.live_chat_send_body("P", "やあ", "123")
        self.assertEqual(send["params"], "P")
        self.assertEqual(send["clientMessageId"], "123")
        self.assertEqual(
            send["richMessage"]["textSegments"], [{"text": "やあ"}])
        self.assertEqual(yt_core.chat_poll_delay_ms(10000), 10000)
        self.assertEqual(yt_core.chat_poll_delay_ms(100), 1000)
        self.assertEqual(yt_core.chat_poll_delay_ms(999999), 15000)
        self.assertEqual(yt_core.chat_poll_delay_ms(None), 5000)

    def test_send_state_and_slow_mode(self):
        enabled, _ = yt_core.chat_send_state(True, "live", "P")
        self.assertTrue(enabled)
        enabled, reason = yt_core.chat_send_state(False, "live", "P")
        self.assertFalse(enabled)
        self.assertIn("ログイン", reason)
        enabled, reason = yt_core.chat_send_state(True, "replay", "P")
        self.assertFalse(enabled)
        self.assertIn("リプレイ", reason)
        enabled, reason = yt_core.chat_send_state(
            True, "live", None, notice="メンバー限定です")
        self.assertFalse(enabled)
        self.assertEqual(reason, "メンバー限定です")
        enabled, reason = yt_core.chat_send_state(
            True, "live", "P", cooldown_remaining=3.2)
        self.assertFalse(enabled)
        self.assertIn("あと4秒", reason)
        self.assertEqual(yt_core.slow_mode_seconds(
            "低速モードが有効です（5秒に1回）"), 5)
        self.assertIsNone(yt_core.slow_mode_seconds("メンバー限定です"))

    def test_comments_result_carries_chat_entry(self):
        result = yt_core.parse_comments(self._next_data(is_replay=True))
        self.assertTrue(result["live_chat"]["is_replay"])
        self.assertEqual(result["live_chat"]["continuation"], "FIRST")

    def test_parse_chat_segments_emoji_and_colors(self):
        data = {"continuationContents": {"liveChatContinuation": {
            "continuations": [],
            "actions": [
                {"addChatItemAction": {"item": {
                    "liveChatTextMessageRenderer": {
                        "id": "e1",
                        "authorName": {"simpleText": "@alice"},
                        "message": {"runs": [
                            {"text": "やあ", "bold": True},
                            {"emoji": {
                                "shortcuts": [":_chillcat:"],
                                "isCustomEmoji": True,
                                "image": {"thumbnails": [
                                    {"url": "https://img.example/24.png",
                                     "width": 24},
                                    {"url": "https://img.example/48.png",
                                     "width": 48},
                                    {"url": "https://img.example/96.png",
                                     "width": 96}]}}},
                            {"emoji": {"shortcuts": [":_noimg:"]}},
                        ]}}}}},
                {"addChatItemAction": {"item": {
                    "liveChatPaidMessageRenderer": {
                        "id": "e2",
                        "authorName": {"simpleText": "@bob"},
                        "message": {"runs": [{"text": "応援"}]},
                        "purchaseAmountText": {"simpleText": "¥500"},
                        "bodyBackgroundColor": 0xFFFFCA28,
                        "bodyTextColor": 0xFF000000,
                        "authorNameTextColor": 0xFF333333}}}},
            ]}}}
        messages = yt_core.parse_live_chat(data)["messages"]
        segments = messages[0]["segments"]
        self.assertEqual(segments[0], {"text": "やあ", "bold": True})
        self.assertEqual(segments[1]["emoji"], ":_chillcat:")
        self.assertEqual(segments[1]["url"], "https://img.example/48.png")
        self.assertTrue(segments[1]["custom"])
        self.assertIsNone(segments[2]["url"])
        self.assertEqual(messages[0]["text"], "やあ:_chillcat::_noimg:")
        paid = messages[1]
        self.assertEqual(paid["body_bg"], "#ffca28")
        self.assertEqual(paid["body_text_color"], "#000000")
        self.assertEqual(paid["author_color"], "#333333")

    def test_chat_message_style_role_colors(self):
        base = {"author": "@alice", "kind": "text", "text": "hi"}
        page, bg = yt_core.chat_message_style(base, dark=True)
        self.assertIsNone(bg)
        self.assertIn("color:#aaaaaa", page)          # 一般は灰
        self.assertIn("<b>@alice</b>", page)
        page, _ = yt_core.chat_message_style(
            dict(base, roles={"member": True}), dark=True)
        self.assertIn("color:#3ecf5a", page)          # メンバーは緑
        page, _ = yt_core.chat_message_style(
            dict(base, roles={"moderator": True, "member": True}),
            dark=True)
        self.assertIn("color:#7aa2ff", page)          # モデレーター優先で青
        page, _ = yt_core.chat_message_style(
            dict(base, roles={"owner": True}), dark=True)
        self.assertIn("background-color:#ffd600", page)  # 配信者は黄背景
        self.assertIn("color:#111111", page)
        page, _ = yt_core.chat_message_style(base, dark=False)
        self.assertIn("color:#606060", page)          # ライトテーマの灰

    def test_chat_message_style_emoji_and_escape(self):
        message = {"author": "@a<b>", "kind": "text", "segments": [
            {"text": "<script>"},
            {"emoji": ":_cat:", "url": "https://img.example/cat.png"},
            {"emoji": ":_dog:", "url": None},
        ]}
        page, _ = yt_core.chat_message_style(message, dark=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("@a&lt;b&gt;", page)
        self.assertIn('<img src="https://img.example/cat.png"', page)
        self.assertIn(":_dog:", page)                 # 画像なしは表記
        page, _ = yt_core.chat_message_style(
            message, dark=True,
            failed_emoji_urls={"https://img.example/cat.png"})
        self.assertNotIn("<img", page)                # 失敗時は表記へ
        self.assertIn(":_cat:", page)

    def _views_data(self, titles=("トップチャット", "すべてのチャット")):
        items = []
        for i, title in enumerate(titles):
            items.append({
                "title": title, "selected": i == 0,
                "continuation": {"reloadContinuationData": {
                    "continuation": f"VIEW{i}"}}})
        return {"contents": {"twoColumnWatchNextResults": {
            "conversationBar": {"liveChatRenderer": {
                "isReplay": False,
                "continuations": [
                    {"reloadContinuationData": {"continuation": "FIRST"}}],
                "header": {"liveChatHeaderRenderer": {
                    "viewSelector": {"sortFilterSubMenuRenderer": {
                        "subMenuItems": items}}}}}}}}}

    def test_parse_chat_views(self):
        entry = yt_core.parse_live_chat_entry(self._views_data())
        views = entry["views"]
        self.assertEqual([v["kind"] for v in views], ["top", "all"])
        self.assertEqual(yt_core.selected_chat_view(views), "top")
        self.assertEqual(
            yt_core.chat_view_continuation(views, "all"), "VIEW1")
        self.assertIsNone(yt_core.chat_view_continuation(views, "x"))
        self.assertEqual(yt_core.chat_view_label("top"), "トップチャット")
        self.assertEqual(yt_core.chat_view_label("all"), "すべてのチャット")
        # 英語・旧表記でも判定できる
        views = yt_core.parse_live_chat_entry(
            self._views_data(("Top chat", "Live chat")))["views"]
        self.assertEqual([v["kind"] for v in views], ["top", "all"])
        # 未知ロケールは公式の並び（トップ、すべて）で割り当てる
        views = yt_core.parse_live_chat_entry(
            self._views_data(("A", "B")))["views"]
        self.assertEqual([v["kind"] for v in views], ["top", "all"])
        # 選択肢が無い入口では空（切り替えUIを出さない）
        entry = yt_core.parse_live_chat_entry(self._next_data())
        self.assertEqual(entry["views"], [])
        self.assertEqual(entry["banners"], [])

    def _banner_renderer(self, action_id="pin1", text="固定です"):
        return {"liveChatBannerRenderer": {
            "actionId": action_id,
            "header": {"liveChatBannerHeaderRenderer": {
                "text": {"runs": [{"text": "@ownerさんが固定しました"}]},
                "icon": {"iconType": "PIN"}}},
            "contents": {"liveChatTextMessageRenderer": {
                "id": "pinned-msg",
                "authorName": {"simpleText": "@owner"},
                "message": {"runs": [
                    {"text": text},
                    {"emoji": {"shortcuts": [":_wave:"]}}]},
                "authorBadges": [
                    {"liveChatAuthorBadgeRenderer": {
                        "icon": {"iconType": "OWNER"}}}]}}}}

    def test_parse_pinned_banner_add_and_remove(self):
        data = {"continuationContents": {"liveChatContinuation": {
            "continuations": [
                {"invalidationContinuationData": {
                    "timeoutMs": 5000, "continuation": "NEXT"}}],
            "actions": [
                {"addBannerToLiveChatCommand": {
                    "bannerRenderer": self._banner_renderer()}},
                {"addBannerToLiveChatCommand": {"bannerRenderer": {
                    "liveChatBannerRenderer": {
                        "actionId": "poll1",
                        "contents": {"pollRenderer": {"id": "p"}}}}}},
                {"removeBannerForLiveChatCommand": {
                    "targetActionId": "old-pin"}},
            ]}}}
        result = yt_core.parse_live_chat(data)
        # アンケートのバナーは固定メッセージとして出さない
        self.assertEqual(len(result["banners"]), 1)
        banner = result["banners"][0]
        self.assertEqual(banner["action_id"], "pin1")
        self.assertEqual(banner["header"], "@ownerさんが固定しました")
        self.assertEqual(banner["message"]["author"], "@owner")
        self.assertEqual(banner["message"]["text"], "固定です:_wave:")
        self.assertTrue(banner["message"]["roles"]["owner"])
        self.assertEqual(result["removed_banners"],
                         [{"action_id": "old-pin", "offset": None}])
        # 固定バナーの見出しは投稿制限の案内文にしない
        self.assertEqual(result["notice"], "")

    def test_parse_replay_banner_offsets(self):
        data = {"continuationContents": {"liveChatContinuation": {
            "continuations": [
                {"liveChatReplayContinuationData": {
                    "continuation": "PAGE2"}}],
            "actions": [
                {"replayChatItemAction": {
                    "videoOffsetTimeMsec": "30000",
                    "actions": [{"addBannerToLiveChatCommand": {
                        "bannerRenderer": self._banner_renderer()}}]}},
                {"replayChatItemAction": {
                    "videoOffsetTimeMsec": "90000",
                    "actions": [{"removeBannerForLiveChatCommand": {
                        "targetActionId": "pin1"}}]}},
            ]}}}
        result = yt_core.parse_live_chat(data)
        self.assertEqual(result["banners"][0]["offset"], 30.0)
        self.assertEqual(result["removed_banners"][0]["offset"], 90.0)

    def test_banner_events_at_position(self):
        banner = {"action_id": "pin1", "header": "固定",
                  "message": {"id": "m", "text": "x"}}
        events = yt_core.merge_banner_events([], [
            {"type": "add", "banner": banner, "offset": 30.0}])
        # 取り直し・表示切り替えで同じ追加が再送されても1件
        events = yt_core.merge_banner_events(events, [
            {"type": "add", "banner": banner, "offset": 40.0}])
        self.assertEqual(len(events), 1)
        self.assertEqual(yt_core.banners_at(events, 29.0), [])
        self.assertEqual(yt_core.banners_at(events, 30.0), [banner])
        events = yt_core.merge_banner_events(events, [
            {"type": "remove", "action_id": "pin1", "offset": 90.0}])
        self.assertEqual(yt_core.banners_at(events, 60.0), [banner])
        self.assertEqual(yt_core.banners_at(events, 90.0), [])
        # 解除後の再固定は通る。offset不明の追加は最初から有効
        events = yt_core.merge_banner_events(events, [
            {"type": "add", "banner": banner, "offset": None}])
        self.assertEqual(yt_core.banners_at(events, 0.0), [banner])
        self.assertEqual(yt_core.banners_at(events), [banner])

    def test_chat_banner_html(self):
        banner = {"action_id": "pin1", "header": "<固定>",
                  "message": {"author": "@owner", "kind": "text",
                              "roles": {"owner": True},
                              "segments": [
                                  {"text": "<b>案内</b>"},
                                  {"emoji": ":_cat:", "url": None}]}}
        page = yt_core.chat_banner_html(banner, dark=True)
        self.assertIn("&lt;固定&gt;", page)
        self.assertIn("&lt;b&gt;案内&lt;/b&gt;", page)
        self.assertIn("background-color:#ffd600", page)  # 配信者は黄背景
        self.assertIn(":_cat:", page)
        page = yt_core.chat_banner_html(
            {"message": {"author": "@a", "text": "hi"}}, dark=False)
        self.assertIn("固定メッセージ", page)  # 見出しが無ければ既定

    def test_chat_message_style_paid_and_membership(self):
        paid = {"author": "@bob", "kind": "paid", "amount": "¥500",
                "text": "応援", "body_bg": "#ffca28"}
        page, bg = yt_core.chat_message_style(paid, dark=True)
        self.assertEqual(bg, "#ffca28")
        self.assertIn("color:#111111", page)          # 明るい背景は黒文字
        self.assertIn("[¥500]", page)
        dark_paid = dict(paid, body_bg="#1565c0",
                         body_text_color="#ffffff")
        page, bg = yt_core.chat_message_style(dark_paid, dark=True)
        self.assertIn("color:#ffffff", page)          # 公式指定を優先
        member = {"author": "@carol", "kind": "membership", "text": ""}
        page, bg = yt_core.chat_message_style(member, dark=True)
        self.assertEqual(bg, "#0f7a44")               # 既定の緑背景
        self.assertIn("メンバーになりました", page)
        sticker = {"author": "@dan", "kind": "paid_sticker",
                   "amount": "¥200", "text": "",
                   "sticker_url": "https://img.example/sticker.png"}
        page, bg = yt_core.chat_message_style(sticker, dark=True)
        self.assertIn("sticker.png", page)
        self.assertIsNotNone(bg)


class DescriptionHtmlTest(unittest.TestCase):
    def test_paragraphs_and_escape(self):
        page = yt_core.description_html(
            "一行目\n二行目\n\n<script>alert(1)</script>", dark=True)
        self.assertIn("一行目<br>二行目", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertEqual(page.count("<p "), 2)  # 空行で段落が分かれる

    def test_url_link_trailing_punctuation(self):
        page = yt_core.description_html(
            "詳細は https://example.com/a_(b)。次は"
            "（https://example.com/x）です", dark=True)
        self.assertIn('href="https://example.com/a_(b)"', page)
        self.assertIn('href="https://example.com/x"', page)
        self.assertIn("</a>。次は", page)

    def test_timestamp_seek_links(self):
        page = yt_core.description_html(
            "0:00 開始\n12:34 本題\n1:02:03 終わり\n23:10:99 は時刻でない",
            dark=True)
        self.assertIn('href="seek:0"', page)
        self.assertIn('href="seek:754"', page)
        self.assertIn('href="seek:3723"', page)
        self.assertNotIn('seek:83499', page)

    def test_hashtag_colored_not_escaped(self):
        page = yt_core.description_html("#天気 #live。 本文#タグでない",
                                        dark=False)
        self.assertIn('>#天気</span>', page)
        self.assertIn('>#live</span>。', page)
        self.assertNotIn('>本文#タグでない</span>', page)

    def test_empty_and_preview(self):
        self.assertIn("説明はありません", yt_core.description_html(""))
        preview, truncated = yt_core.description_preview("短い説明")
        self.assertEqual((preview, truncated), ("短い説明", False))
        preview, truncated = yt_core.description_preview(
            "1\n2\n3\n4\n5")
        self.assertTrue(truncated)
        self.assertTrue(preview.endswith("…"))
        preview, truncated = yt_core.description_preview("あ" * 200)
        self.assertTrue(truncated)
        self.assertLessEqual(len(preview), 161)

    def test_display_collapsed_preview_expanded_full(self):
        text = "1行目\n2行目\n3行目\n4行目 https://example.com/x"
        page, truncated = yt_core.description_display(text, dark=True)
        self.assertTrue(truncated)
        self.assertIn("1行目<br>2行目<br>3行目…", page)
        self.assertNotIn("4行目", page)      # 折りたたみは冒頭だけ
        self.assertNotIn("<a ", page)
        page, truncated = yt_core.description_display(
            text, expanded=True, dark=True)
        self.assertTrue(truncated)
        self.assertIn("4行目", page)          # 展開で全文
        self.assertIn('href="https://example.com/x"', page)
        # 短い説明は折りたたみでも全文（リンク付き）でトグルなし
        page, truncated = yt_core.description_display(
            "短い https://example.com/y", dark=True)
        self.assertFalse(truncated)
        self.assertIn('href="https://example.com/y"', page)
        # プレビュー側もエスケープされる
        page, _ = yt_core.description_display(
            "<b>太字でない</b>\n2\n3\n4", dark=True)
        self.assertIn("&lt;b&gt;", page)
        self.assertNotIn("<b>", page)

    def test_capped_list_height(self):
        self.assertEqual(yt_core.capped_list_height(0), 0)
        self.assertEqual(yt_core.capped_list_height(-5), 0)
        self.assertEqual(yt_core.capped_list_height(None), 0)
        self.assertEqual(yt_core.capped_list_height(90), 90)
        self.assertEqual(yt_core.capped_list_height(500), 210)
        self.assertEqual(yt_core.capped_list_height(500, cap=120), 120)



def _music_song_item(video_id="dQw4w9WgXcQ", title="テスト曲"):
    return {"musicResponsiveListItemRenderer": {
        "flexColumns": [
            {"musicResponsiveListItemFlexColumnRenderer": {"text": {
                "runs": [{"text": title, "navigationEndpoint": {
                    "watchEndpoint": {
                        "videoId": video_id,
                        "watchEndpointMusicSupportedConfigs": {
                            "watchEndpointMusicConfig": {
                                "musicVideoType":
                                    "MUSIC_VIDEO_TYPE_ATV"}}}}}]}}},
            {"musicResponsiveListItemFlexColumnRenderer": {"text": {
                "runs": [
                    {"text": "テスト歌手", "navigationEndpoint": {
                        "browseEndpoint": {
                            "browseId": "UCxxxxxxxxxxxxxxxxxxxxxx",
                            "browseEndpointContextSupportedConfigs": {
                                "browseEndpointContextMusicConfig": {
                                    "pageType":
                                        "MUSIC_PAGE_TYPE_ARTIST"}}}}},
                    {"text": " • "},
                    {"text": "テストアルバム", "navigationEndpoint": {
                        "browseEndpoint": {
                            "browseId": "MPREb_testalbum",
                            "browseEndpointContextSupportedConfigs": {
                                "browseEndpointContextMusicConfig": {
                                    "pageType":
                                        "MUSIC_PAGE_TYPE_ALBUM"}}}}},
                ]}}},
        ],
        "fixedColumns": [
            {"musicResponsiveListItemFixedColumnRenderer": {
                "text": {"runs": [{"text": "3:45"}]}}},
        ],
        "thumbnail": {"musicThumbnailRenderer": {"thumbnail": {
            "thumbnails": [
                {"url": "https://example.com/small.jpg", "width": 60},
                {"url": "https://example.com/big.jpg", "width": 544},
            ]}}},
    }}


class MusicParseTest(unittest.TestCase):
    def test_context_and_headers_origin(self):
        ctx = yt_core.music_context()
        self.assertEqual(ctx["client"]["clientName"], "WEB_REMIX")
        mobile = yt_core.music_context(mobile=True)
        self.assertEqual(mobile["client"]["clientName"], "ANDROID_MUSIC")
        headers = yt_core.music_headers({"SAPISID": "secret-value"},
                                        timestamp=123)
        self.assertEqual(headers["Origin"], "https://music.youtube.com")
        self.assertIn("SAPISIDHASH 123_", headers["Authorization"])
        # 認証情報そのものはAuthorizationに平文で出ない
        self.assertNotIn("secret-value", headers["Authorization"])
        self.assertEqual(headers["Referer"], "https://music.youtube.com/")

    def test_library_status_and_response_notice(self):
        # ログイン済みでは未ログイン文言を出さない
        self.assertNotIn("ログイン連携後",
                         yt_core.music_library_status_text(True))
        self.assertIn("ログイン連携後",
                      yt_core.music_library_status_text(False))
        data = {"contents": [{"alertRenderer": {
            "text": {"runs": [{"text": "サインインして"}]},
        }}]}
        self.assertEqual(yt_core.music_response_notice(data),
                         "サインインして")
        data = {"x": {"signInEndpoint": {}}}
        self.assertIn("サインイン", yt_core.music_response_notice(data))
        self.assertIsNone(yt_core.music_response_notice({"contents": []}))

    def test_parse_song_item(self):
        data = {"contents": [_music_song_item()]}
        entries = yt_core.parse_music_items(data)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["kind"], "song")
        self.assertEqual(entry["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(entry["artist"], "テスト歌手")
        self.assertEqual(entry["album"], "テストアルバム")
        self.assertEqual(entry["duration"], 225)
        self.assertEqual(entry["thumbnail"], "https://example.com/big.jpg")
        self.assertIn("テスト曲", yt_core.music_entry_label(entry))
        self.assertIn("3:45", yt_core.music_entry_label(entry))

    def test_parse_home_shelves_and_dedupe(self):
        album = {"musicTwoRowItemRenderer": {
            "title": {"runs": [{"text": "名盤"}]},
            "subtitle": {"runs": [
                {"text": "アルバム"}, {"text": " • "},
                {"text": "テスト歌手"}, {"text": " • "},
                {"text": "2020"}]},
            "navigationEndpoint": {"browseEndpoint": {
                "browseId": "MPREb_album1"}},
            "thumbnailRenderer": {"musicThumbnailRenderer": {
                "thumbnail": {"thumbnails": [
                    {"url": "https://example.com/a.jpg", "width": 226}]}}},
        }}
        shelf = {"musicCarouselShelfRenderer": {
            "header": {"musicCarouselShelfBasicHeaderRenderer": {
                "title": {"runs": [{"text": "おすすめの曲"}]}}},
            "contents": [_music_song_item(), album, _music_song_item()],
        }}
        entries = yt_core.parse_music_items({"contents": [shelf]})
        self.assertEqual(len(entries), 2)  # 同じ曲は重複排除
        self.assertEqual(entries[0]["shelf"], "おすすめの曲")
        self.assertEqual(entries[1]["kind"], "album")
        self.assertEqual(entries[1]["browse_id"], "MPREb_album1")
        self.assertIn("[アルバム]", yt_core.music_entry_label(entries[1]))
        # dedupe=Falseでは重複も残る（アルバム曲順用）
        entries = yt_core.parse_music_items(
            {"contents": [shelf]}, dedupe=False)
        self.assertEqual(len(entries), 3)

    def test_parse_artist_and_playlist(self):
        artist = {"musicResponsiveListItemRenderer": {
            "flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {
                    "runs": [{"text": "テスト歌手"}]}}},
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {
                    "runs": [{"text": "アーティスト"}]}}},
            ],
            "navigationEndpoint": {"browseEndpoint": {
                "browseId": "UCxxxxxxxxxxxxxxxxxxxxxx"}},
        }}
        playlist = {"musicTwoRowItemRenderer": {
            "title": {"runs": [{"text": "お気に入り"}]},
            "subtitle": {"runs": [{"text": "プレイリスト"}]},
            "navigationEndpoint": {"browseEndpoint": {
                "browseId": "VLPLtestplaylist"}},
        }}
        entries = yt_core.parse_music_items(
            {"contents": [artist, playlist]})
        self.assertEqual([e["kind"] for e in entries],
                         ["artist", "playlist"])

    def test_parse_collection_header(self):
        data = {
            "header": {"musicDetailHeaderRenderer": {
                "title": {"runs": [{"text": "名盤"}]},
                "subtitle": {"runs": [{"text": "アルバム • 2020"}]},
                "thumbnail": {"musicThumbnailRenderer": {"thumbnail": {
                    "thumbnails": [
                        {"url": "https://example.com/c.jpg",
                         "width": 544}]}}},
            }},
            "contents": [_music_song_item(),
                         _music_song_item(title="2曲目")],
        }
        page = yt_core.parse_music_collection(data)
        self.assertEqual(page["title"], "名盤")
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["thumbnail"], "https://example.com/c.jpg")


def _music_continuation_item(token):
    return {"continuationItemRenderer": {
        "continuationEndpoint": {
            "continuationCommand": {"token": token}}}}


def _music_shelf(title, contents):
    return {"musicCarouselShelfRenderer": {
        "header": {"musicCarouselShelfBasicHeaderRenderer": {
            "title": {"runs": [{"text": title}]}}},
        "contents": contents,
    }}


class MusicHomeContinuationTest(unittest.TestCase):
    def test_token_from_section_list_continuations(self):
        data = {"contents": {"sectionListRenderer": {
            "contents": [_music_shelf("棚A", [_music_song_item()])],
            "continuations": [{"nextContinuationData": {
                "continuation": "TOKEN1",
                "clickTrackingParams": "xyz"}}],
        }}}
        self.assertEqual(
            yt_core.music_home_continuation_token(data), "TOKEN1")
        page = yt_core.parse_music_home_page(data)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["items"][0]["shelf"], "棚A")
        self.assertEqual(page["continuation"], "TOKEN1")

    def test_token_from_append_continuation_items(self):
        # 続きページの形（appendContinuationItemsAction配下に
        # 棚とcontinuationItemRendererが並ぶ）
        data = {"onResponseReceivedActions": [{
            "appendContinuationItemsAction": {
                "continuationItems": [
                    _music_shelf("棚B", [_music_song_item(
                        video_id="aaaaaaaaaaa", title="続きの曲")]),
                    _music_continuation_item("TOKEN2"),
                ]}}]}
        page = yt_core.parse_music_home_page(data)
        self.assertEqual(page["continuation"], "TOKEN2")
        self.assertEqual([e["title"] for e in page["items"]], ["続きの曲"])
        self.assertEqual(page["items"][0]["shelf"], "棚B")

    def test_section_list_continuation_contents(self):
        data = {"continuationContents": {"sectionListContinuation": {
            "contents": [_music_shelf("棚C", [_music_song_item()])],
            "continuations": [{"nextContinuationData": {
                "continuation": "TOKEN3"}}],
        }}}
        self.assertEqual(
            yt_core.music_home_continuation_token(data), "TOKEN3")

    def test_shelf_internal_continuation_is_ignored(self):
        # 棚単体の続きトークンはホーム全体の続きではない
        shelf = _music_shelf("棚A", [
            _music_song_item(), _music_continuation_item("SHELF_TOKEN")])
        self.assertIsNone(yt_core.music_home_continuation_token(
            {"contents": [shelf]}))
        # ページ側のトークンがあればそちらを優先する
        data = {"contents": [shelf, _music_continuation_item("PAGE_TOKEN")]}
        self.assertEqual(
            yt_core.music_home_continuation_token(data), "PAGE_TOKEN")

    def test_no_token_and_malformed(self):
        self.assertIsNone(yt_core.music_home_continuation_token({}))
        self.assertIsNone(yt_core.music_home_continuation_token(None))
        self.assertIsNone(yt_core.music_home_continuation_token(
            {"continuationItemRenderer": {"continuationEndpoint": {}}}))
        self.assertIsNone(yt_core.music_home_continuation_token(
            {"sectionListRenderer": {"continuations": [{}]}}))
        page = yt_core.parse_music_home_page({"contents": []})
        self.assertEqual(page, {"items": [], "continuation": None})

    def test_new_music_entries_dedupes(self):
        def entry(video_id, title, kind="song"):
            return {"kind": kind, "video_id": video_id,
                    "browse_id": None, "playlist_id": None,
                    "title": title}
        existing = [entry("aaaaaaaaaaa", "曲A"), entry("bbbbbbbbbbb", "曲B")]
        candidates = [
            entry("bbbbbbbbbbb", "曲B"),          # 既存と重複
            entry("ccccccccccc", "曲C"),          # 新規
            entry("ccccccccccc", "曲C"),          # 候補内で重複
            entry("aaaaaaaaaaa", "曲A（別版）"),  # 同IDでも別タイトル
            entry("aaaaaaaaaaa", "曲A", kind="video"),  # 別種別
        ]
        fresh = yt_core.new_music_entries(existing, candidates)
        self.assertEqual(
            [(e["video_id"], e["title"], e["kind"]) for e in fresh],
            [("ccccccccccc", "曲C", "song"),
             ("aaaaaaaaaaa", "曲A（別版）", "song"),
             ("aaaaaaaaaaa", "曲A", "video")])
        self.assertEqual(yt_core.new_music_entries(existing, []), [])
        self.assertEqual(
            len(yt_core.new_music_entries(None, candidates)), 4)

    def test_next_continuation_same_token_stops(self):
        self.assertEqual(
            yt_core.next_music_home_continuation("T1", "T2"), "T2")
        # 同じトークンが返ったら無限ループ防止で終了扱い
        self.assertIsNone(yt_core.next_music_home_continuation("T1", "T1"))
        self.assertIsNone(yt_core.next_music_home_continuation("T1", None))
        self.assertIsNone(yt_core.next_music_home_continuation(None, None))

    def test_should_load_more_near_bottom(self):
        should = yt_core.music_home_should_load_more
        # 末尾近く（表示下端が末尾から10行以内）で取得
        self.assertTrue(should(80, 100, 15, True, False))
        self.assertTrue(should(100, 100, 15, True, False))
        # まだ遠い
        self.assertFalse(should(0, 100, 15, True, False))
        self.assertFalse(should(70, 100, 15, True, False))
        # 続きなし／取得中は取らない
        self.assertFalse(should(100, 100, 15, False, False))
        self.assertFalse(should(100, 100, 15, True, True))
        # スクロールできない短いリストは自動取得しない（ボタン任せ）
        self.assertFalse(should(0, 0, 15, True, False))
        self.assertFalse(should(None, 100, 15, True, False))
        # 失敗直後のクールダウン中は自動取得しない
        self.assertFalse(should(100, 100, 15, True, False,
                                now=10.0, retry_after=15.0))
        self.assertTrue(should(100, 100, 15, True, False,
                               now=15.0, retry_after=15.0))

    def test_status_text(self):
        self.assertIn("空の応答", yt_core.music_home_status_text(0, False))
        text = yt_core.music_home_status_text(50, True)
        self.assertIn("50件", text)
        self.assertIn("続きあり", text)
        text = yt_core.music_home_status_text(80, True, added=30)
        self.assertIn("80件", text)
        self.assertIn("+30件", text)
        text = yt_core.music_home_status_text(80, False, added=0)
        self.assertIn("新しい項目はありませんでした", text)
        self.assertIn("続きはここまで", text)


class MusicLyricsTest(unittest.TestCase):
    def test_lyrics_browse_id(self):
        data = {"tabs": [{"tabRenderer": {"endpoint": {
            "browseEndpoint": {"browseId": "MPLYt_test123"}}}}]}
        self.assertEqual(yt_core.parse_music_lyrics_browse_id(data),
                         "MPLYt_test123")
        self.assertIsNone(yt_core.parse_music_lyrics_browse_id({"a": 1}))

    def test_timed_lyrics(self):
        data = {"contents": [{"elementRenderer": {"newElement": {
            "type": {"componentType": {"model": {
                "timedLyricsModel": {"lyricsData": {
                    "timedLyricsData": [
                        {"lyricLine": "一行目", "cueRange": {
                            "startTimeMilliseconds": "1000",
                            "endTimeMilliseconds": "3000",
                            "metadata": {"id": "1"}}},
                        {"lyricLine": "二行目", "cueRange": {
                            "startTimeMilliseconds": "3000",
                            "endTimeMilliseconds": "5000",
                            "metadata": {"id": "2"}}},
                    ]}}}}}}}}]}
        lyrics = yt_core.parse_music_lyrics(data)
        self.assertTrue(lyrics["timed"])
        self.assertEqual(lyrics["lines"][0]["start"], 1.0)
        self.assertEqual(yt_core.lyric_index_at(lyrics["lines"], 0.5), -1)
        self.assertEqual(yt_core.lyric_index_at(lyrics["lines"], 1.0), 0)
        self.assertEqual(yt_core.lyric_index_at(lyrics["lines"], 4.9), 1)
        self.assertEqual(yt_core.lyric_index_at(lyrics["lines"], 99), 1)

    def test_plain_lyrics_and_none(self):
        data = {"contents": [{"musicDescriptionShelfRenderer": {
            "description": {"runs": [{"text": "一行目\n二行目"}]},
            "footer": {"runs": [{"text": "提供: テスト"}]},
        }}]}
        lyrics = yt_core.parse_music_lyrics(data)
        self.assertFalse(lyrics["timed"])
        self.assertEqual(lyrics["text"], "一行目\n二行目")
        self.assertEqual(lyrics["source"], "提供: テスト")
        self.assertEqual(
            yt_core.lyric_index_at(lyrics["lines"], 10), -1)
        self.assertIsNone(yt_core.parse_music_lyrics({"contents": []}))


class QueueTest(unittest.TestCase):
    def test_next_off_all_one(self):
        self.assertEqual(yt_core.queue_next_index(3, 0), 1)
        self.assertIsNone(yt_core.queue_next_index(3, 2))
        self.assertEqual(yt_core.queue_next_index(3, 2, repeat="all"), 0)
        self.assertEqual(yt_core.queue_next_index(3, 1, repeat="one"), 1)
        self.assertIsNone(yt_core.queue_next_index(0, 0))

    def test_prev(self):
        self.assertEqual(
            yt_core.queue_next_index(3, 1, direction=-1), 0)
        self.assertIsNone(yt_core.queue_next_index(3, 0, direction=-1))
        self.assertEqual(yt_core.queue_next_index(
            3, 0, repeat="all", direction=-1), 2)

    def test_shuffle_avoids_current(self):
        for rand in (0.0, 0.25, 0.5, 0.99):
            nxt = yt_core.queue_next_index(
                4, 2, shuffle=True, rand=rand)
            self.assertNotEqual(nxt, 2)
            self.assertTrue(0 <= nxt < 4)
        self.assertEqual(
            yt_core.queue_next_index(1, 0, shuffle=True, rand=0.5), None)
        self.assertEqual(yt_core.queue_next_index(
            1, 0, repeat="all", shuffle=True, rand=0.5), 0)


class PlaybackKeyActionTest(unittest.TestCase):
    """nico-player寄せキーボード操作のフォーカス判定。"""

    def test_basic_actions(self):
        cases = {
            "left": "seek_back", "right": "seek_forward",
            "up": "volume_up", "down": "volume_down",
            "f": "fullscreen", "f11": "fullscreen",
            "space": "toggle_pause", "escape": "exit_fullscreen",
        }
        for key, action in cases.items():
            self.assertEqual(yt_core.playback_key_action(key), action, key)
        self.assertIsNone(yt_core.playback_key_action("a"))
        self.assertIsNone(yt_core.playback_key_action(None))

    def test_modifiers_modal_popup_window_block(self):
        self.assertIsNone(yt_core.playback_key_action(
            "space", modifiers=("ctrl",)))
        self.assertIsNone(yt_core.playback_key_action(
            "left", modifiers=("shift",)))
        self.assertIsNone(yt_core.playback_key_action("space", modal=True))
        self.assertIsNone(yt_core.playback_key_action("f", popup=True))
        self.assertIsNone(yt_core.playback_key_action(
            "space", window_allowed=False))

    def test_text_focus_blocks_all(self):
        for kind in ("text", "combo", "spin"):
            for key in ("space", "f", "left", "up"):
                self.assertIsNone(yt_core.playback_key_action(
                    key, focus_kind=kind), (kind, key))
            # Escだけは全画面を抜けるために通す
            self.assertEqual(yt_core.playback_key_action(
                "escape", focus_kind=kind), "exit_fullscreen")

    def test_slider_and_list_keep_arrows_only(self):
        for kind in ("slider", "list"):
            for key in ("left", "right", "up", "down"):
                self.assertIsNone(yt_core.playback_key_action(
                    key, focus_kind=kind), (kind, key))
            # スペース・Fは奪ってよい（nicoと同じ判定）
            self.assertEqual(yt_core.playback_key_action(
                "space", focus_kind=kind), "toggle_pause")
            self.assertEqual(yt_core.playback_key_action(
                "f", focus_kind=kind), "fullscreen")


class SeekRelativeTest(unittest.TestCase):
    def test_clamp_to_range(self):
        self.assertEqual(yt_core.seek_relative_target(100, 10, 600), 110)
        self.assertEqual(yt_core.seek_relative_target(100, -10, 600), 90)
        self.assertEqual(yt_core.seek_relative_target(5, -10, 600), 0.0)
        self.assertEqual(yt_core.seek_relative_target(595, 10, 600), 600)

    def test_unknown_duration_and_bad_input(self):
        self.assertEqual(yt_core.seek_relative_target(100, 10), 110)
        self.assertEqual(yt_core.seek_relative_target(100, 10, 0), 110)
        self.assertIsNone(yt_core.seek_relative_target(None, 10, 600))
        self.assertIsNone(yt_core.seek_relative_target("x", 10, 600))

    def test_volume_nudge(self):
        self.assertEqual(yt_core.volume_nudge_target(80, 5), 85)
        self.assertEqual(yt_core.volume_nudge_target(98, 5), 100)
        self.assertEqual(yt_core.volume_nudge_target(3, -5), 0)
        self.assertIsNone(yt_core.volume_nudge_target(None, 5))


class ClickToggleDebounceTest(unittest.TestCase):
    def test_debounce_window(self):
        self.assertFalse(yt_core.click_toggle_due(10.0, 10.1))
        self.assertFalse(yt_core.click_toggle_due(10.0, 10.24))
        self.assertTrue(yt_core.click_toggle_due(10.0, 10.25))
        self.assertTrue(yt_core.click_toggle_due(0.0, 100.0))
        self.assertTrue(yt_core.click_toggle_due(None, 100.0))


class CommentHtmlTest(unittest.TestCase):
    def test_creator_pinned_and_meta(self):
        page, truncated = yt_core.comment_html({
            "author": "@creator", "text": "ありがとう！",
            "published": "3日前", "likes": "1.2万", "replies": "45",
            "pinned": True, "is_creator": True}, dark=True)
        self.assertFalse(truncated)
        self.assertIn("固定されたコメント", page)
        self.assertIn("background-color:#ffd600", page)  # 投稿者は黄背景
        self.assertIn("投稿者", page)
        self.assertIn("3日前", page)
        self.assertIn("高評価 1.2万", page)
        self.assertIn("返信 45", page)
        self.assertNotIn("comment-toggle", page)

    def test_plain_author_and_escape(self):
        page, _ = yt_core.comment_html({
            "author": "<b>@x</b>", "text": "<script>alert(1)</script>",
            "published": "", "likes": "", "replies": "",
            "pinned": False, "is_creator": False}, dark=False)
        self.assertIn("&lt;b&gt;@x&lt;/b&gt;", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("固定されたコメント", page)
        self.assertNotIn("高評価", page)

    def test_links_and_timestamp_seek(self):
        page, _ = yt_core.comment_html({
            "author": "@a",
            "text": "12:34 ここ https://example.com/x。 #感想",
            "published": "1時間前", "likes": "3", "replies": "",
            "pinned": False, "is_creator": False}, dark=True)
        self.assertIn('href="seek:754"', page)
        self.assertIn('href="https://example.com/x"', page)
        self.assertIn(">#感想</span>", page)

    def test_long_comment_fold_and_expand(self):
        text = "\n".join(f"{i}行目" for i in range(1, 10))
        preview, truncated = yt_core.comment_preview(text)
        self.assertTrue(truncated)
        self.assertIn("6行目", preview)
        self.assertNotIn("7行目", preview)
        page, truncated = yt_core.comment_html(
            {"author": "@a", "text": text}, dark=True)
        self.assertTrue(truncated)
        self.assertIn("もっと読む", page)
        self.assertIn('href="comment-toggle"', page)
        self.assertNotIn("9行目", page)
        page, truncated = yt_core.comment_html(
            {"author": "@a", "text": text}, dark=True, expanded=True)
        self.assertTrue(truncated)
        self.assertIn("9行目", page)
        self.assertIn("閉じる", page)
        # 文字数だけでも折りたたむ
        preview, truncated = yt_core.comment_preview("あ" * 400)
        self.assertTrue(truncated)
        self.assertLessEqual(len(preview), 281)
        self.assertEqual(yt_core.comment_preview("短い"), ("短い", False))


class SliderRatioTest(unittest.TestCase):
    def test_click_position_ratio(self):
        # 溝 x=0 幅=212、つまみ幅=12 → 可動域200、中心は106
        self.assertEqual(yt_core.slider_ratio_from_pos(6, 0, 212, 12), 0.0)
        self.assertEqual(yt_core.slider_ratio_from_pos(106, 0, 212, 12), 0.5)
        self.assertEqual(yt_core.slider_ratio_from_pos(206, 0, 212, 12), 1.0)
        # 両端の外は丸める
        self.assertEqual(yt_core.slider_ratio_from_pos(-50, 0, 212, 12), 0.0)
        self.assertEqual(yt_core.slider_ratio_from_pos(999, 0, 212, 12), 1.0)

    def test_offset_and_inverted_and_bad(self):
        self.assertEqual(
            yt_core.slider_ratio_from_pos(116, 10, 212, 12), 0.5)
        self.assertEqual(
            yt_core.slider_ratio_from_pos(6, 0, 212, 12, inverted=True), 1.0)
        self.assertIsNone(yt_core.slider_ratio_from_pos(10, 0, 12, 12))
        self.assertIsNone(yt_core.slider_ratio_from_pos("x", 0, 212, 12))


class EofRepeatActionTest(unittest.TestCase):
    def test_shorts_loop_has_priority(self):
        for repeat in ("off", "all", "one"):
            self.assertEqual(yt_core.eof_repeat_action(
                queue_length=3, repeat=repeat, is_shorts=True,
                shorts_loop=True, sabr_active=True), "shorts_priority")
        # ShortsループOFFなら通常判定に戻る
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=0, repeat="one", is_shorts=True,
            shorts_loop=False), "seek_zero")

    def test_queue_uses_queue_path(self):
        for repeat in ("off", "all", "one"):
            self.assertEqual(yt_core.eof_repeat_action(
                queue_length=2, repeat=repeat), "queue")

    def test_single_repeat_without_queue(self):
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=0, repeat="one"), "seek_zero")
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=0, repeat="all"), "seek_zero")
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=0, repeat="one", sabr_active=True),
            "restart_relay")
        self.assertIsNone(yt_core.eof_repeat_action(
            queue_length=0, repeat="off"))
        self.assertIsNone(yt_core.eof_repeat_action(
            queue_length=0, repeat="off", sabr_active=True))


    def test_continuous_off_stops_queue_advance(self):
        # 連続再生OFFでは次へ進まない（リピート全体の巻き戻しも含む）
        for repeat in ("off", "all"):
            self.assertIsNone(yt_core.eof_repeat_action(
                queue_length=3, repeat=repeat, continuous=False))
        # リピート1曲は同じ1本の繰り返しなのでOFFでも優先する
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=3, repeat="one", continuous=False), "queue")
        # Shortsループは連続再生OFFでも最優先
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=3, repeat="off", is_shorts=True,
            shorts_loop=True, continuous=False), "shorts_priority")
        # キュー無しリピート（全体＝今の1本）もOFFで繰り返す
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=0, repeat="all", continuous=False), "seek_zero")
        self.assertIsNone(yt_core.eof_repeat_action(
            queue_length=0, repeat="off", continuous=False))
        # 既定は「自動」（明示的リストだけ次へ進む）
        self.assertEqual(
            yt_core.DEFAULT_SETTINGS["continuous_mode"], "auto")

    def test_continuous_mode_and_origin(self):
        # 自動: 再生リスト／Musicだけ進む。おすすめ・検索・履歴等は止まる
        for origin in ("playlist", "music"):
            self.assertTrue(yt_core.continuous_allowed("auto", origin))
        for origin in ("browse", None, ""):
            self.assertFalse(yt_core.continuous_allowed("auto", origin))
        # 常時は出どころによらず進み、なしは進まない
        self.assertTrue(yt_core.continuous_allowed("always", "browse"))
        self.assertFalse(yt_core.continuous_allowed("never", "playlist"))
        # 不正値は自動に寄せる。トグルは自動→常時→なし→自動
        self.assertEqual(
            yt_core.continuous_mode_from_settings(
                {"continuous_mode": "x"}), "auto")
        self.assertEqual(yt_core.continuous_mode_from_settings({}), "auto")
        self.assertEqual(yt_core.next_continuous_mode("auto"), "always")
        self.assertEqual(yt_core.next_continuous_mode("always"), "never")
        self.assertEqual(yt_core.next_continuous_mode("never"), "auto")
        # EOF判定と組み合わせ: 自動＋おすすめは止まり、自動＋リストは進む
        self.assertIsNone(yt_core.eof_repeat_action(
            queue_length=3, repeat="off",
            continuous=yt_core.continuous_allowed("auto", "browse")))
        self.assertEqual(yt_core.eof_repeat_action(
            queue_length=3, repeat="off",
            continuous=yt_core.continuous_allowed("auto", "playlist")),
            "queue")


class SearchBarRouteTest(unittest.TestCase):
    def test_video_mode(self):
        route = yt_core.search_bar_route()
        self.assertEqual(route["kind"], "video")
        self.assertEqual(route["placeholder"], "キーワード検索")
        self.assertEqual(route["tab_index"], 2)
        self.assertFalse(route["close_subtitle_list"])

    def test_music_mode(self):
        route = yt_core.search_bar_route(music_mode=True)
        self.assertEqual(route["kind"], "music")
        self.assertEqual(route["placeholder"], "曲・アーティストを検索")
        self.assertEqual(route["tab_index"], 2)
        self.assertFalse(route["close_subtitle_list"])

    def test_subtitle_list_closes_on_video_search(self):
        route = yt_core.search_bar_route(subtitle_list_mode=True)
        self.assertEqual(route["kind"], "video")
        self.assertTrue(route["close_subtitle_list"])
        # Musicと字幕一覧は排他なので、Music側では閉じる対象にならない
        route = yt_core.search_bar_route(
            music_mode=True, subtitle_list_mode=True)
        self.assertEqual(route["kind"], "music")
        self.assertFalse(route["close_subtitle_list"])


class FullscreenOverlayTest(unittest.TestCase):
    def test_visible_only_in_fullscreen_and_not_idle(self):
        self.assertTrue(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds=0.0))
        self.assertTrue(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds=2.4))
        self.assertFalse(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds=2.5))
        self.assertFalse(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds=10.0))
        self.assertFalse(yt_core.fullscreen_overlay_visible(
            fullscreen=False, idle_seconds=0.0))

    def test_invalid_idle_is_treated_as_active(self):
        self.assertTrue(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds=None))
        self.assertTrue(yt_core.fullscreen_overlay_visible(
            fullscreen=True, idle_seconds="x"))

    def test_title_overlay_conditions(self):
        self.assertTrue(yt_core.title_overlay_should_show(
            fullscreen=True, has_title=True, cursor_in_video=True,
            idle_seconds=0.5))
        self.assertFalse(yt_core.title_overlay_should_show(
            fullscreen=True, has_title=False, cursor_in_video=True))
        self.assertFalse(yt_core.title_overlay_should_show(
            fullscreen=True, has_title=True, cursor_in_video=False))
        self.assertFalse(yt_core.title_overlay_should_show(
            fullscreen=False, has_title=True, cursor_in_video=True))
        self.assertFalse(yt_core.title_overlay_should_show(
            fullscreen=True, has_title=True, cursor_in_video=True,
            idle_seconds=99.0))


class PanelMagnetTest(unittest.TestCase):
    """分離パネルの追従（nico-playerのマグネット）の判定と配置計算。"""

    def test_sync_only_when_detached_and_magnet_on(self):
        self.assertTrue(yt_core.panel_magnet_should_sync(True, True))
        self.assertFalse(yt_core.panel_magnet_should_sync(True, False))
        self.assertFalse(yt_core.panel_magnet_should_sync(False, True))
        self.assertFalse(yt_core.panel_magnet_should_sync(False, False))

    def test_no_sync_in_fullscreen_or_minimized(self):
        # 全画面中は吸着させると画面外へ飛ぶのでその場に残す
        self.assertFalse(yt_core.panel_magnet_should_sync(
            True, True, fullscreen=True))
        self.assertFalse(yt_core.panel_magnet_should_sync(
            True, True, minimized=True))
        self.assertTrue(yt_core.panel_magnet_should_sync(
            True, True, fullscreen=False, minimized=False))

    def test_geometry_snaps_to_main_right_with_gap(self):
        # メイン(100, 50, 1280x800)の右横に8px空けて、上端そろえ、
        # 高さはメイン合わせ、幅はパネルの今の幅(420)を保つ
        self.assertEqual(
            yt_core.detached_panel_geometry(100, 50, 1280, 800, 420),
            (100 + 1280 + 8, 50, 420, 800))
        self.assertEqual(yt_core.PANEL_MAGNET_GAP, 8)

    def test_geometry_follows_main_move_and_resize(self):
        # メインを動かす／広げると吸着先も同じだけずれる
        before = yt_core.detached_panel_geometry(0, 0, 1000, 700, 400)
        moved = yt_core.detached_panel_geometry(200, 100, 1000, 700, 400)
        self.assertEqual(moved, (before[0] + 200, before[1] + 100, 400, 700))
        resized = yt_core.detached_panel_geometry(0, 0, 1200, 900, 400)
        self.assertEqual(resized, (1208, 0, 400, 900))

    def test_geometry_custom_gap_and_minimum_size(self):
        self.assertEqual(
            yt_core.detached_panel_geometry(0, 0, 1000, 700, 400, gap=0),
            (1000, 0, 400, 700))
        # 幅・高さが潰れた値でも1以上に丸める
        self.assertEqual(
            yt_core.detached_panel_geometry(0, 0, 1000, 0, 0),
            (1008, 0, 1, 1))

    def test_magnet_default_on_and_setting_roundtrip(self):
        # nico-playerと同じく既定ON。OFFにしたら次回起動でもOFF
        self.assertTrue(yt_core.DEFAULT_SETTINGS["panel_magnet"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            settings = yt_core.load_settings(path)
            self.assertTrue(settings["panel_magnet"])
            settings["panel_magnet"] = False
            yt_core.save_settings(path, settings)
            self.assertFalse(yt_core.load_settings(path)["panel_magnet"])


class VideoRowPartsTest(unittest.TestCase):
    def test_video_row(self):
        parts = yt_core.video_row_parts({
            "title": "長いタイトルの動画", "channel": "テストch",
            "duration": 754, "published": "3日前"})
        self.assertEqual(parts["title"], "長いタイトルの動画")
        self.assertEqual(parts["channel"], "テストch")
        self.assertEqual(parts["meta"], "3日前")
        self.assertEqual(parts["badge"], "")
        self.assertEqual(parts["duration_text"], "12:34")
        self.assertEqual(
            parts["tooltip"], "長いタイトルの動画\nテストch\n3日前・12:34")

    def test_shorts_and_live_badges(self):
        shorts = yt_core.video_row_parts({
            "title": "短い", "duration": 45, "is_shorts": True})
        self.assertEqual(shorts["badge"], "Shorts")
        self.assertEqual(shorts["duration_text"], "0:45")
        live = yt_core.video_row_parts({
            "title": "配信", "channel": "ch", "is_live": True})
        self.assertEqual(live["badge"], "ライブ")
        self.assertEqual(live["duration_text"], "")

    def test_history_extra_goes_to_meta(self):
        parts = yt_core.video_row_parts(
            {"title": "動画", "channel": "ch", "duration": 600,
             "published": "2026-12-26"}, extra="3:20から")
        self.assertTrue(parts["meta"].endswith("3:20から"))

    def test_music_song_and_album(self):
        song = yt_core.video_row_parts({
            "title": "テスト曲", "kind": "song", "artist": "テスト歌手",
            "album": "テストアルバム", "duration": 225, "explicit": True})
        self.assertEqual(song["channel"], "テスト歌手")
        self.assertEqual(song["meta"], "テストアルバム・E")
        self.assertEqual(song["badge"], "")
        self.assertEqual(song["duration_text"], "3:45")
        album = yt_core.video_row_parts({
            "title": "名盤", "kind": "album",
            "subtitle": "アルバム • テスト歌手 • 2020"})
        self.assertEqual(album["badge"], "アルバム")
        self.assertEqual(album["channel"], "アルバム • テスト歌手 • 2020")
        self.assertEqual(album["duration_text"], "")

    def test_empty_entry(self):
        parts = yt_core.video_row_parts({})
        self.assertEqual(parts["title"], "(無題)")
        self.assertEqual(parts["channel"], "")
        self.assertEqual(parts["meta"], "")
        self.assertEqual(parts["tooltip"], "(無題)")

    def test_now_playing(self):
        entry = {"id": "dQw4w9WgXcQ"}
        self.assertTrue(yt_core.is_now_playing_entry(entry, "dQw4w9WgXcQ"))
        self.assertFalse(yt_core.is_now_playing_entry(entry, "aaaaaaaaaaa"))
        self.assertFalse(yt_core.is_now_playing_entry(entry, None))
        # Musicの曲はvideo_id、アルバム（browse_id）は再生中にならない
        song = {"id": "dQw4w9WgXcQ", "video_id": "dQw4w9WgXcQ",
                "kind": "song"}
        self.assertTrue(yt_core.is_now_playing_entry(song, "dQw4w9WgXcQ"))
        album = {"id": "MPREb_album1", "browse_id": "MPREb_album1",
                 "kind": "album"}
        self.assertFalse(
            yt_core.is_now_playing_entry(album, "MPREb_album1"))

    def test_row_height(self):
        # 通常フォントではサムネイル63＋余白12＝75px（nicoの82pxより詰める）
        self.assertEqual(yt_core.video_row_height(16, 14, 13), 75)
        # フォントが大きければ文字側に合わせて伸びる
        self.assertGreater(yt_core.video_row_height(24, 20, 18), 75)


class DownloadTest(unittest.TestCase):
    """⬇ 保存ボタン（nico-player式）の純関数。"""

    def test_target_url_prefers_edited_url_box(self):
        # URL枠を編集した直後は貼った動画を保存する
        self.assertEqual(
            yt_core.download_target_url(
                "https://youtu.be/dQw4w9WgXcQ", True,
                current_entry={"id": "aaaaaaaaaaa"}),
            "https://youtu.be/dQw4w9WgXcQ")

    def test_target_url_uses_current_when_box_stale(self):
        # 一覧から再生中は、URL枠の古いURLではなく再生中動画が対象
        self.assertEqual(
            yt_core.download_target_url(
                "https://www.youtube.com/watch?v=bbbbbbbbbbb", False,
                current_entry={"id": "aaaaaaaaaaa"}),
            "https://www.youtube.com/watch?v=aaaaaaaaaaa")
        # current_info のIDが entry より優先
        self.assertEqual(
            yt_core.download_target_url(
                "", False, current_entry={"id": "aaaaaaaaaaa"},
                current_info={"id": "ccccccccccc"}),
            "https://www.youtube.com/watch?v=ccccccccccc")

    def test_target_url_rejects_playlist_and_empty(self):
        self.assertIsNone(yt_core.download_target_url(
            "https://www.youtube.com/playlist?list=PLxxxxxxxx",
            True))
        self.assertIsNone(yt_core.download_target_url("", False))
        self.assertIsNone(yt_core.download_target_url(
            "https://www.youtube.com/@somechannel", True))

    def test_format_selector_merge_uses_quality_cap(self):
        sel = yt_core.download_format_selector(1080, "vp9", merge=True)
        self.assertIn("bv[height<=1080][vcodec^=vp]", sel)
        self.assertIn("+ba[acodec^=opus]", sel)
        self.assertIn("bv[height<=1080]+ba", sel)
        self.assertTrue(sel.endswith("b[height<=1080]"))
        # 上限を超える選択肢は含まない
        self.assertNotIn("height<=2160", sel)
        sel720 = yt_core.download_format_selector(720, "avc", merge=True)
        self.assertIn("bv[height<=720][vcodec^=avc]", sel720)
        self.assertIn("+ba[acodec^=mp4a]", sel720)

    def test_format_selector_no_merge_is_combined_only(self):
        sel = yt_core.download_format_selector(1080, "vp9", merge=False)
        self.assertEqual(sel, "b[height<=1080][ext=mp4]/b[height<=1080]")
        self.assertNotIn("+", sel)

    def test_format_selector_bad_cap_and_codec_fall_back(self):
        sel = yt_core.download_format_selector("x", "unknown", merge=True)
        self.assertIn("height<=1080", sel)
        self.assertIn("vcodec^=vp", sel)
        self.assertEqual(yt_core.normalize_quality_cap(0), 1080)
        self.assertEqual(yt_core.normalize_quality_cap(None), 1080)
        self.assertEqual(yt_core.normalize_quality_cap("720"), 720)

    def test_merge_output_format_by_codec(self):
        self.assertEqual(yt_core.download_merge_output_format("avc"), "mp4")
        self.assertEqual(yt_core.download_merge_output_format("vp9"), "mkv")
        self.assertEqual(yt_core.download_merge_output_format("av1"), "mkv")
        self.assertEqual(yt_core.download_merge_output_format("?"), "mkv")

    def test_select_combined_format_within_cap(self):
        info = {"formats": [
            {"format_id": "18", "vcodec": "avc1", "acodec": "mp4a",
             "height": 360, "ext": "mp4", "tbr": 500, "url": "u18"},
            {"format_id": "22", "vcodec": "avc1", "acodec": "mp4a",
             "height": 720, "ext": "mp4", "tbr": 1500, "url": "u22"},
            {"format_id": "137", "vcodec": "avc1", "acodec": "none",
             "height": 1080, "ext": "mp4", "tbr": 4000, "url": "u137"},
        ]}
        self.assertEqual(
            yt_core.select_combined_format(info, 1080)["format_id"], "22")
        self.assertEqual(
            yt_core.select_combined_format(info, 360)["format_id"], "18")
        self.assertIsNone(yt_core.select_combined_format(info, 144))
        self.assertIsNone(yt_core.select_combined_format({}, 1080))
        self.assertIsNone(yt_core.select_combined_format(None, 1080))

    def test_progress_percent_two_stage(self):
        video = {"status": "downloading", "downloaded_bytes": 50,
                 "total_bytes": 100,
                 "info_dict": {"vcodec": "vp9", "acodec": "none"}}
        self.assertEqual(yt_core.download_progress_percent(video), 42)
        audio = {"status": "downloading", "downloaded_bytes": 50,
                 "total_bytes": 100,
                 "info_dict": {"vcodec": "none", "acodec": "opus"}}
        self.assertEqual(yt_core.download_progress_percent(audio), 92)
        combined = {"status": "downloading", "downloaded_bytes": 50,
                    "total_bytes": 100,
                    "info_dict": {"vcodec": "avc1", "acodec": "mp4a"}}
        self.assertEqual(yt_core.download_progress_percent(combined), 49)

    def test_progress_percent_monotonic_and_fragments(self):
        # 表示は逆行しない
        d = {"status": "downloading", "downloaded_bytes": 10,
             "total_bytes": 100,
             "info_dict": {"vcodec": "none", "acodec": "opus"}}
        self.assertEqual(yt_core.download_progress_percent(d, 95), 95)
        # フラグメント数からも割合を作る（HLS等）
        frag = {"status": "downloading", "fragment_index": 3,
                "fragment_count": 4,
                "info_dict": {"vcodec": "vp9", "acodec": "none"}}
        self.assertEqual(yt_core.download_progress_percent(frag), 63)
        self.assertIsNone(yt_core.download_progress_percent(
            {"status": "finished"}))
        self.assertIsNone(yt_core.download_progress_percent(
            {"status": "downloading", "info_dict": {}}))
        self.assertIsNone(yt_core.download_progress_percent(None))

    def test_ffmpeg_missing_message_has_procedure(self):
        msg = yt_core.ffmpeg_missing_message(1080)
        self.assertIn("1080p", msg)
        self.assertIn("py -m pip install imageio-ffmpeg", msg)
        self.assertIn("ffmpeg.exe", msg)
        self.assertIn("360p", msg)

    def test_download_failure_text(self):
        text = yt_core.download_failure_text(
            "ffmpeg is not installed", 720)
        self.assertIn("保存に失敗しました", text)
        self.assertIn("720p", text)
        self.assertIn("imageio-ffmpeg", text)
        # 手順込みの文は二重に付けない
        already = yt_core.ffmpeg_missing_message(720)
        self.assertEqual(
            yt_core.download_failure_text(already, 720).count("取得手順"),
            1)
        self.assertEqual(
            yt_core.download_failure_text("HTTP 403", 720),
            "保存に失敗しました: HTTP 403")

    def test_saved_file_from_info(self):
        info = {"requested_downloads": [
            {"filepath": "/dl/a.part"}, {"filepath": "/dl/a.mkv"}]}
        exists = {"/dl/a.part", "/dl/a.mkv"}.__contains__
        self.assertEqual(
            yt_core.saved_file_from_info(info, exists=exists), "/dl/a.mkv")
        self.assertEqual(yt_core.saved_file_from_info(
            {"filepath": "/dl/b.mp4"}, exists=lambda p: True), "/dl/b.mp4")
        self.assertEqual(yt_core.saved_file_from_info(
            {}, exists=lambda p: True), "")
        self.assertEqual(yt_core.saved_file_from_info(
            None, exists=lambda p: True), "")


class ReleasePackagingTest(unittest.TestCase):
    """exe化・リリース形（frozen時の基準フォルダ・同梱物・zip検査）。"""

    def test_version_no_stage_suffix(self):
        self.assertNotIn("段階", yt_core.APP_NAME)
        self.assertNotIn("stage", yt_core.APP_VERSION)

    def test_app_base_dir_source_and_frozen(self):
        src = os.path.join("app", "youtube_player.py")
        self.assertEqual(
            yt_core.app_base_dir("python.exe", src, False),
            os.path.dirname(os.path.abspath(src)))
        exe = os.path.join("dist", "yt_player", "yt_player.exe")
        inner = os.path.join("dist", "yt_player", "_internal",
                             "youtube_player.py")
        # frozen では _internal の中ではなく exe と同じフォルダ
        self.assertEqual(
            yt_core.app_base_dir(exe, inner, True),
            os.path.dirname(os.path.abspath(exe)))

    def test_app_icon_candidates_order_and_dedupe(self):
        base = os.path.join("dist", "yt_player")
        inner = os.path.join(base, "_internal")
        cands = yt_core.app_icon_candidates(
            base, script_dir=inner, meipass=inner)
        # exe の隣（軽量更新でも届く）→ _MEIPASS / _internal の順、
        # 同じ場所は重複しない
        self.assertEqual(cands, [
            os.path.join(base, "assets", "app_icon.png"),
            os.path.join(inner, "assets", "app_icon.png"),
        ])
        # ソース実行では base と script_dir が同じで1件だけ
        src = os.path.join("app")
        self.assertEqual(
            yt_core.app_icon_candidates(src, script_dir=src),
            [os.path.join(src, "assets", "app_icon.png")])
        self.assertEqual(yt_core.app_icon_candidates(""), [])

    def test_app_icon_files_exist_and_spec_uses_them(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        for name in ("app_icon.ico", "app_icon.png"):
            path = os.path.join(root, "assets", name)
            self.assertTrue(os.path.isfile(path), path)
            self.assertGreater(os.path.getsize(path), 0, path)
        with open(os.path.join(root, "yt_player.spec"),
                  encoding="utf-8") as f:
            spec = f.read()
        # exe リソース（.ico）とウィンドウ用 datas（.png）の両方。
        # 欠けたら既定アイコンで黙って出荷せず止める形になっていること
        self.assertIn("app_icon.ico", spec)
        self.assertIn('datas.append((_icon_png, "assets"))', spec)
        self.assertIn("icon=icon", spec)
        self.assertIn("app icon not found or empty", spec)
        with open(os.path.join(root, "youtube_player.py"),
                  encoding="utf-8") as f:
            player = f.read()
        self.assertIn("app.setWindowIcon(icon)", player)
        self.assertIn("window.setWindowIcon(icon)", player)

    def test_bundled_deno_path(self):
        base = os.path.join("dist", "yt_player")
        root_deno = os.path.join(base, "deno.exe")
        self.assertEqual(
            yt_core.bundled_deno_path(
                base, exists=lambda p: p == root_deno),
            root_deno)
        self.assertIsNone(
            yt_core.bundled_deno_path(base, exists=lambda p: False))

    def test_login_helper_command_source_and_frozen(self):
        cmd = yt_core.login_helper_command(
            "python.exe", False, "login_helper.py", "login",
            "data/profile", "data/cookies.txt", result_path="r.txt")
        self.assertEqual(cmd[:2], ["python.exe", "login_helper.py"])
        self.assertIn("--result-file", cmd)
        cmd = yt_core.login_helper_command(
            "yt_player.exe", True, "login_helper.py", "check",
            "data/profile", "data/cookies.txt")
        # exe版は同じ exe の --login-helper 再起動（別 exe を増やさない）
        self.assertEqual(cmd[:2], ["yt_player.exe", "--login-helper"])
        self.assertNotIn("login_helper.py", cmd)
        self.assertNotIn("--result-file", cmd)

    def test_login_helper_result_message_keeps_stderr_on_failure(self):
        # 子が例外で落ちた場合、理由は stderr にしか無いので捨てない
        msg = yt_core.login_helper_result_message(
            "", "RuntimeError: Failed to resolve "
            "Python.Runtime.Loader.Initialize", "", 2)
        self.assertIn("Python.Runtime", msg)
        # 結果ファイルの文言と stderr の両方を残す
        msg = yt_core.login_helper_result_message(
            "", "traceback line", "WebView2の起動に失敗しました", 2)
        self.assertIn("WebView2の起動に失敗しました", msg)
        self.assertIn("traceback line", msg)
        # 成功時は stderr を付けない
        msg = yt_core.login_helper_result_message(
            "ok", "warning", "", 0)
        self.assertEqual(msg, "ok")
        # 何も無い失敗でも終了コードは出す
        msg = yt_core.login_helper_result_message("", "", "", 1)
        self.assertIn("終了コード 1", msg)

    def test_unblock_dotnet_assemblies_strips_zone_identifier(self):
        import importlib.util
        import tempfile
        path = os.path.join(os.path.dirname(__file__), "..",
                            "login_helper.py")
        spec = importlib.util.spec_from_file_location(
            "login_helper", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        removed = []

        def fake_remove(p):
            if "Python.Runtime.dll" in p:
                removed.append(p)
            else:
                raise OSError("no ADS")

        with tempfile.TemporaryDirectory() as tmp:
            runtime = os.path.join(tmp, "pythonnet", "runtime")
            os.makedirs(runtime)
            for name in ("Python.Runtime.dll", "other.dll",
                         "notes.txt"):
                with open(os.path.join(runtime, name), "w") as f:
                    f.write("x")
            count = module.unblock_dotnet_assemblies(
                [runtime, os.path.join(tmp, "missing")],
                remover=fake_remove)
        self.assertEqual(count, 1)
        self.assertTrue(removed[0].endswith(
            "Python.Runtime.dll:Zone.Identifier"))
        # 起動失敗の案内は Python.Runtime 系でブロック解除を案内する
        hint = module._startup_error_hint(
            RuntimeError("Failed to resolve "
                         "Python.Runtime.Loader.Initialize"))
        self.assertIn("ブロックの解除", hint)

    def test_exe_config_allows_remote_sources(self):
        # ダウンロードzip展開時の MOTW で .NET 部品が読めなくなる
        # 対策。exe の隣に置く config に loadFromRemoteSources が要る。
        path = os.path.join(os.path.dirname(__file__), "..",
                            "yt_player.exe.config")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("loadFromRemoteSources", text)
        self.assertIn('enabled="true"', text)

    def test_sabr_deno_env_only_with_bundled_cache(self):
        relay = os.path.join("app", "tools", "sabr-relay")
        self.assertIsNone(yt_core.sabr_deno_env(
            relay, environ={}, exists=lambda p: False))
        env = yt_core.sabr_deno_env(
            relay, environ={"PATH": "x"}, exists=lambda p: True)
        self.assertEqual(env["PATH"], "x")
        self.assertEqual(
            env["DENO_DIR"], os.path.join(relay, "deno-cache"))

    def test_build_sabr_command_has_explicit_config(self):
        relay = os.path.join("tools", "sabr-relay")
        cmd = yt_core.build_sabr_command(
            "deno", relay, "abcdefghijk", "data/cookies.txt")
        self.assertIn(
            "--config=" + os.path.join(relay, "deno.json"), cmd)
        self.assertIn("--node-modules-dir=none", cmd)

    def _load_build_release(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..",
                            "tools", "build_release.py")
        spec = importlib.util.spec_from_file_location(
            "build_release", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_verify_zip_names_full_and_update(self):
        build_release = self._load_build_release()
        full = list(build_release.FULL_REQUIRED) + [
            "yt_player/_internal/PySide6/Qt6Core.dll",
            "yt_player/tools/sabr-relay/deno-cache/deps/x",
            # _internal / deno-cache の中の同名フォルダは個人データではない
            "yt_player/_internal/somepkg/data/file.txt",
        ]
        self.assertTrue(build_release.verify_zip_names(full, "full"))
        update = list(build_release.UPDATE_REQUIRED)
        self.assertTrue(build_release.verify_zip_names(update, "update"))
        # ログイン画面が開けなくなるため exe.config は両zip必須
        self.assertIn("yt_player/yt_player.exe.config",
                      build_release.FULL_REQUIRED)
        self.assertIn("yt_player/yt_player.exe.config",
                      build_release.UPDATE_REQUIRED)
        # ウィンドウ／タスクバー用アイコンも両zip必須
        # （軽量更新で _internal を再利用しても届くよう exe の隣に置く）
        self.assertIn("yt_player/assets/app_icon.png",
                      build_release.FULL_REQUIRED)
        self.assertIn("yt_player/assets/app_icon.png",
                      build_release.UPDATE_REQUIRED)
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                [n for n in update
                 if not n.endswith("assets/app_icon.png")], "update")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                [n for n in full
                 if not n.endswith("assets/app_icon.png")], "full")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                [n for n in full
                 if not n.endswith("yt_player.exe.config")], "full")

        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                full + ["yt_player/data/cookies.txt"], "full")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                full + ["yt_player/downloads/a.mkv"], "full")
        # 認証情報ファイルは _internal 等の中でも混入禁止
        for bad in ("yt_player/_internal/cookies.txt",
                    "yt_player/.env",
                    "yt_player/tools/.env.local",
                    "yt_player/_internal/history.json",
                    "yt_player/data2/webview2_profile/Default/Cookies"):
            with self.assertRaises(ValueError):
                build_release.verify_zip_names(full + [bad], "full")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                update + ["yt_player/installed_version.txt"], "update")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                update + ["yt_player/_internal/x.dll"], "update")
        with self.assertRaises(ValueError):
            build_release.verify_zip_names(
                update + ["yt_player/deno.exe"], "update")
        with self.assertRaises(ValueError):
            # 必須ファイル欠け（deno.exe 無しの全部入り）
            build_release.verify_zip_names(
                [n for n in full if not n.endswith("deno.exe")], "full")

    def test_check_app_icon_requires_both_files(self):
        build_release = self._load_build_release()
        with tempfile.TemporaryDirectory() as tmp:
            # 無ければ既定アイコンで出荷せず止める
            with self.assertRaises(SystemExit):
                build_release.check_app_icon(tmp)
            os.makedirs(os.path.join(tmp, "assets"))
            for name in ("app_icon.ico", "app_icon.png"):
                with open(os.path.join(tmp, "assets", name), "wb") as f:
                    f.write(b"x")
            paths = build_release.check_app_icon(tmp)
            self.assertEqual(sorted(paths),
                             ["app_icon.ico", "app_icon.png"])
            # 空ファイルも欠け扱い
            with open(os.path.join(tmp, "assets", "app_icon.png"),
                      "wb"):
                pass
            with self.assertRaises(SystemExit):
                build_release.check_app_icon(tmp)
