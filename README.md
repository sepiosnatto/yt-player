# YT-player 段階2試作（ログイン連携）

nico-player風に、公式サイトの余分な要素を削ってYouTubeを見るための
Windows向け簡易再生ツールの段階2試作です。
設計の全体像は `../design-memo.md` を参照してください。

## 起動手順（Windows）

素の `python` はInkscape同梱のPythonを指してしまう環境があるため、
`py` ランチャーで呼んでください。

1. 依存パッケージを入れる（段階1から更新した場合も再実行。
   ログイン用の pywebview が増えています）

   ```
   py -m pip install -r requirements.txt
   ```

2. `libmpv-2.dll` を取得する（nico-playerと同じ作法で、
   DLL自体はリポジトリに入れていません）

   ```
   py tools/fetch_libmpv.py
   ```

   shinchiro/mpv-winbuild-cmake の最新リリースから取得して
   `youtube_player.py` と同じフォルダへ置きます。展開に7-Zipが
   必要です。nico-playerで使っているDLLをコピーしても構いません。
   無い場合は起動時に案内が出ます。

3. 起動する

   ```
   py youtube_player.py
   ```

## ログイン手順

1. マイページ最上部の「ログイン」（または設定の「ログイン切り替え」）を押す
2. 別ウィンドウで公式YouTubeが開くので、右上の「ログイン」から
   普段どおりログインする
3. youtube.comへ戻ると自動で閉じ、マイページにアカウント名と
   Premium表示が出て、ホームのおすすめが読めるようになる

仕組み: ログインは別プロセスの `login_helper.py`
（pywebview／WindowsではWebView2）で行います。専用プロファイル
`data/webview2_profile/` にログイン状態が残り、取得したCookieを
`data/cookies.txt`（yt-dlp用Netscape形式）に保存して、yt-dlpと
InnerTube（おすすめ・登録・高評価など）の両方に使います。
起動時にはプロファイルからCookieを再取得して更新します
（小さい確認ウィンドウが一瞬開いて自動で閉じます）。

注意:

- `data/cookies.txt` と `data/webview2_profile/` はログイン状態
  そのものです。他人へ渡したり、Gitへ入れたりしないでください。
- 連携解除はマイページの「連携解除（Cookieを削除）」から。
  プロファイルごと消したい場合は設定の
  「ログイン用プロファイルも削除する」を使ってください。
- Cookieの期限が切れると「期限が切れました。再ログインしてください」
  と表示されます。「再ログイン」から入り直してください。
  未ログインでも検索・再生・手元登録チャンネルの新着は使えます。
- ブランドアカウント（1つのGoogleアカウントで複数チャンネル）の
  選択画面は未実装です。既定のチャンネルで連携されます。

## 段階2でできること

- ログイン連携（上記）。起動時タブはログイン済みならホーム、
  未ログイン／期限切れならマイページ
- ホーム: おすすめ／Shortsのおすすめを内部切り替えで表示
  （混ぜません。ログイン時のみ）
- 詳細タブ: チャンネル登録／解除、高評価／取り消し、
  あとで見る、再生リストに追加（ログイン時のみ。
  未ログインで押すと連携案内が出ます）
- 動画一覧の右クリック: あとで見るに追加／削除、再生リストに追加
- マイページ
  - 最上部にアカウント名・Premium表示・連携状態・期限切れ表示
  - 履歴: 視聴履歴と続きから再生（手元保存、`data/history.json`）
  - リスト: あとで見る／高評価した動画／自分の再生リストと中身
  - 登録: 公式の登録チャンネル新着（ログイン時）。
    手元登録チャンネル＋RSS新着も従来どおり使えます
- Premium判定と広告待ち対策
  - アカウント情報からPremiumを推定し、非Premiumのときだけ
    広告待ち回避（use_ad_playback_context）を有効にします。
    Premium時は付けるとPremium画質（1080p enhanced bitrate）が
    消えるため付けません。判定が外れる場合は設定→再生の
    「Premium判定」で上書きできます
  - Premium形式が取得できた場合は同解像度で優先して再生します
- 再生履歴の報告: ログイン時は再生開始をYouTube側へ報告します
  （player応答の再生統計URLが取れた場合のみ。取れない動画では
  報告せず、再生自体は通常どおり行われます）

## 段階1から引き継いだもの

- 左に再生画面（libmpv埋め込み）、右にホーム／詳細／検索／マイページ
- 右パネル最上段の「分離」でパネルを別ウィンドウへ引っ越し／戻す
- URL欄は動画の幅に合わせた配置（nico-playerと同じ）
- URL貼り付け再生（通常動画・Shorts・ライブ）
  - 画質上限1080p既定、VP9優先・H.264フォールバック（設定で変更可）
  - Shortsは自動ループ（設定でオフ可）
- キーワード検索（InnerTube直接取得で先頭30件程度）
  - 検索結果の頭に「Shortsを含める」チェックボックス（既定オフ）
- 詳細タブ: タイトル、チャンネル名、説明（折りたたみ）、チャプター
- 字幕バー `[言語選択▼][CC][現在の字幕][一覧]`
  - 取れない字幕トラックは次の候補へ自動で落とします
- 再生操作: 再生/一時停止（スペースキー可）、シークバー
  （総時間は最初から全体表示）、音量、再生速度、全画面（Escで戻る）
- 設定画面: 基本／再生／字幕・歌詞／アプリ情報

## まだできないこと（段階3で実装予定）

- Musicモード、歌詞スクロール（「Music」ボタンは案内のみ）
- 字幕一覧モード（字幕バーの「一覧」は案内のみ）
- ライブチャット表示・投稿、SponsorBlock
- コメント表示
- サムネイル表示（一覧はテキストのみ）
- ハンドル（@名前）からのチャンネル登録（チャンネルIDかURLで登録）
- 再生リストの新規作成・削除、ブランドアカウント選択

## 既知の制限・注意

- InnerTube（公式内部API）を使っているため、YouTube側の変更で
  おすすめ・リスト・書き込み系が急に動かなくなる可能性があります。
  その場合はエラーメッセージが出ます（握りつぶしません）。
- 検索結果のShorts判定は、URLと寸法・長さからの推定です。
- 字幕の自動翻訳（日本語訳トラック）はYouTube側の制限で
  取得できない場合があります。その場合は原語字幕を表示します。
- 一部動画ではPO Token等の制約で取得に失敗する場合があります。
  その際は `py -m pip install -U yt-dlp` で更新してみてください。
- 履歴・設定・登録チャンネル・Cookieは `data/` フォルダに
  保存されます。

## テスト

GUI不要部分（Shorts判定、RSSパース、履歴・設定、字幕パース、
フォーマット選択、Cookie・SAPISIDHASH、InnerTube応答パース等）の
単体テスト:

```
py -m unittest discover -s tests -v
```

## 映像プロトコル（既定は音声に自動で揃える）

既定では、映像と音声のプロトコルが揃うように映像を自動で選びます。

- 音声候補に m3u8（HLS）がある場合: 映像も m3u8 を優先
- 音声候補が https（DASH）のみの場合: 映像も https を優先
  （例: `614 m3u8_native` ではなく `248 https` / `251 https opus` に揃う）
- 優先したプロトコルの映像が無い場合は、もう一方のプロトコルにフォールバックします。

手動で固定したいとき（切り分け用）は、PowerShell で
環境変数付きで起動してください。

```
$env:YT_PLAYER_VIDEO_PROTO="https"; py -3.12 youtube_player.py
$env:YT_PLAYER_VIDEO_PROTO="m3u8"; py -3.12 youtube_player.py
```

- `YT_PLAYER_VIDEO_PROTO=https`: 音声に m3u8 があっても https 映像を優先
- `YT_PLAYER_VIDEO_PROTO=m3u8`: 音声が https のみでも m3u8 映像を優先
- `YT_PLAYER_PREFER_HTTPS_VIDEO=1` でも https 優先
- 未設定 / `auto`: 音声に合わせて自動で揃える（既定）
- 解除: `Remove-Item Env:YT_PLAYER_VIDEO_PROTO`

起動後のコンソールに `[yt-player] video proto pref:` と
`[yt-player] video candidates:`（format_id / protocol / vcodec / height の先頭8件）が
出るので、どれが選ばれたか確認できます。
`video proto pref` は既定時 `auto -> https (audio has no m3u8)` /
`auto -> m3u8`、明示指定時は `https (env YT_PLAYER_VIDEO_PROTO='https')` のように出ます。
