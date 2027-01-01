#!/usr/bin/env python3
"""bgutil PO Token生成スクリプトを取得して配置する（監査済み版に固定）。

生成スクリプトはリポジトリに入れず（node_modules込みで大きい）、
Brainicism/bgutil-ytdlp-pot-provider のタグ 2.0.2 を
tools/bgutil-ytdlp-pot-provider/ へ取得し、server/ で
deno install --allow-scripts=npm:canvas --frozen を実行する。
プラグイン本体（PyPI）は requirements.txt の
bgutil-ytdlp-pot-provider==2.0.2 と版をそろえること。

監査記録: ~/workspace/youtube-player/pot-audit/AUDIT.md
（出所・ライセンスGPL-3.0・送信先・残存リスク。更新時は再監査）

使い方（Windows）:
    py -3.12 tools/fetch_pot_provider.py          # 無ければ取得
    py -3.12 tools/fetch_pot_provider.py --force  # 取り直し
git と Deno（>=2.4.3。yt-dlp[deno]同梱の Scripts\\deno.exe で可）が必要。
canvas のインストールスクリプト実行を許可する点に注意
（--allow-scripts=npm:canvas。公式手順どおり）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(BASE_DIR, "tools", "bgutil-ytdlp-pot-provider")
SERVER = os.path.join(DEST, "server")
REPO_URL = "https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git"
TAG = "2.0.2"
# タグ2.0.2のコミット（監査時に確認。ずれていたら中止する）
PINNED_COMMIT = "26475e9d3665b972c4aeb83b4dbaafcf64b88438"


def find_deno() -> str | None:
    found = shutil.which("deno")
    if found:
        return found
    # yt-dlp[deno] 同梱の deno.exe は Python の Scripts に入る
    cand = os.path.join(sysconfig.get_path("scripts"),
                        "deno" + sysconfig.get_config_var("EXE"))
    return cand if os.path.exists(cand) else None


def ready() -> bool:
    return (os.path.exists(os.path.join(SERVER, "src", "generate_once.ts"))
            and os.path.exists(os.path.join(SERVER, "node_modules")))


def run(cmd, cwd=None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def main() -> int:
    force = "--force" in sys.argv[1:]
    if ready() and not force:
        print("PO Token生成スクリプトは既にあります。"
              "取り直す場合は --force を付けてください。")
        return 0
    if not shutil.which("git"):
        print("git が見つかりません。", file=sys.stderr)
        return 1
    deno = find_deno()
    if not deno:
        print("deno が見つかりません。requirements.txt を入れてください。",
              file=sys.stderr)
        return 1
    if os.path.exists(DEST):
        # 取り直し・取得途中の残骸。DEST配下だけを消す
        if os.path.dirname(os.path.abspath(DEST)) != os.path.join(
                BASE_DIR, "tools"):
            print(f"想定外の配置先のため中止: {DEST}", file=sys.stderr)
            return 1
        shutil.rmtree(DEST)
    run(["git", "clone", "--single-branch", "--branch", TAG,
         "--depth", "1", REPO_URL, DEST])
    head = subprocess.run(
        ["git", "-C", DEST, "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True).stdout.strip()
    if head != PINNED_COMMIT:
        print(f"コミットが監査済み版と違います: {head}\n"
              f"期待値: {PINNED_COMMIT}\n再監査するまで使わないでください。",
              file=sys.stderr)
        return 1
    run([deno, "install", "--allow-scripts=npm:canvas", "--frozen"],
        cwd=SERVER)
    if not ready():
        print("取得後の確認に失敗しました（generate_once.ts / "
              "node_modules がありません）。", file=sys.stderr)
        return 1
    print("完了。設定の「PO Token providerを使う」がONなら、"
          "次回再生から mweb + PO Token 経路になります。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
