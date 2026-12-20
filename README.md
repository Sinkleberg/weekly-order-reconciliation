# Weekly order reconciliation

![Two fictional weekly order exports have the same $1,250.00 total while their reconciliation finds four order exceptions.](evidence/cover.png)

Two fictional weekly exports each net to **$1,250.00**. The order comparison finds four exceptions that a check of the grand totals would miss. Order **00042** includes a late **$25.00 credit**. The report opens that credit at **week-2.jsonl:9**.

[Open the offline report](reconciliation.html) · [View the before-and-after image](before-after.png)

![Weekly reconciliation with raw-join inflation, corrected totals and four order exceptions](before-after.png)

## Reproduce

Requires Python 3.11+ with SQLite 3.37+ in its standard library. Run from this folder. Open the resulting **reconciliation.html** directly in a browser. Its styles and source rows are embedded and it has no external assets.

~~~sh
python -B build.py
python -B test_reconciliation.py
~~~

The [SQL](reconcile.sql) compares one row per order per week. It retains absent orders, stores five-digit IDs as text and uses integer cents. The [fictional exports](data) contain 9 and 10 transaction lines. The report compares net order amounts and presence. It does not attempt to match individual transactions across weeks or detect same-order line changes that leave the net unchanged.

| Check | Week 1 | Week 2 |
| --- | ---: | ---: |
| Source rows | 9 | 10 |
| Orders | 8 | 9 |
| Source sales | $1,250.00 | $1,275.00 |
| Source credits | $0.00 | −$25.00 |
| Raw line join | $1,410.00 | $1,385.00 |
| Source and corrected join | $1,250.00 | $1,250.00 |

An intentional raw join expands the four source lines for order **00042** into four paired rows, using each week's amounts twice. Summing at order-week level first produces 10 comparison rows for 10 unique IDs across the two weeks while retaining all 19 source transactions. The test suite independently checks the amounts for every order and week, the expected exceptions, the source row counts and the credits. A deliberate ID swap leaves both totals at $1,250.00 and triggers two additional order exceptions. A repeated refresh preserves all 19 rows and produces identical HTML. A duplicate transaction ID or a numeric order ID that loses its leading zeros fails the refresh and preserves the previous snapshot.

## Five-minute walkthrough

1. Open the report. Compare both source totals, then see how the line-level join inflated each week.
2. Open **00042** under **Order exceptions**. Follow **week-2.jsonl:9** to the original credit in the source register. Check that $160.00 less $25.00 equals $135.00.
3. Verify that **00072** dropped out and **00091** appeared, both for $85.00. Look at the separate $25.00 addition, **00095**, which offsets the late credit in the weekly total.
4. Run the tests. The deliberate ID swap shows why two matching financial totals do not verify record identity.

**Buyer-facing sentence.** I can reconcile two weekly order exports by ID and give you an exception report that ties each difference to its source row.

This is a local portfolio exercise with fictional data. It demonstrates offline SQL, export validation and traceable reporting. Verification used Python 3.14.5, SQLite 3.50.4 and headless Chrome at desktop and narrow viewport widths. Seven focused tests passed.
