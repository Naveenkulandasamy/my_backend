-- RollupDaily: add columns
ALTER TABLE rollup_daily 
  ADD COLUMN deposit INT NOT NULL DEFAULT 0,
  ADD COLUMN deposit_interest INT NOT NULL DEFAULT 0;

-- Deposits table
CREATE TABLE IF NOT EXISTS deposits (
  id INT AUTO_INCREMENT PRIMARY KEY,
  finance_id INT NOT NULL,
  dp_name VARCHAR(120) NOT NULL,
  kind VARCHAR(10) NOT NULL, -- 'get' | 'give'
  amount INT NOT NULL,
  start_date DATE NOT NULL,
  frequency VARCHAR(10) NOT NULL DEFAULT 'monthly',
  status ENUM('active','closed') NOT NULL DEFAULT 'active',
  note TEXT NULL,
  last_interest_date DATE NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX ix_deposits_finance_id (finance_id),
  INDEX ix_deposits_start_date (start_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Deposit interest table
CREATE TABLE IF NOT EXISTS deposit_interest (
  id INT AUTO_INCREMENT PRIMARY KEY,
  deposit_id INT NOT NULL,
  finance_id INT NOT NULL,
  amount INT NOT NULL,
  txn_date DATE NOT NULL,
  pay_mode ENUM('cash','online','cheque') NOT NULL,
  note TEXT NULL,
  INDEX ix_deposit_interest_deposit_id (deposit_id),
  INDEX ix_deposit_interest_finance_id (finance_id),
  INDEX ix_deposit_interest_txn_date (txn_date),
  CONSTRAINT fk_deposit_interest_deposit
    FOREIGN KEY (deposit_id) REFERENCES deposits(id)
    ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
