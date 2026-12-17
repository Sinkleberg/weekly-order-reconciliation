"""Verify the SQL output against separately recorded order and source controls."""

from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

import build


SOURCE = Path(__file__).resolve().parent / "data"
EXPECTED_ORDER_CENTS = {
    1: {
        "00017": 31000, "00023": 24000, "00031": 17500, "00042": 16000,
        "00056": 13500, "00060": 11000, "00072": 8500, "00080": 3500,
    },
    2: {
        "00017": 31000, "00023": 24000, "00031": 17500, "00042": 13500,
        "00056": 13500, "00060": 11000, "00080": 3500, "00091": 8500, "00095": 2500,
    },
}
EXPECTED_EXCEPTIONS = {
    "00042": ("Changed", 16000, 13500, -2500),
    "00072": ("Removed", 8500, None, -8500),
    "00091": ("Added", None, 8500, 8500),
    "00095": ("Added", None, 2500, 2500),
}


def independent_totals(source_dir):
    """Read source JSONL directly without calling the SQL implementation."""
    amounts = defaultdict(int)
    counts = defaultdict(int)
    for period, filename in enumerate(("week-1.jsonl", "week-2.jsonl"), 1):
        with (source_dir / filename).open(encoding="utf-8") as source:
            for line in source:
                item = json.loads(line)
                amounts[(period, item["order_id"])] += item["cents"]
                counts[(period, item["kind"])] += 1
    return amounts, counts


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.connection = self.enterContext(closing(build.new_database()))
        build.refresh(self.connection, SOURCE)

    def query(self, sql):
        return [tuple(row) for row in self.connection.execute(sql)]

    def changed_orders(self):
        return {
            order: (status, prior, current, delta)
            for order, status, prior, current, delta in self.query(
                "SELECT order_id, status, prior_cents, current_cents, delta_cents "
                "FROM reconciliation WHERE status <> 'Unchanged'"
            )
        }

    def revised_sources(self, rewrite_week_2):
        temp = Path(self.enterContext(TemporaryDirectory(dir=SOURCE.parent)))
        copyfile(SOURCE / "week-1.jsonl", temp / "week-1.jsonl")
        rows = [json.loads(line) for line in (SOURCE / "week-2.jsonl").read_text().splitlines()]
        rewrite_week_2(rows)
        (temp / "week-2.jsonl").write_text(
            "\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8"
        )
        return temp

    def test_each_order_and_each_grain_matches_independent_truth(self):
        expected = {
            (period, order): amount
            for period, orders in EXPECTED_ORDER_CENTS.items()
            for order, amount in orders.items()
        }
        raw_totals, kind_counts = independent_totals(SOURCE)
        self.assertEqual(expected, raw_totals)
        self.assertEqual({(1, "sale"): 9, (2, "sale"): 9, (2, "credit"): 1}, kind_counts)
        self.assertEqual(expected, {
            (period, order): cents
            for period, order, cents in self.query("SELECT period, order_id, cents FROM order_week")
        })
        self.assertEqual(
            [(1, "sale", 9, 125000), (2, "credit", 1, -2500), (2, "sale", 9, 127500)],
            self.query("SELECT * FROM source_kind_totals ORDER BY period, kind"),
        )
        self.assertEqual(
            [(1, 9, 125000, 8, 9, 125000, 9, 125000), (2, 10, 125000, 9, 10, 125000, 10, 125000)],
            [tuple(row) for row in build.checked_totals(self.connection)],
        )

    def test_exact_exceptions_and_traceable_credit(self):
        self.assertEqual(EXPECTED_EXCEPTIONS, self.changed_orders())
        self.assertEqual(
            [(2, 9, "TX-2009", "00042", -2500)],
            self.query("SELECT period, source_line, line_id, order_id, cents FROM source_lines WHERE kind = 'credit'"),
        )
        report = build.render_report(self.connection)
        self.assertIn('id="order-00042"', report)
        self.assertIn('href="#source-2-9">week-2.jsonl:9</a>', report)
        self.assertIn('id="source-2-9">week-2.jsonl:9</span>', report)
        self.assertNotIn('id="order-00017"', report)

    def test_raw_line_join_repeats_both_sides(self):
        self.assertEqual(
            [(13, 141000, 138500)],
            self.query("SELECT COUNT(*), SUM(prior_cents), SUM(current_cents) FROM naive_line_join"),
        )
        self.assertEqual(
            [(4, 32000, 27000)],
            self.query("SELECT COUNT(*), SUM(prior_cents), SUM(current_cents) "
                       "FROM naive_line_join WHERE order_id = '00042'"),
        )
        self.assertEqual([(10,)], self.query("SELECT COUNT(*) FROM reconciliation"))

    def test_equal_totals_alone_miss_swapped_orders(self):
        def swap(rows):
            rows[0]["order_id"], rows[1]["order_id"] = rows[1]["order_id"], rows[0]["order_id"]

        inputs = self.revised_sources(swap)
        build.refresh(self.connection, inputs)
        self.assertEqual([125000, 125000], [
            row["source_cents"] for row in build.checked_totals(self.connection)
        ])
        self.assertEqual(
            EXPECTED_EXCEPTIONS | {
                "00017": ("Changed", 31000, 24000, -7000),
                "00023": ("Changed", 24000, 31000, 7000),
            },
            self.changed_orders(),
        )

    def test_repeat_refresh_preserves_exact_report_and_source_rows(self):
        report = build.render_report(self.connection)
        rows = self.query("SELECT * FROM source_lines ORDER BY period, source_line")
        self.assertEqual(19, len(rows))
        build.refresh(self.connection, SOURCE)
        self.assertEqual(rows, self.query("SELECT * FROM source_lines ORDER BY period, source_line"))
        self.assertEqual(report, build.render_report(self.connection))
        self.assertEqual(EXPECTED_EXCEPTIONS, self.changed_orders())

    def test_duplicate_input_rolls_back_refresh(self):
        def duplicate_line(rows):
            rows.append(rows[0].copy())

        inputs = self.revised_sources(duplicate_line)
        before = build.render_report(self.connection)
        with self.assertRaisesRegex(build.sqlite3.IntegrityError, r"UNIQUE.*line_id"):
            build.refresh(self.connection, inputs)
        self.assertEqual(before, build.render_report(self.connection))

    def test_coerced_numeric_id_rolls_back_refresh(self):
        def strip_leading_zeros(rows):
            rows[8]["order_id"] = 42

        inputs = self.revised_sources(strip_leading_zeros)
        with self.assertRaisesRegex(ValueError, r"week-2.jsonl:9.*five text digits"):
            build.refresh(self.connection, inputs)
        self.assertEqual(EXPECTED_EXCEPTIONS, self.changed_orders())


if __name__ == "__main__":
    unittest.main(verbosity=2)
