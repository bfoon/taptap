# Team tally sheets: Team › Performance as a PDF

Team › Performance now has a **Tally sheets (PDF)** button. Each person's page also has a **Tally sheet (PDF)** button.
The PDF covers the same period chosen on the page: today, 7 days, this month, a custom range, daily or monthly.

## What is in it

**The whole team** (owner, or anyone with Finance or Team rights):
* **Hand-over sheet** (page 1): everyone side by side with their sales, cash, mobile money and **cash to hand in**.
  Each row has an empty *Handed in* and *Signature* column to fill in by hand. Agents and Unassigned are listed too.
  The total line is followed by a box for "Total handed in / Checked by / Date".
* **A tally sheet for each person** who did something in the period. People with nothing to show get no sheet.

**One person's tally sheet:**
* Name, role, rank in the team and share of all sales, and their badges (Top seller, streaks, best day).
* Sales, cash to hand in, vouchers made, and the change against the period before.
* **The cash drawer**: cash sales + cash collected from agents − cash expenses = **cash to hand in**.
* **How customers paid**: cash, mobile money, on first use (router activation, no cash changes hands) and other.
* **Count the cash**: a grid for D200, D100, D50, D20, D10, D5, and coins / old D25 notes (× how many = amount),
  then lines for *Counted*, *Difference* and *Handed in*. For other currencies the grid has plain note lines.
* **Sales per day** (or per month) as bars, then a **day-by-day table** with cash, mobile, first-use and other for
  each day, and a box to tick.
* **Every sale** of the period, grouped by day with day totals. Each row shows time, voucher code, plan, how it was
  paid, customer or reference, amount, and a box to tick. Cash sales are in green. The list stops at 2,500 sales and
  says so; the totals always count them all.
* Batches made, money collected from agents, and expenses paid, each with a box to tick.
* **Signed off**: lines for the team member and the person checking it, with signature and date.
* A reference on every page (e.g. `TT-1-4-20261201-20261224` = business, person, from, to), the page number, who
  made the PDF and when, and a link back to the page online.

People without Finance or Team rights only ever get their own sheet. This is the same rule as the pages.

## How it works

TapTap's servers have no PDF library, so `core/pdf_lite.py` writes the PDF itself. It uses PDF 1.4 with the
standard Helvetica fonts and no new package to install. `core/team_tally.py` reads the same figures as Team ›
Performance (`core/team_performance.py`) and lays out the sheets.

## Files

* `core/pdf_lite.py`, `core/team_tally.py` (new)
* `core/apps.py` (installs it), `core/features.py` (the two new pages belong to Team accounts)
* `templates/core/team_performance.html`, `templates/core/team_performance_person.html` (the buttons)
* `core/tests/test_team_tally.py` (new)

No migration and no new package. Restart the web workers after pulling.
