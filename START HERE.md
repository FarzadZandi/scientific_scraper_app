# Scientific Scraper: start here

Find likely PhD supervisors (professors and group leaders) in your field, anywhere in Europe.
Free to use. No account, no payment card, no e-mail. Everything stays in this folder.

## 1. Install (once)

You need Python 3.10 or newer. If you do not have it: Windows, get "Python 3.12" from the
Microsoft Store or python.org. Mac, get it from python.org.

| | Windows | Mac |
|---|---|---|
| Install | double-click `Setup.bat` | double-click `Setup.command` |

Setup puts what the app needs into this folder (`_data`) and then tells you what passed and what
is missing. Your own Python is not changed. You can run Setup again at any time.

Mac, first time only: if the Mac refuses to open the file, right-click it, choose Open, then Open.

## 2. Start the app (every time)

| Windows | Mac |
|---|---|
| double-click `Scientific Scraper.bat` | double-click `Scientific Scraper.command` |

## 3. Describe your field: two ways

**A. Type keywords.** Under "Describe your field", type a few keywords (two or three words each
work best, for example `marketing research, consumer behaviour`). Click **Build my field**.

**B. Start from your CV.** Click **Start from my CV** and choose your CV (.docx, .pdf, .md or .txt).
You can add a few sentences on what you want to research. If your CV is not in English, add two or
three English sentences. The app reads the CV on your computer, shows you the research terms it
found (remove any you do not want) and proposes keywords. Click **Use these keywords**, then
**Build my field**. Your CV never leaves your computer.

Either way, the app then shows the research topics of your field in groups. Untick what does not
fit, then click **Save my field**.

## 4. Search

1. Choose your countries.
2. Click **Get a free key** once (OpenAlex, the free database of research papers, gives a daily
   allowance; the dollar figures in the app count that free allowance, not a charge).
3. Click **Quick run** for a first test, or **Find professors**.
4. Optional, under **Complete the list**: let the app read institution websites, and use the
   worklist for the institutions it could not finish.

## 5. Your results

When a run ends, the bottom of the window shows the Excel file with **Open the Excel file** and
**Open its folder**. The page **My results** lists your last 10 files. All results are in the
folder `Results`.

In the Excel file:
- **Professors**: the main list, with a supervisor score from 0 to 100.
- **More candidates**: people just below the main list.
- **Closest to you** (only when you started from a CV): the people whose research is nearest to yours.
- **Coverage**, **Universities**, **Research institutes & hospitals**: how complete the list is.

## Good to know

- Works best for fields defined by what people publish (social sciences, humanities). In lab
  sciences the app finds about two thirds automatically; use "Complete the list" for the rest.
- A large search can use up the day's free allowance. It stops cleanly and continues the next day.
- A test search of all of Europe (41 countries, one business field, December 2026) took about 2 hours on a
  laptop. It used about half of one day's free allowance and about 0.3 GB of extra disk space, and found about
  4,900 professors plus 12,300 more candidates. Large countries stop at 200 people each (you can change this).
  Small countries give few names. About half of the ranks are estimates, and 4 in 10 universities still
  needed the worklist. Your field may give different numbers.
- To free disk space: `tools\clear_cache.bat` (your results and lists are kept).
- More detail, data sources and known limits: `README.md`.
- Something wrong? See "How to report a problem" in `README.md`.
