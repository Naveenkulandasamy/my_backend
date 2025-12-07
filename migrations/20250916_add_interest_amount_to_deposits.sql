-- Add interest_amount column to deposits table
ALTER TABLE deposits ADD COLUMN interest_amount INTEGER DEFAULT 0 NOT NULL;