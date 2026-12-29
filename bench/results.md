| operation | predicted | measured | error per round |
|---|--:|--:|---|
| add column, constant default | < 119 ms | 1 ms | below resolution |
| drop column | < 119 ms | 1 ms | below resolution |
| add column, computed default | 4.0 s | 6.0 s | -39%, -28%, -25%, -49% |
| add stored generated column | 2.0 s | 3.0 s | -27%, -36%, -36%, -50% |
| change integer to bigint | 1.9 s | 2.9 s | -23%, -32%, -41%, -39% |
| set not null | 179 ms | 186 ms | -9%, -12%, +7%, +27% |
| add check | 152 ms | 126 ms | +28%, +24%, +15%, +11% |
| add foreign key | 276 ms | 408 ms | -21%, -5%, -34%, -38% |
| add unique constraint | 2.0 s | 4.4 s | -51%, -53%, -54%, -53% |
| create index on bigint | 682 ms | 617 ms | +47%, +2%, +25%, +11% |
| create index on text | 2.6 s | 5.1 s | -38%, -50%, -47%, -56% |
| create gin index on jsonb | 30.7 s | 29.7 s | +0%, +8%, +6%, -16% |
| update every row | 9.1 s | 14.5 s | -27%, -41%, -28%, -46% |
| create index concurrently | < 119 ms | 0 ms | below resolution |

| budget | correct | missed | false alarms |
|---|--:|--:|--:|
| 200 ms | 54 | 1 | 1 |
| 500 ms | 55 | 0 | 1 |
| 1.0 s | 56 | 0 | 0 |
| 2.0 s | 51 | 5 | 0 |
| 4.0 s | 44 | 12 | 0 |

Predicted divided by measured: 0.44 to 1.47.

Error per round with other growth models:

| operation | line | proportional | n log n |
|---|---|---|---|
| add column, constant default | below resolution | below resolution | below resolution |
| drop column | below resolution | below resolution | below resolution |
| add column, computed default | -39%, -28%, -25%, -49% | -38%, -27%, -25%, -49% | -27%, -13%, -10%, -39% |
| add stored generated column | -27%, -36%, -36%, -50% | -26%, -35%, -35%, -48% | -12%, -24%, -23%, -39% |
| change integer to bigint | -23%, -32%, -41%, -39% | -20%, -29%, -39%, -38% | -8%, -18%, -29%, -27% |
| set not null | -9%, -12%, +7%, +27% | -2%, -8%, +15%, +32% | +9%, +6%, +29%, +52% |
| add check | +28%, +24%, +15%, +11% | +35%, +31%, +29%, +20% | +53%, +48%, +40%, +32% |
| add foreign key | -21%, -5%, -34%, -38% | -11%, +4%, -26%, -33% | -6%, +14%, -21%, -25% |
| add unique constraint | -51%, -53%, -54%, -53% | -46%, -49%, -50%, -49% | -41%, -44%, -44%, -43% |
| create index on bigint | +47%, +2%, +25%, +11% | +58%, +9%, +29%, +20% | +77%, +22%, +51%, +34% |
| create index on text | -38%, -50%, -47%, -56% | -30%, -47%, -43%, -52% | -25%, -40%, -36%, -47% |
| create gin index on jsonb | +0%, +8%, +6%, -16% | -16%, -10%, -11%, -30% | +21%, +30%, +28%, +1% |
| update every row | -27%, -41%, -28%, -46% | -31%, -42%, -30%, -48% | -12%, -29%, -13%, -35% |
| create index concurrently | below resolution | below resolution | below resolution |
| average | 30% | 31% | 29% |
