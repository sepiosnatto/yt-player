#!/usr/bin/env python3
"""SABR中継サイドカーの依存を取得する（版固定）。

サイドカー本体（tools/sabr-relay/main.ts）はリポジトリに入っている。
依存は deno.json で youtubei.js 18.3.0 / googlevideo 5.2.0 に固定
されており、このスクリプトは `deno cache` で依存をDenoのキャッシュへ
取得し、deno.lock を生成して、取得済みの目印（.deps-fetched）を置く。
目印が無い間、本体はSABR中継を使わず従来経路で再生する。

外部ライブラリの監査範囲: どちらもMITライセンス、postinstall等の
自動実行なしを確認済み。全行監査は未実施のため、版を上げる場合は
差分を確認してから deno.json の固定版を変更すること。

使い方（Windows）:
    py tools/fetch_sabr_relay.py          # 依存を取得
    py tools/fetch_sabr_relay.py --force  # 取り直し
Deno（yt-dlp[deno]同梱の Scripts\\deno.exe で可）が必要。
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
RELAY_DIR = os.path.join(BASE_DIR, "tools", "sabr-relay")
MARKER = os.path.join(RELAY_DIR, ".deps-fetched")
LOCK = os.path.join(RELAY_DIR, "deno.lock")


def find_deno() -> str | None:
    found = shutil.which("deno")
    if found:
        return found
    # yt-dlp[deno] 同梱の deno.exe は Python の Scripts に入る
    cand = os.path.join(sysconfig.get_path("scripts"),
                        "deno" + (sysconfig.get_config_var("EXE") or ""))
    return cand if os.path.exists(cand) else None


def main() -> int:
    force = "--force" in sys.argv[1:]
    if not os.path.exists(os.path.join(RELAY_DIR, "main.ts")):
        print(f"サイドカー本体が見つかりません: {RELAY_DIR}",
              file=sys.stderr)
        return 1
    if os.path.exists(MARKER) and not force:
        print("SABR中継の依存は取得済みです。"
              "取り直す場合は --force を付けてください。")
        return 0
    deno = find_deno()
    if not deno:
        print("deno が見つかりません。先に次を実行してください:\n"
              "    py -m pip install -r requirements.txt",
              file=sys.stderr)
        return 1
    # node_modules は作らずキャッシュから直接解決する形にそろえる
    # （exe版の同梱キャッシュと同じ。yt_core.build_sabr_command 参照）
    cmd = [deno, "cache", "--lock=deno.lock",
           "--node-modules-dir=none", "main.ts"]
    print("+", " ".join(cmd), flush=True)
    try:
        subprocess.run(cmd, cwd=RELAY_DIR, check=True)
    except subprocess.CalledProcessError as e:
        print(f"依存の取得に失敗しました（終了コード {e.returncode}）。",
              file=sys.stderr)
        return 1
    with open(MARKER, "w", encoding="utf-8") as f:
        f.write("youtubei.js 18.3.0 / googlevideo 5.2.0\n")
    print("SABR中継の依存を取得しました。"
          "ログイン済みであれば次回再生から有効になります。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
