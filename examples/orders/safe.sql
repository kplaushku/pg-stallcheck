-- Before lock_timeout: the build waits for open transactions but blocks nobody.
CREATE INDEX CONCURRENTLY orders_customer_id ON orders (customer_id);

SET lock_timeout = '400ms';
ALTER TABLE orders ADD COLUMN note text;
ALTER TABLE orders ADD CONSTRAINT orders_customer FOREIGN KEY (customer_id) REFERENCES customers (id) NOT VALID;
ALTER TABLE orders VALIDATE CONSTRAINT orders_customer;
