"""Where Scientific Scraper keeps its data, and the shared answer cache.

Standard library only: the .bat files use it before the project's packages are installed.
Layout (data_dir, by default the _data folder inside the project):
  _data\\cache\\<tool>   saved web answers (a few SQLite files) and the tool's own lists
  _data\\models          the optional language model
  _data\\lib             the Python packages (pip --target); your own Python is not changed
"""
from .paths import ROOT, cache_dir, cache_max_gb, data_dir, lib_dir, models_dir, old_home, settings  # noqa: F401
from .cache import AnswerCache  # noqa: F401
