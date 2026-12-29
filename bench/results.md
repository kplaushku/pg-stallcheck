| operation | lock | 50,000 rows | 250,000 rows | 5,000,000 predicted | and measured | error in each round |
|---|---|--:|--:|--:|--:|---|
| add column, constant default | ACCESS EXCLUSIVE on orders | 1 ms | 1 ms | < 119 ms | 2 ms | too short to tell |
| drop column | ACCESS EXCLUSIVE on orders | 1 ms | 1 ms | < 119 ms | 2 ms | too short to tell |
| add column, computed default | ACCESS EXCLUSIVE on orders | 42 ms | 193 ms | 3.8 s | 5.4 s | -38%, -29%, -24% |
| add stored generated column | ACCESS EXCLUSIVE on orders | 22 ms | 98 ms | 1.9 s | 2.8 s | -22%, -22%, -33% |
| change integer to bigint | ACCESS EXCLUSIVE on orders | 27 ms | 119 ms | 2.3 s | 3.2 s | -17%, -28%, -1% |
| set not null | ACCESS EXCLUSIVE on orders | 2 ms | 9 ms | 173 ms | 159 ms | +9%, -18%, +6% |
| add check | ACCESS EXCLUSIVE on orders | 2 ms | 9 ms | 171 ms | 142 ms | +44%, +4%, +0% |
| add foreign key | SHARE ROW EXCLUSIVE on customers, orders | 6 ms | 20 ms | 355 ms | 427 ms | -11%, -5%, -28% |
| add unique constraint | ACCESS EXCLUSIVE on orders | 30 ms | 111 ms | 2.0 s | 4.1 s | -55%, -18%, -49% |
| create index on bigint | SHARE on orders | 10 ms | 41 ms | 769 ms | 604 ms | +43%, +27%, +6% |
| create index on text | SHARE on orders | 36 ms | 147 ms | 2.7 s | 4.5 s | -36%, -56%, -39% |
| create gin index on jsonb | SHARE on orders | 47 ms | 985 ms | 23.3 s | 24.3 s | -7%, -1%, -4% |
| update every row | ROW EXCLUSIVE on orders | 70 ms | 355 ms | 7.4 s | 11.4 s | -31%, -38%, -34% |
| create index concurrently | SHARE UPDATE EXCLUSIVE on orders | 0 ms | 0 ms | < 119 ms | 0 ms | too short to tell |

The errors when the same waits are extended in other ways:

| operation | line | proportional | n log n |
|---|---|---|---|
| add column, constant default | too short to tell | too short to tell | too short to tell |
| drop column | too short to tell | too short to tell | too short to tell |
| add column, computed default | -38%, -29%, -24% | -37%, -28%, -23% | -25%, -15%, -8% |
| add stored generated column | -22%, -22%, -33% | -19%, -20%, -31% | -6%, -6%, -20% |
| change integer to bigint | -17%, -28%, -1% | -16%, -26%, +1% | -1%, -14%, +20% |
| set not null | +9%, -18%, +6% | +16%, -10%, +15% | +31%, -1%, +28% |
| add check | +44%, +4%, +0% | +49%, +10%, +12% | +72%, +26%, +22% |
| add foreign key | -11%, -5%, -28% | -4%, +4%, -20% | +6%, +14%, -13% |
| add unique constraint | -55%, -18%, -49% | -51%, -11%, -44% | -46%, -1%, -38% |
| create index on bigint | +43%, +27%, +6% | +51%, +36%, +13% | +72%, +53%, +28% |
| create index on text | -36%, -56%, -39% | -33%, -53%, -35% | -24%, -47%, -27% |
| create gin index on jsonb | -7%, -1%, -4% | -21%, -16%, -19% | +12%, +19%, +15% |
| update every row | -31%, -38%, -34% | -33%, -38%, -36% | -17%, -25%, -20% |
| create index concurrently | too short to tell | too short to tell | too short to tell |
| average size | 24% | 25% | 23% |
