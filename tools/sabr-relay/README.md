# YT-player SABR中継サイドカー

yt-dlp取得URLの帯域制限（直接URL経路で約13.7KB/sまで絞られた実測）を
避けるため、公式プレーヤーのSABR配信を youtubei.js + googlevideo で
直接受け、localhost HTTPで映像・音声を中継するDeno/TypeScript製
サイドカー。YT-player本体（Python）から子プロセスとして起動し、
mpvへ `http://127.0.0.1:<port>/video` と `/audio` を渡す想定。

試作v6（`~/workspace/proactivity/sabr-spike-v6-20270101/`）で実機確定
した事実を前提にしている:

- **WEBクライアント＋Cookieで成功**: 119.9Mbps、h264/mp4 1080p
  itag 137 + aac itag 140、約60秒で止まる壁なし
- ANDROID_VR＋CookieはHTTP 400
- Cookieなしは LOGIN_REQUIRED（ボット確認）

そのためクライアントはWEB固定、Cookieは必須。

## 使い方

Denoが必要（yt-dlp[deno]同梱のdeno.exeでも可）。このフォルダで:

```powershell
deno run --allow-net --allow-read=data\cookies.txt main.ts `
  --video-id <動画ID> --cookies data\cookies.txt `
  --height 1080 --start 0 --port 0
```

| 引数 | 必須 | 既定 | 意味 |
|---|---|---|---|
| `--video-id <id>` | ○ | — | 動画ID |
| `--cookies <path>` | ○ | — | Netscape形式cookies.txtのパス |
| `--height <px>` | | 1080 | 映像の高さ上限 |
| `--start <秒>` | | 0 | 開始位置（秒、小数可） |
| `--port <n>` | | 0 | 中継HTTPのポート。0=自動割当 |

権限は `--allow-net` と、Cookieファイルだけへの
`--allow-read=<path>` で足りる。初回実行時はnpm/JSRから依存を取得
するためネットワークが要る。

### stdoutの約束

イベントはJSON 1行でstdoutへ出る。その他のログは
`[sabr-relay]` プレフィックス付きで同じくstdoutへ出る
（stderrは使わない）。

- 成功時（映像・音声とも最初のチャンク到達を確認してからHTTP
  サーバーを開始し、その時点で1回だけ）:

  ```json
  {"event":"ready","port":51234,"videoItag":137,"audioItag":140,"height":1080,"start":0}
  ```

  `height` は選択された映像形式の高さ（取れなければ `--height` の値）、
  `start` は `--start` の秒数そのまま。

- 失敗時: `{"event":"error","message":"..."}` を出して exit 1。
  LOGIN_REQUIRED / 400等はリトライせず即座にこの形で終わる。

親プロセスは `ready` 行を読んでポートを知り、mpvへ渡す:

```powershell
mpv http://127.0.0.1:<port>/video --audio-file=http://127.0.0.1:<port>/audio
```

### 中継の仕様

- 待ち受けは `127.0.0.1` のみ。`/video` と `/audio` 以外は404。
- content-typeは選択形式のmimeType（コーデック指定含む）。
- 各ストリームは**1回だけ**消費できる（SABRセッションが1本のため）。
  同じパスへの2回目のリクエストは409を返す。mpvが再接続する形の
  再生はできないので、失敗時はサイドカーごと再起動する。
- シークは `--start` を変えてサイドカーを作り直す形。再起動のたびに
  player取得が1回走るので、短時間に何度も叩くとボット確認
  （LOGIN_REQUIRED）を招くおそれがある。連続シークでの再起動頻度は
  本体側で抑えること。
- 終了は親プロセスがサイドカーを終了させる（自分では終了しない）。
- バックプレッシャー: googlevideo 5.2.0のSabrStreamは、ロック
  されたトラックのキューが上限（high-water mark）に達すると
  ネットワーク読み取りを止めてdrainを待つ（`waitForDrain`）。
  本サイドカーは最初のチャンク確認と中継ラッパーで両トラックを
  最初からロックし、上限を映像16MiB・音声2MiBに明示固定する。
  中継ラッパーのキューも1MiB/トラック上限で、チャンクは
  256KiB以下に割って渡す。したがってmpvの消費が遅い・止まって
  いる場合でも、サイドカー内の滞留は概ね上限合計＋処理中の
  セグメント分に収まる（mpv自身のキャッシュは別）。
  30秒ごとに `relay stats: video served=… held=…` を出し、
  held（googlevideoから読んだがmpvへ渡していない分）で
  滞留を見られる。
- 形式試行は h264/mp4（上限画質）+aac → vp9/webm（上限画質）+opus →
  h264 720p → vp9 720p の順（上限が720以下なら720p試行は省略）。
  player取得は最初の1回だけを全試行で使い回し、サーバーから
  リロード要求があったときだけ再取得する。

## 依存とライセンス

バージョンは `deno.json` のimport mapで固定している。更新時は
差分を確認してから上げること。

| 依存 | 版 | ライセンス | 備考 |
|---|---|---|---|
| youtubei.js（npm） | 18.3.0 | MIT | 依存は fflate / meriyah / @bufbuild/protobuf |
| @luanrt/googlevideo（JSR） | 5.2.0 | MIT | 依存は @bufbuild/protobuf のみ |

- どちらも `postinstall` スクリプトは無い（installスクリプトは
  ビルド用の `prepare` のみであることをpackage.jsonで確認済み）。
- ただし中身の**全行監査は未実施**。初回実行時にnpm/JSRから取得する
  形はサプライチェーン依存になるため、本体へ同梱する段階では
  ロックファイル＋同梱（vendoring）し、更新時に差分確認するのが
  安全。

## Cookieの扱い

- Netscape形式cookies.txtを読み、**youtube.com分のエントリだけ**を
  名前で重複排除して youtubei.js の `SessionOptions.cookie` に渡す。
  google.com分を混ぜると同名Cookie（SID/SAPISID等）が重複し、
  SAPISIDHASH生成が壊れてHTTP 400になる（試作v5→v6で確認）。
- Cookieの値はログ・エラー文のどこにも出さない（件数とSAPISIDの
  有無だけ表示）。署名付きURLやトークンも出さず、エラー本文中の
  URLは `<url>` に伏せる。
- cookies.txtはログインセッションそのものなので、認証情報として
  扱うこと（共有・コミットしない）。Denoの読み取り権限も
  `--allow-read=<そのファイル>` に絞る。

## 既知の未確認点

- **vp9/webm経路は未確認**。実機ではh264/mp4が最初に成功したため、
  vp9+opusの試行（上限画質・720pとも）はまだ一度も通っていない。
- **開始位置は `startTimeMs`**（`SabrPlaybackOptions` の正式フィールド、
  googlevideo 5.2.0）。当初 `startAtMs` と誤記して無視され、映像・音声は
  先頭から始まるのに表示だけシーク位置になる不具合が実機で出た
  （2027-01-01）。現在は先頭セグメントの実時刻を `actualStart` として
  readyイベントへ載せ、要求位置と30秒超ずれたらエラーにして本体が
  従来経路へフォールバックする。修正後の実機確認は未了。
- **メモリ滞留**。googlevideo側に上限付きキュー＋drain待ちが
  あることをソースで確認し、上限を明示固定した（上記
  バックプレッシャー）。実機の長尺再生で `relay stats` の
  heldとプロセスメモリが頭打ちになるかは未確認。mpv側は
  demuxerキャッシュ上限500MiB・先読み120秒設定のため、
  全体のメモリはそちらが支配的になりうる。
- ライブ配信は対象外（heartbeat等が絡み複雑）。VOD/Shorts専用とし、
  ライブは従来のyt-dlp/HLS経路を使う。
- Premium形式・年齢制限等、ログイン状態に依存する形式の可否は
  未確認。失敗時は本体側でyt-dlp経路へフォールバックする想定。
