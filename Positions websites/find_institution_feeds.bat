@echo off
rem Finds the job pages and job feeds of Europe's 500 largest universities and 300 largest research institutes
rem (most works in the institution database; build it first with Professors\build_institution_db.bat).
rem Each site is visited politely: robots.txt respected, 2 s between requests, at most 8 pages, never a search engine.
rem Result: institution_feeds.yaml next to this file. run_positions.bat then reads every institution with a feed,
rem and the Excel file lists every institution's job page (sheet "Institution job pages").
rem Takes 20 to 40 minutes. Optional: find_institution_feeds.bat --universities 200 --institutes 100
setlocal
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%PATH%"
cd /d "%~dp0"
set "HERE=%CD%"
call "%HERE%\..\_tools\ensure_env.bat"
if errorlevel 1 goto end
set PYTHONIOENCODING=utf-8
"%VENV_PY%" -m position_scraper institutions %*
if errorlevel 1 (
    echo.
    echo The search stopped with an error. The lines above, and the run log in the Results folder, say why.
    goto end
)
echo.
echo Done. institution_feeds.yaml is next to this file; run_positions.bat now reads it.
:end
pause
