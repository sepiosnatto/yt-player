# サードパーティ製ソフトウェアのライセンス

YT-player 本体のライセンスは未定です（配布を始める前に決めてください）。
以下は、動かすために使っているライブラリと、配布用 zip
（`yt_player-windows-x64.zip`）に同梱されるバイナリの一覧です。
各コンポーネントのライセンス全文は、それぞれの配布物・入手元が正です。

| コンポーネント | 用途 | ライセンス | 入手元 |
| --- | --- | --- | --- |
| PySide6 / Shiboken6（Qt for Python） | UI | LGPL-3.0-only または GPL-2.0-only または GPL-3.0-only（本アプリは LGPL-3.0 で利用） | https://pypi.org/project/PySide6/ |
| python-mpv | libmpv 連携 | GPLv2+ または LGPLv2.1+ のデュアル（本アプリは LGPLv2.1+ で利用） | https://github.com/jaseg/python-mpv |
| libmpv / mpv（`libmpv-2.dll`） | 再生 | mpv 本体は GPLv2+ / LGPLv2.1+ のデュアル。Windows 向け配布ビルド（shinchiro/mpv-winbuild-cmake）は GPL コンポーネントを含む GPLv2+ | https://github.com/mpv-player/mpv ・ https://github.com/shinchiro/mpv-winbuild-cmake |
| yt-dlp（JS チャレンジ解決スクリプト yt-dlp-ejs 含む） | 動画情報取得 | Unlicense | https://github.com/yt-dlp/yt-dlp |
| bgutil-ytdlp-pot-provider（プラグイン、ソース実行時のみ） | PO Token生成連携 | GPL-3.0 | https://github.com/Brainicism/bgutil-ytdlp-pot-provider |
| pywebview / pythonnet / clr_loader | ログイン（WebView2） | BSD-3-Clause / MIT / MIT | https://github.com/r0x0r/pywebview ・ https://github.com/pythonnet/pythonnet ・ https://github.com/pythonnet/clr-loader |
| imageio-ffmpeg | ffmpeg バイナリの同梱 | BSD-2-Clause | https://github.com/imageio/imageio-ffmpeg |
| ffmpeg（imageio-ffmpeg 同梱バイナリ） | 保存時の映像・音声結合 | FFmpeg 本体のライセンス（ビルドにより LGPL / GPL） | https://ffmpeg.org/legal.html |
| Deno（`deno.exe`） | SABR中継・JS チャレンジ解決 | MIT | https://github.com/denoland/deno |
| youtubei.js 18.3.0（SABR中継の依存） | SABR 配信の受信 | MIT | https://www.npmjs.com/package/youtubei.js |
| @luanrt/googlevideo 5.2.0（SABR中継の依存） | SABR ストリーム処理 | MIT | https://jsr.io/@luanrt/googlevideo |
| Python 本体 | 実行基盤（ビルド用 3.12） | PSF-2.0 | https://www.python.org/ |

## 配布物について

- **Qt / PySide6（LGPL-3.0）**: Qt の DLL は `_internal/` 以下に独立した
  ファイルとして同梱しており、利用者が同じ ABI の DLL に差し替えられます。
- **libmpv（GPLv2+）**: `libmpv-2.dll` は exe と同じフォルダに単体ファイル
  として置いてあり、利用者が差し替え・削除できます。GitHub Actions で
  ビルドした場合は GPL / LGPL の全文が `licenses/` に同梱されます。
  対応するソースは上記 mpv のリポジトリと、ビルドスクリプトの
  リポジトリで公開されています。
- **ffmpeg**: imageio-ffmpeg が同梱するバイナリは FFmpeg 本体の
  ライセンスに従います。詳細は https://ffmpeg.org/legal.html を
  参照してください。
- **PO Token provider（bgutil-ytdlp-pot-provider、GPL-3.0）は
  同梱していません**。既定OFFで SABR中継が本命のため、exe版では
  無効です。ソース実行で `tools/fetch_pot_provider.py` により
  取得した場合のみ、そのライセンスに従って使われます。
- SABR中継の依存（youtubei.js / googlevideo とその推移的依存）は
  `tools/sabr-relay/deno-cache/` に取得済みキャッシュとして同梱されます。
  版は `tools/sabr-relay/deno.json` と `deno.lock` で固定されています。

## 注意

このプロジェクトは YouTube の非公式なサードパーティ製ツールで、
Google / YouTube とは一切関係ありません。「YouTube」等の名称・商標は
それぞれの権利者に帰属します。
