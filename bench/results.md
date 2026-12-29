| operation | lock | 50,000 rows | 250,000 rows | predicted, 5,000,000 | measured, 5,000,000 | error |
|---|---|--:|--:|--:|--:|--:|
| add column, constant default | ACCESS EXCLUSIVE on orders | 5 ms | 8 ms | < 119 ms | 2 ms | too short to tell |
| drop column | ACCESS EXCLUSIVE on orders | 1 ms | 2 ms | < 119 ms | 4 ms | too short to tell |
| add column, computed default | ACCESS EXCLUSIVE on orders | 58 ms | 221 ms | 4.1 s | 6.5 s | -38% |
| add stored generated column | ACCESS EXCLUSIVE on orders | 40 ms | 218 ms | 4.5 s | 3.8 s | +19% |
| change integer to bigint | ACCESS EXCLUSIVE on orders | 35 ms | 152 ms | 2.9 s | 2.7 s | +11% |
| set not null | ACCESS EXCLUSIVE on orders | 4 ms | 17 ms | 319 ms | 319 ms | +0% |
| add check | ACCESS EXCLUSIVE on orders | 5 ms | 13 ms | 202 ms | 191 ms | +6% |
| add foreign key | SHARE ROW EXCLUSIVE on customers, orders | 6 ms | 24 ms | 452 ms | 496 ms | -9% |
| add unique constraint | ACCESS EXCLUSIVE on orders | 35 ms | 125 ms | 2.3 s | 4.0 s | -44% |
| create index on bigint | SHARE on orders | 11 ms | 39 ms | 695 ms | 795 ms | -13% |
| create index on text | SHARE on orders | 33 ms | 122 ms | 2.2 s | 4.7 s | -53% |
| create gin index on jsonb | SHARE on orders | 56 ms | 1.2 s | 28.1 s | 31.1 s | -9% |
| update every row | ROW EXCLUSIVE on orders | 64 ms | 431 ms | 9.2 s | 14.7 s | -38% |
| create index concurrently | SHARE UPDATE EXCLUSIVE on orders | 0 ms | 0 ms | < 119 ms | 0 ms | too short to tell |

The error when the same two waits are extended in other ways:

| operation | line | proportional | n log n |
|---|--:|--:|--:|
| add column, constant default | too short to tell | +9900% | too short to tell |
| drop column | too short to tell | too short to tell | too short to tell |
| add column, computed default | -38% | -32% | -25% |
| add stored generated column | +19% | +16% | +43% |
| change integer to bigint | +11% | +15% | +33% |
| set not null | +0% | +7% | +21% |
| add check | +6% | +34% | +26% |
| add foreign key | -9% | -4% | +9% |
| add unique constraint | -44% | -38% | -33% |
| create index on bigint | -13% | -2% | +5% |
| create index on text | -53% | -48% | -43% |
| create gin index on jsonb | -9% | -23% | +9% |
| update every row | -38% | -42% | -25% |
| create index concurrently | too short to tell | too short to tell | too short to tell |
| average, ignoring the sign and what is too short to tell | 22% | 24% | 25% |
