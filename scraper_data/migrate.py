"""One-time move from the folder older versions used (%USERPROFILE%\\.scientific_scraper) into data_dir.

Copied: the list of professors already shown, the list of PhD ads already seen, the institution database,
the saved title embeddings, the language model, and the saved answers of the last 30 days (newest first,
until the cache limit is reached). The old folder itself is never changed or deleted: the user deletes it.
A note (migration.txt in data_dir) records what was done, so it runs once.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from .cache import GB, AnswerCache
from .paths import cache_max_gb, data_dir, old_home

NOTE = "migration.txt"
HEX2 = re.compile(r"^[0-9a-f]{2}$")
URL_RX = re.compile(rb'"url":\s*"([^"]*)"')


def _copy_file(src: Path, dst: Path) -> bool:
    if dst.exists() or not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    shutil.copy2(src, part)
    os.replace(part, dst)
    return True


def _copy_dir(src: Path, dst: Path) -> bool:
    if dst.exists() or not src.is_dir():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    if part.exists():
        shutil.rmtree(part)                 # our own half-finished copy from an interrupted run
    shutil.copytree(src, part)
    os.replace(part, dst)
    return True


def _answer_files(folder: Path, since: float):
    """(mtime, path) of the old one-file-per-answer cache (folder/ab/<sha1>.json) newer than since."""
    out = []
    try:
        subs = [e for e in os.scandir(folder) if e.is_dir() and HEX2.match(e.name)]
    except OSError:
        return out
    for sub in subs:
        try:
            for e in os.scandir(sub.path):
                if e.name.endswith(".json") and e.is_file():
                    m = e.stat().st_mtime
                    if m >= since:
                        out.append((m, Path(e.path)))
        except OSError:
            continue
    return out


def migrate(root: Path | None = None, old: Path | None = None, log=print, days: int = 30,
            now: float | None = None) -> dict | None:
    old = Path(old) if old else old_home()
    data = data_dir(root)
    note = data / NOTE
    if note.exists() or not old.is_dir():
        return None
    now = time.time() if now is None else now
    data.mkdir(parents=True, exist_ok=True)
    log(f"Moving your saved data from {old} into {data} (one time)...")
    done = {"copied": [], "answers": 0, "answers_bytes_old": 0, "answers_bytes_new": 0,
            "stopped_at_limit": False}
    oc, nc = old / "cache", data / "cache"
    for src, dst, label in (
        (oc / "professors" / "seen_professors.json", nc / "professors" / "seen_professors.json",
         "professors already shown"),
        (oc / "positions" / "seen_positions.sqlite", nc / "positions" / "seen_positions.sqlite",
         "PhD ads already seen"),
    ):
        if _copy_file(src, dst):
            done["copied"].append(label)
    for src, dst, label in (
        (oc / "professors" / "institution_db", nc / "professors" / "institution_db", "institution database"),
        (oc / "professors" / "closeness", nc / "professors" / "closeness", "saved title embeddings"),
        (old / "models" / "multilingual-e5-small", data / "models" / "multilingual-e5-small", "language model"),
    ):
        log(f"  copying the {label}...") if src.is_dir() and not dst.exists() else None
        if _copy_dir(src, dst):
            done["copied"].append(label)

    since = now - days * 86400
    sources = ((oc / "professors", nc / "professors"),
               (oc / "professors" / "web_pages", nc / "professors" / "web_pages"),
               (oc / "positions" / "http", nc / "positions" / "http"))
    files = []
    for src, dst in sources:
        files += [(m, p, dst) for m, p in _answer_files(src, since)]
    files.sort(key=lambda x: -x[0])                      # newest first
    budget = cache_max_gb(root) * GB * 0.9
    caches: dict[Path, AnswerCache] = {}
    log(f"  saved answers of the last {days} days: {len(files):,} files to copy (newest first)")
    added = 0
    for i, (mtime, path, dst) in enumerate(files, 1):
        if added >= budget:
            done["stopped_at_limit"] = True
            break
        c = caches.get(dst)
        if c is None:
            c = caches[dst] = AnswerCache(dst, max_gb=10 ** 6, prune=False)
            c.keep_open = True                   # bulk copy: one connection per file, commit every 2,000
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        m = URL_RX.search(raw[:4096])
        url = m.group(1).decode("utf-8", "replace") if m else ""
        n = c.put_raw(path.stem, raw, t=mtime, url=url, commit=(i % 2000 == 0))
        if n:
            added += n
            done["answers"] += 1
            done["answers_bytes_old"] += len(raw)
        if i % 20000 == 0:
            log(f"  {i:,} of {len(files):,} answers done")
    for c in caches.values():
        c.commit()
        c.close()
    done["answers_bytes_new"] = added
    done["files_found"] = len(files)
    text = (f"One-time move from {old}, {time.strftime('%Y-%m-%d %H:%M')}\n"
            f"Copied: {', '.join(done['copied']) or 'nothing besides the answers'}\n"
            f"Saved answers: {done['answers']:,} of {len(files):,} from the last {days} days "
            f"({done['answers_bytes_old'] / GB:.2f} GB as files -> {added / GB:.2f} GB compressed)"
            + (", stopped at the cache limit" if done["stopped_at_limit"] else "") + "\n"
            f"The old folder was not changed. You can delete it: {old}\n")
    note.write_text(text, encoding="utf-8")
    log(text.rstrip())
    log("")
    log(f"Everything is now inside the project folder. You can delete the old folder {old} yourself;")
    log("the tools no longer use it.")
    return done
