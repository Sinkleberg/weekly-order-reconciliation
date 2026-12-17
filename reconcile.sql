CREATE TABLE IF NOT EXISTS source_lines (
    period INTEGER NOT NULL CHECK (period IN (1, 2)),
    source_line INTEGER NOT NULL CHECK (source_line > 0),
    line_id TEXT NOT NULL UNIQUE,
    order_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('sale', 'credit')),
    cents INTEGER NOT NULL CHECK (
        (kind = 'sale' AND cents > 0) OR (kind = 'credit' AND cents < 0)
    ),
    PRIMARY KEY (period, source_line)
) STRICT;

-- Grain: one row per week and order. Multiple legitimate invoice lines
-- and credits belong to the same order.
CREATE VIEW IF NOT EXISTS order_week AS
SELECT period, order_id, COUNT(*) AS source_rows, SUM(cents) AS cents
FROM source_lines
GROUP BY period, order_id;

CREATE VIEW IF NOT EXISTS order_keys AS
SELECT DISTINCT order_id
FROM source_lines;

-- Each side now has at most one row per order, including added/removed orders.
CREATE VIEW IF NOT EXISTS reconciliation AS
SELECT keys.order_id,
       prior.source_rows AS prior_rows,
       current.source_rows AS current_rows,
       prior.cents AS prior_cents,
       current.cents AS current_cents,
       COALESCE(current.cents, 0) - COALESCE(prior.cents, 0) AS delta_cents,
       CASE
           WHEN prior.order_id IS NULL THEN 'Added'
           WHEN current.order_id IS NULL THEN 'Removed'
           WHEN prior.cents <> current.cents THEN 'Changed'
           ELSE 'Unchanged'
       END AS status
FROM order_keys AS keys
LEFT JOIN order_week AS prior ON prior.period = 1 AND prior.order_id = keys.order_id
LEFT JOIN order_week AS current ON current.period = 2 AND current.order_id = keys.order_id;

-- Intentional negative control: the same key set joined to transaction lines.
-- An order with two lines on each side produces four joined rows.
CREATE VIEW IF NOT EXISTS naive_line_join AS
SELECT keys.order_id, prior.cents AS prior_cents, current.cents AS current_cents
FROM order_keys AS keys
LEFT JOIN source_lines AS prior ON prior.period = 1 AND prior.order_id = keys.order_id
LEFT JOIN source_lines AS current ON current.period = 2 AND current.order_id = keys.order_id;

CREATE VIEW IF NOT EXISTS source_kind_totals AS
SELECT period, kind, COUNT(*) AS source_rows, SUM(cents) AS cents
FROM source_lines
GROUP BY period, kind;

CREATE VIEW IF NOT EXISTS week_controls AS
WITH source AS (
    SELECT period, COUNT(*) AS source_rows, SUM(cents) AS source_cents
    FROM source_lines
    GROUP BY period
),
orders AS (
    SELECT period, COUNT(*) AS order_count, SUM(source_rows) AS order_rows,
           SUM(cents) AS order_cents
    FROM order_week
    GROUP BY period
),
comparison AS (
    SELECT 1 AS period, SUM(prior_rows) AS joined_rows, SUM(prior_cents) AS joined_cents
    FROM reconciliation
    UNION ALL
    SELECT 2 AS period, SUM(current_rows) AS joined_rows, SUM(current_cents) AS joined_cents
    FROM reconciliation
)
SELECT source.period, source.source_rows, source.source_cents, orders.order_count,
       orders.order_rows, orders.order_cents, comparison.joined_rows, comparison.joined_cents
FROM source
JOIN orders USING (period)
JOIN comparison USING (period);
