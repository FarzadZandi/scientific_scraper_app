"""Used by the .bat files (standard library only, so it runs before the packages are installed).

  paths        prints DATA_DIR=, SS_LIB= and PYW= lines for ensure_env.bat
  migrate      one-time copy from %USERPROFILE%\\.scientific_scraper (that folder is never changed)
  clear-cache  removes the saved web answers (keeps your lists, the institution database and the model)
  status       sizes and file counts of the data folder
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scraper_data import cache as cache_mod  # noqa: E402
from scraper_data import paths  # noqa: E402
from scraper_data.migrate import migrate  # noqa: E402

GB = cache_mod.GB


def windowless_python() -> str:
    exe = Path(sys.executable)
    for name in (exe.name.replace("python", "pythonw", 1), "pythonw.exe"):
        p = exe.with_name(name)
        if name != exe.name and p.is_file():
            return str(p)
    return str(exe)


def folder_stats(folder: Path) -> tuple[int, int]:
    size = count = 0
    for base, _dirs, files in os.walk(folder):
        for f in files:
            count += 1
            try:
                size += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return size, count


def cmd_paths() -> int:
    data = paths.data_dir()
    lib = paths.lib_dir()
    lib.mkdir(parents=True, exist_ok=True)
    print(f"DATA_DIR={data}")
    print(f"SS_LIB={lib}")
    print(f"PYW={windowless_python()}")
    return 0


def cmd_migrate() -> int:
    try:
        migrate()
    except Exception as exc:          # never block the tools: the old folder stays as it was
        print(f"The one-time move of your old data stopped ({exc.__class__.__name__}: {exc}).")
        print("Nothing was deleted. It will try again next time.")
    return 0


def cmd_clear() -> int:
    root = paths.data_dir() / "cache"
    freed = 0
    for folder in sorted({p.parent for _, p in cache_mod.answer_files(root)}):
        freed += cache_mod.AnswerCache(folder, max_gb=10 ** 6, prune=False).clear()
    emb = root / "professors" / "closeness" / "e5-small.sqlite"
    for suffix in ("",) + cache_mod.SIDE_FILES:
        p = Path(str(emb) + suffix)
        try:
            if p.exists():
                freed += p.stat().st_size
                p.unlink()
        except OSError as exc:
            print(f"Could not remove {p.name} ({exc.__class__.__name__}); close the tools and try again.")
    left = cache_mod.total_size(root)
    print(f"Removed {freed / GB:.2f} GB of saved web answers.")
    if left:
        print(f"{left / GB:.2f} GB could not be removed: a tool is probably still running. Close it and try again.")
    print("Kept: the professors already shown, the PhD ads already seen, the institution database,")
    print("the language model and the Python packages.")
    return 0


def cmd_status() -> int:
    data = paths.data_dir()
    print(f"Data folder: {data}")
    print(f"Cache limit: {paths.cache_max_gb():g} GB (cache_max_gb in storage.yaml)")
    answers = cache_mod.answer_files(data / "cache")
    print(f"Saved web answers: {cache_mod.total_size(data / 'cache') / GB:.3f} GB in {len(answers)} files")
    for name in ("cache", "models", "lib"):
        size, count = folder_stats(data / name)
        print(f"  {name:7s} {size / GB:7.3f} GB  {count:7,d} files")
    size, count = folder_stats(data)
    print(f"  {'total':7s} {size / GB:7.3f} GB  {count:7,d} files")
    old = paths.old_home()
    if old.is_dir():
        note = data / "migration.txt"
        print(f"Old folder still there: {old}" + (" (already copied; you can delete it)" if note.exists() else ""))
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "status"
    return {"paths": cmd_paths, "migrate": cmd_migrate, "clear-cache": cmd_clear, "status": cmd_status}[cmd]()


if __name__ == "__main__":
    sys.exit(main())
