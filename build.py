"""Build the offline weekly order reconciliation report with SQLite."""

import argparse
import html
import json
from pathlib import Path
import re
import sqlite3


HERE = Path(__file__).resolve().parent
PERIOD_FILES = {1: "week-1.jsonl", 2: "week-2.jsonl"}
PERIOD_LABELS = {1: "Week 1", 2: "Week 2"}
FIELDS = {"line_id", "order_id", "kind", "cents"}
# Leave headroom for SQL arithmetic on malformed or unrealistic inputs.
MAX_LINE_CENTS = 10**10


def read_sources(source_dir):
    for period, filename in PERIOD_FILES.items():
        with (source_dir / filename).open(encoding="utf-8") as source:
            count = 0
            for number, line in enumerate(source, 1):
                location = f"{filename}:{number}"
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise ValueError(f"{location}: invalid JSON") from exc
                if not isinstance(row, dict) or set(row) != FIELDS:
                    raise ValueError(f"{location}: expected line_id, order_id, kind and cents")

                if not isinstance(row["line_id"], str) or not re.fullmatch(r"TX-[0-9]{4}", row["line_id"]):
                    raise ValueError(f"{location}: invalid transaction ID")
                if not isinstance(row["order_id"], str) or not re.fullmatch(r"[0-9]{5}", row["order_id"]):
                    raise ValueError(f"{location}: order ID must be five text digits")

                kind, cents = row["kind"], row["cents"]
                if type(cents) is not int or not 0 < abs(cents) <= MAX_LINE_CENTS:
                    raise ValueError(f"{location}: expected nonzero integer cents within the demo range")
                if not ((kind == "sale" and cents > 0) or (kind == "credit" and cents < 0)):
                    raise ValueError(f"{location}: amount and transaction kind disagree")
                count += 1
                yield period, number, row["line_id"], row["order_id"], kind, cents
            if count == 0:
                raise ValueError(f"{filename}: export is empty")


def new_database():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript((HERE / "reconcile.sql").read_text(encoding="utf-8"))
    return connection


def refresh(connection, source_dir):
    """Replace the snapshot in one transaction. Roll back on any input error."""
    with connection:
        connection.execute("DELETE FROM source_lines")
        connection.executemany(
            "INSERT INTO source_lines VALUES (?, ?, ?, ?, ?, ?)",
            read_sources(source_dir),
        )


def query(connection, sql):
    return connection.execute(sql).fetchall()


def checked_totals(connection):
    totals = query(connection, "SELECT * FROM week_controls ORDER BY period")
    if [row["period"] for row in totals] != [1, 2]:
        raise ValueError("Week controls failed: both weeks must be present")
    for row in totals:
        if (
            row["source_rows"] == row["order_rows"] == row["joined_rows"]
            and row["source_cents"] == row["order_cents"] == row["joined_cents"]
        ):
            continue
        raise ValueError(f"Week {row['period']}: source, order and joined totals disagree")
    return totals


def signed_money(cents, signed=False):
    if cents is None:
        return "&mdash;"
    sign = "&minus;" if cents < 0 else "+" if cents > 0 and signed else ""
    dollars, pennies = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{pennies:02d}"


def table(columns, rows, class_name=""):
    headers = "".join(f'<th scope="col">{column}</th>' for column in columns)
    content = "\n".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return (
        f'<div class="table-wrap"><table class="{class_name}">'
        f"<thead><tr>{headers}</tr></thead><tbody>{content}</tbody></table></div>"
    )


def trace_entry(order, source_rows):
    order_id = order["order_id"]
    status = order["status"]
    entries = [
        (
            PERIOD_LABELS[row["period"]],
            f'<a href="#source-{row["period"]}-{row["source_line"]}">'
            f'{PERIOD_FILES[row["period"]]}:{row["source_line"]}</a>',
            f'<code>{html.escape(row["line_id"])}</code>',
            row["kind"].capitalize(),
            signed_money(row["cents"]),
        )
        for row in source_rows
        if row["order_id"] == order_id
    ]
    evidence = table(("Period", "Source line", "Transaction", "Type", "Amount"), entries, "source")
    return f"""
      <li><details id="order-{order_id}">
        <summary aria-label="View order {order_id}, {status}">
          <span><code>{order_id}</code></span>
          <span class="status {status.lower()}">{status}</span>
          <span class="amount">{signed_money(order['prior_cents'])}</span>
          <span class="amount">{signed_money(order['current_cents'])}</span>
          <span class="amount delta">{signed_money(order['delta_cents'], signed=True)}</span>
          <span class="trace">Source rows <span aria-hidden="true" class="arrow">›</span></span>
        </summary>
        <div class="drill">{evidence}</div>
      </details></li>"""


def render_report(connection):
    week_1, week_2 = checked_totals(connection)
    naive = connection.execute(
        "SELECT COUNT(*) AS joined_rows, SUM(prior_cents) AS prior, SUM(current_cents) AS current "
        "FROM naive_line_join"
    ).fetchone()
    orders = query(connection, "SELECT * FROM reconciliation ORDER BY order_id")
    rows = query(connection, "SELECT * FROM source_lines ORDER BY period, source_line")
    changed = [order for order in orders if order["status"] != "Unchanged"]
    traces = "".join(trace_entry(order, rows) for order in changed)
    if not traces:
        traces = "<li class='empty'>No per-order differences in the two exports.</li>"

    def correct_amount(period):
        return signed_money(period["source_cents"])

    def inflation(naive_total, period):
        return signed_money(naive_total - period["source_cents"], signed=True)

    week_comparison = table(
        ("Period", "Source rows", "Unique orders", "Source net", "Order net", "Joined net"),
        [
            (
                PERIOD_LABELS[period["period"]],
                period["source_rows"],
                period["order_count"],
                correct_amount(period),
                signed_money(period["order_cents"]),
                signed_money(period["joined_cents"]),
            )
            for period in (week_1, week_2)
        ],
        "controls",
    )
    kind_comparison = table(
        ("Period", "Type", "Source rows", "Signed amount"),
        [
            (PERIOD_LABELS[row["period"]], row["kind"].capitalize(), row["source_rows"], signed_money(row["cents"]))
            for row in query(connection, "SELECT * FROM source_kind_totals ORDER BY period, kind DESC")
        ],
        "controls",
    )
    source_register = table(
        ("Source line", "Order", "Transaction", "Type", "Signed amount"),
        [
            (
                f'<span id="source-{row["period"]}-{row["source_line"]}">'
                f'{PERIOD_FILES[row["period"]]}:{row["source_line"]}</span>',
                f'<code>{row["order_id"]}</code>',
                f'<code>{html.escape(row["line_id"])}</code>',
                row["kind"].capitalize(),
                signed_money(row["cents"]),
            )
            for row in rows
        ],
        "source",
    )
    net_delta = signed_money(week_2["source_cents"] - week_1["source_cents"], signed=True)
    css = (HERE / "report.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Weekly order reconciliation</title>
  <style>{css}</style>
</head>
<body>
  <main>
    <header class="hero">
      <p class="context">ORDER OPERATIONS · FICTIONAL DATA</p>
      <h1>Weekly order reconciliation</h1>
      <p>A weekly export can match in total and still hide added orders, missing orders and credits.</p>
      <dl class="stats">
        <div><dt>Week 1 source net</dt><dd>{correct_amount(week_1)}</dd></div>
        <div><dt>Week 2 source net</dt><dd>{correct_amount(week_2)}</dd></div>
        <div><dt>Net change</dt><dd>{net_delta}</dd></div>
        <div><dt>Orders with differences</dt><dd>{len(changed)} <small>of {len(orders)}</small></dd></div>
      </dl>
    </header>

    <section aria-labelledby="comparison-title" class="comparison">
      <h2 id="comparison-title">What the join changed</h2>
      <div class="cards">
        <article class="card before">
          <p class="kicker">BEFORE</p>
          <h3>Join transaction rows</h3>
          <dl>
            <div><dt>Week 1</dt><dd>{signed_money(naive['prior'])}</dd><dd class="variance">{inflation(naive['prior'], week_1)} vs source</dd></div>
            <div><dt>Week 2</dt><dd>{signed_money(naive['current'])}</dd><dd class="variance">{inflation(naive['current'], week_2)} vs source</dd></div>
          </dl>
          <p>{naive['joined_rows']} joined rows. Multiple lines per order multiply the matches.</p>
        </article>
        <article class="card after">
          <p class="kicker">AFTER</p>
          <h3>Sum each order, then join</h3>
          <dl>
            <div><dt>Week 1</dt><dd>{correct_amount(week_1)}</dd><dd class="variance">Matches source</dd></div>
            <div><dt>Week 2</dt><dd>{correct_amount(week_2)}</dd><dd class="variance">Matches source</dd></div>
          </dl>
          <p>{len(orders)} unique order IDs across both weeks. Every source line contributes once.</p>
        </article>
      </div>
    </section>

    <section aria-labelledby="exceptions-title" class="exceptions">
      <div class="section-head">
        <h2 id="exceptions-title">Order exceptions</h2>
        <p>Open a row to see the original transactions.</p>
      </div>
      <div class="column-head" aria-hidden="true">
        <span>Order ID</span><span>Status</span><span>Week 1</span><span>Week 2</span><span>Change</span><span>Evidence</span>
      </div>
      <ul class="exception-list">{traces}</ul>
    </section>

    <section aria-labelledby="controls-title" class="proof">
      <h2 id="controls-title">Reconciliation controls</h2>
      <p>Each week's source, order and joined populations agree on amounts and contributing row counts. All amounts are in USD.</p>
      {week_comparison}
      <h3>Source totals by transaction type</h3>
      {kind_comparison}
      <h3>Complete source register</h3>
      <p>Source line numbers are one-based positions in the supplied JSONL exports.</p>
      {source_register}
    </section>
    <footer>Offline SQLite demonstration · Order status reflects net amount and presence by week</footer>
  </main>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=HERE / "data")
    parser.add_argument("--output", type=Path, default=HERE / "reconciliation.html")
    options = parser.parse_args()

    with new_database() as connection:
        refresh(connection, options.source_dir)
        report = render_report(connection)
    options.output.write_text(report, encoding="utf-8")
    print(f"Saved {options.output}")


if __name__ == "__main__":
    main()
