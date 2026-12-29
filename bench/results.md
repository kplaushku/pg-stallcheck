| operation | predicted | measured | error per round |
|---|--:|--:|---|
| add column, constant default | < 119 ms | 1 ms | below resolution |
| drop column | < 119 ms | 1 ms | below resolution |
| add column, computed default | 3.9 s | 5.6 s | -39%, -28%, -25% |
| add stored generated column | 2.0 s | 2.9 s | -27%, -36%, -36% |
| change integer to bigint | 1.9 s | 2.8 s | -23%, -32%, -41% |
| set not null | 176 ms | 200 ms | -9%, -12%, +7% |
| add check | 152 ms | 122 ms | +28%, +24%, +15% |
| add foreign key | 270 ms | 406 ms | -21%, -5%, -34% |
| add unique constraint | 2.0 s | 4.3 s | -51%, -53%, -54% |
| create index on bigint | 687 ms | 625 ms | +47%, +2%, +25% |
| create index on text | 2.8 s | 5.3 s | -38%, -50%, -47% |
| create gin index on jsonb | 31.6 s | 29.7 s | +0%, +8%, +6% |
| update every row | 9.3 s | 14.1 s | -27%, -41%, -28% |
| create index concurrently | < 119 ms | 0 ms | below resolution |

| budget | correct | missed | false alarms |
|---|--:|--:|--:|
| 200 ms | 41 | 1 | 0 |
| 500 ms | 41 | 0 | 1 |
| 1.0 s | 42 | 0 | 0 |
| 2.0 s | 37 | 5 | 0 |
| 4.0 s | 34 | 8 | 0 |

Predicted divided by measured: 0.46 to 1.47.

Error per round with other growth models:

| operation | line | proportional | n log n |
|---|---|---|---|
| add column, constant default | below resolution | below resolution | below resolution |
| drop column | below resolution | below resolution | below resolution |
| add column, computed default | -39%, -28%, -25% | -38%, -27%, -25% | -27%, -13%, -10% |
| add stored generated column | -27%, -36%, -36% | -26%, -35%, -35% | -12%, -24%, -23% |
| change integer to bigint | -23%, -32%, -41% | -20%, -29%, -39% | -8%, -18%, -29% |
| set not null | -9%, -12%, +7% | -2%, -8%, +15% | +9%, +6%, +29% |
| add check | +28%, +24%, +15% | +35%, +31%, +29% | +53%, +48%, +40% |
| add foreign key | -21%, -5%, -34% | -11%, +4%, -26% | -6%, +14%, -21% |
| add unique constraint | -51%, -53%, -54% | -46%, -49%, -50% | -41%, -44%, -44% |
| create index on bigint | +47%, +2%, +25% | +58%, +9%, +29% | +77%, +22%, +51% |
| create index on text | -38%, -50%, -47% | -30%, -47%, -43% | -25%, -40%, -36% |
| create gin index on jsonb | +0%, +8%, +6% | -16%, -10%, -11% | +21%, +30%, +28% |
| update every row | -27%, -41%, -28% | -31%, -42%, -30% | -12%, -29%, -13% |
| create index concurrently | below resolution | below resolution | below resolution |
| average | 28% | 28% | 27% |
