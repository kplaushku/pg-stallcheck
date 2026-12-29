CREATE TABLE customers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email text NOT NULL UNIQUE
);

CREATE TABLE orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint NOT NULL,
    total_cents integer NOT NULL CHECK (total_cents > 0),
    address text NOT NULL,
    placed_at timestamptz NOT NULL DEFAULT now()
);
