# -*- coding: utf-8 -*-
"""FXモーニングブリーフを取り込む。

ブリーフは claude.ai のアーティファクトなので、このアプリからは直接読めない。
平日朝の定期タスク（Claude）がアーティファクトを読んで HTML を手元に保存し、
その場所をこのスクリプトに渡す。**読み取りそのものはここで機械的に行う。**
（Claude に要約させると、書いていないことが混ざりうるため）

使い方::

    .venv/Scripts/python.exe scripts/import_brief.py 保存したHTML [...] --url アーティファクトのURL

- HTML は何枚渡してもよい。**ブリーフに書かれた日付がいちばん新しいもの**を使う。
  （アーティファクトの一覧の順番や更新日は、ブリーフの日付と一致しないことがある）
- 今日（日本時間）のブリーフでなければ取り込まない（``--allow-old`` で許す）。
- 方向性ボードが無い版なら、何も取り込まずに終了コード 2。

取り込むもの:

- ``data/fundamentals.json`` … 銘柄ごとのファンダの見立て（出典・日付つき）。
  手で入れた見立ての方が新しければ残す。
- ``data/briefs/YYYY-MM-DD.json`` と ``latest.json`` … ブリーフの判定と4シグナル。
  ボードに「ブリーフではこう」と並べ、後で採点に使う。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import board as board_mod                            # noqa: E402
from app import brief_import as bi                            # noqa: E402
from app.config import get_trading_config                     # noqa: E402


def scan_recent(hours: float) -> List[Path]:
    """Claude が直近に保存したアーティファクトの index.html を探す。

    Artifact の read（path: index.html）は、セッションの作業フォルダの
    ``artifact-files/<id>/index.html`` に保存する。そのフォルダはセッションごとに
    違うので、Claude の一時フォルダの下を探す。**中身は parse で確かめる**ので、
    ブリーフでないページを拾っても取り込まれない。
    """
    import os
    import time

    root = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / "claude"
    limit = time.time() - hours * 3600
    found = [p for p in root.glob("**/artifact-files/*/index.html")
             if p.is_file() and p.stat().st_mtime >= limit]
    # 2026-11 のアプリ更新で、アーティファクトは claude-artifacts の read_file（paths: ["index.html"]）で
    # 読むようになった。保存先は ~/.claude/projects/<作業場所>/<セッション>/tool-results/ の下。
    projects = Path.home() / ".claude" / "projects"
    if projects.exists():
        found += [p for p in projects.glob("*/*/tool-results/mcp-claude-artifacts-blob-*.html")
                  if p.is_file() and p.stat().st_mtime >= limit]
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)[:12]


# ダッシュボード版（2026-11-27〜）の行の置き場。定期タスクが ArtifactData の out_dir に
# ここを渡して保存する。data/briefs/ は git の対象外（公開しない）
STORE_DIR = ROOT / "data" / "briefs" / "store"


def recent_transcripts(hours: float) -> List[Path]:
    """定期タスクの記録（~/.claude/projects/*/*.jsonl）のうち、直近でダッシュボードを読んだもの。

    2026-12-21 から、定期タスクは db_query で読むだけにした（書く許可を待って止まるため）。
    その結果は記録に残るので、ここで探す。中身の読み取りは brief_import.read_transcripts。
    """
    import time

    projects = Path.home() / ".claude" / "projects"
    if not projects.exists():
        return []
    slug = bi.dashboard_slug()
    if not slug:
        return []
    limit = time.time() - hours * 3600
    found = []
    for p in projects.glob("*/*.jsonl"):
        try:
            if p.stat().st_mtime < limit:
                continue
            with p.open(encoding="utf-8", errors="replace") as f:
                if slug not in f.read():
                    continue
        except OSError:
            continue
        found.append(p)
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("html", nargs="*", help="保存したブリーフの HTML")
    ap.add_argument("--scan-recent", action="store_true",
                    help="Claude が直近に保存したアーティファクトの HTML を自分で探す。"
                         "定期タスクが毎日同じコマンドで呼べるように（許可を前もって出せる）")
    ap.add_argument("--scan-hours", type=float, default=3.0,
                    help="--scan-recent で探す範囲（何時間前までに保存されたものか）")
    ap.add_argument("--store", default=None,
                    help="ダッシュボード版の行を保存したフォルダ（--scan-recent では "
                         "data/briefs/store も自動で読む）")
    ap.add_argument("--url", action="append", default=[],
                    help="アーティファクトの URL（HTML と同じ順に。省略可）")
    ap.add_argument("--allow-old", action="store_true",
                    help="今日のブリーフでなくても取り込む")
    ap.add_argument("--if-missing", action="store_true",
                    help="今日のブリーフをもう取り込んでいれば何もしない（5分ごとの処理から呼ぶ）")
    ap.add_argument("--transcript-hours", type=float, default=12.0,
                    help="--scan-recent で定期タスクの記録を探す範囲（時間）")
    ap.add_argument("--fundamentals", default=str(board_mod.FUNDAMENTALS_PATH))
    ap.add_argument("--briefs-dir", default=str(bi.BRIEFS_DIR))
    a = ap.parse_args(argv)

    if a.if_missing:
        have = bi.load_latest(Path(a.briefs_dir) / bi.LATEST)
        if have and have.get("brief_date") == datetime.now(bi.JST).date().isoformat():
            print(f"今日（{have['brief_date']}）のブリーフは取り込み済みです。")
            return 0

    docs: List[dict] = []
    if a.scan_recent:
        logs = recent_transcripts(a.transcript_hours)
        for doc in bi.read_transcripts(logs):
            doc["url"] = ""
            docs.append(doc)
            print(f"・{doc['brief_date']} のダッシュボード（{len(doc['pairs'])} 銘柄）: 定期タスクの記録")
    paths = list(a.html)
    if a.scan_recent:
        paths += [str(p) for p in scan_recent(a.scan_hours)]
    stores = [Path(a.store)] if a.store else []
    if a.scan_recent and STORE_DIR.exists():
        stores.append(STORE_DIR)
    for st in stores:
        for doc in bi.read_store_dir(st):
            doc["url"] = ""
            docs.append(doc)
            print(f"・{doc['brief_date']} のダッシュボード（{len(doc['pairs'])} 銘柄）: {st}")
    if not paths and not docs:
        print("取り込むブリーフがありません（HTML もダッシュボードの行も見つからなかった）。")
        return 2
    for i, path in enumerate(paths):
        url = a.url[i] if i < len(a.url) else ""
        try:
            doc = bi.parse(Path(path).read_text(encoding="utf-8"))
        except (OSError, bi.BriefFormatError) as exc:
            print(f"× {path}: {exc}")
            continue
        doc["url"] = url
        docs.append(doc)
        print(f"・{doc['brief_at'][:16]} のブリーフ（{len(doc['pairs'])} 銘柄）: {path}")

    doc = bi.pick_newest(docs)
    if doc is None:
        print("方向性ボードを読めたブリーフがありません。**何も取り込みません。**")
        return 2

    today = datetime.now(bi.JST).date().isoformat()
    if doc["brief_date"] != today and not a.allow_old:
        print(f"いちばん新しいブリーフが {doc['brief_date']} 付けで、今日（{today}）の"
              f"ものではありません。**古い見立てを今日のものとして使わないため、"
              f"取り込みません。**")
        return 2

    cfg = get_trading_config()
    known = [p.symbol for p in cfg.pairs]
    fpath = Path(a.fundamentals)
    import json
    data = (json.loads(fpath.read_text(encoding="utf-8"))
            if fpath.exists() else {"views": {}})
    views = data.setdefault("views", {})
    result = bi.merge_fundamentals(views, doc, doc.get("url", ""), known)
    bi.write_json(fpath, data)

    doc["imported_at"] = datetime.now(timezone.utc).isoformat()
    bdir = Path(a.briefs_dir)
    bi.write_json(bdir / f"{doc['brief_date']}.json", doc)
    bi.write_json(bdir / bi.LATEST, doc)

    print(f"\n{doc['brief_at'][:16]} のブリーフを取り込みました。")
    ja = {"trend": "トレンド", "momentum": "モメンタム",
          "fundamentals": "ファンダ", "range": "レンジ"}
    lean_ja = {"up": "▲上", "down": "▼下", "neutral": "■中立", "conflict": "■対立"}
    for sym, msg in result.items():
        p = doc["pairs"][sym]
        marks = (" ".join(f"{ja.get(k, k)}{v['mark']}" for k, v in p["signals"].items())
                 or "（4シグナルはこの版に無し）")
        print(f"  {sym}: ファンダ {msg} ／ ブリーフの判定 {lean_ja.get(p['lean'], '—')}"
              f"{'（除外・見送り）' if p['excluded'] else ''} ／ {marks}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
