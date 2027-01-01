#!/usr/bin/env python3
"""libmpv-2.dll を取得して配置する（nico-player と同じ取得元・同じ作法）。

DLL はリポジトリに入れず（152MB級で GitHub の上限を超える）、
shinchiro/mpv-winbuild-cmake の最新リリースから
mpv-dev-x86_64-*.7z を落として展開し、libmpv-2.dll を
youtube_player.py と同じフォルダへ置く。

使い方（Windows）:
    py tools/fetch_libmpv.py          # 無ければ取得
    py tools/fetch_libmpv.py --force  # 最新へ更新
展開には 7-Zip（7z.exe）が必要。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DLL_PATH = os.path.join(BASE_DIR, "libmpv-2.dll")
API_URL = ("https://api.github.com/repos/shinchiro/mpv-winbuild-cmake"
           "/releases/latest")
# x86_64 の通常ビルド（v3 = AVX2 必須版は避ける）
ASSET_RE = re.compile(r"^mpv-dev-x86_64-[0-9]{8}-git-[0-9a-f]+\.7z$")


def find_7z() -> str | None:
    found = shutil.which("7z")
    if found:
        return found
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            cand = os.path.join(base, "7-Zip", "7z.exe")
            if os.path.exists(cand):
                return cand
    return None


def main() -> int:
    force = "--force" in sys.argv[1:]
    if os.path.exists(DLL_PATH) and not force:
        size_mb = os.path.getsize(DLL_PATH) / 1048576
        print(f"libmpv-2.dll は既にあります（{size_mb:.1f} MB）。"
              "更新する場合は --force を付けてください。")
        return 0

    seven_zip = find_7z()
    if not seven_zip:
        print("7z.exe が見つかりません。7-Zip をインストールしてください。",
              file=sys.stderr)
        return 1

    req = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "yt-player-fetch-libmpv",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.loads(resp.read().decode("utf-8"))
    print(f"mpv-winbuild release: {release.get('tag_name')}")
    asset = next((a for a in release.get("assets") or []
                  if ASSET_RE.match(a.get("name") or "")), None)
    if not asset:
        print("mpv-dev-x86_64-*.7z がリリースに見つかりませんでした。",
              file=sys.stderr)
        return 1
    print(f"asset: {asset['name']}")

    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, asset["name"])
        req = urllib.request.Request(
            asset["browser_download_url"],
            headers={"User-Agent": "yt-player-fetch-libmpv"})
        with urllib.request.urlopen(req, timeout=300) as resp, \
                open(archive, "wb") as f:
            shutil.copyfileobj(resp, f)
        print(f"downloaded: {os.path.getsize(archive) / 1048576:.1f} MB")

        out_dir = os.path.join(tmp, "mpv")
        subprocess.run([seven_zip, "x", archive, f"-o{out_dir}", "-y"],
                       check=True, stdout=subprocess.DEVNULL)
        dll = None
        for root, _dirs, files in os.walk(out_dir):
            if "libmpv-2.dll" in files:
                dll = os.path.join(root, "libmpv-2.dll")
                break
        if not dll:
            print("展開先に libmpv-2.dll が見つかりませんでした。",
                  file=sys.stderr)
            return 1
        shutil.copyfile(dll, DLL_PATH)
    print(f"placed libmpv-2.dll "
          f"({os.path.getsize(DLL_PATH) / 1048576:.1f} MB) -> {DLL_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
