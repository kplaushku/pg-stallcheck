# 2. Extrapolate from two small sizes

## Context

The wait depends on the table size, and databases used in CI are small. Building tables of production size is more accurate but slow. At the rate of the benchmark, which builds 5,000,000 rows in 13 seconds, a billion rows take 43 minutes and 140 GB, and every run needs a fresh copy.

## Decision

Measure at two sizes and extend a straight line to the production row count. The larger size is 250,000 rows or 1/20 of production, whichever is more, and the smaller one is a fifth of it. All tables shrink by the same fraction. Tables that have fewer rows in production are measured at full size.

Each size runs five times, alternating with the other. Noise makes a statement hold its lock longer, and it can make a query arrive late and wait for only a part of that time. The estimate is therefore the shortest lock duration multiplied by the largest share of it that a query waited. A result over budget is confirmed with five more runs.

Loops that commit after every batch are not extrapolated, because a batch does not grow with the table.

## Consequences

- Predictions are between 0.44 and 1.47 times the measured wait, with an average error of 30%. Most errors are on the low side.
- Rewrites are 23 to 50% too low because long writes are limited by the disk. With the data directory in memory the error is 9 to 11%.
- Updates of every row are 27 to 46% too low. In memory the error is still 23%, so the disk explains only a part of it.
- Indexes on text are 38 to 56% too low. Sorting grows faster than linearly, but with `n log n` the error is still 25 to 47%.
- A difference of 5 ms between the two sizes can be noise. Extrapolated twenty times that is 119 ms, so smaller waits are reported as below that value and smaller budgets are refused.
- A check runs the migration 12 times, or 22 times if it is over budget.

## Alternatives considered

- `n log n` and proportional growth: the average errors are 29% and 31% on the same measurements. `n log n` is closer for rewrites and text indexes and further off for scans and numeric indexes.
- The shortest wait of several runs: in 250 runs of one index build, 1.2% of all groups of three were below half of the real wait because of queries that arrived late.
- The median: it needs more than half of the runs to be undisturbed, which a shared CI runner does not guarantee.
