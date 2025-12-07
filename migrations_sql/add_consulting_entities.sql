-- Migration SQL for Consulting Entities (Dealers, Workshops, Brokers)
-- Run this SQL directly on your database to add the new tables and columns

-- =====================================================
-- 1. Create consulting_dealers table
-- =====================================================
CREATE TABLE IF NOT EXISTS consulting_dealers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    finance_id INT NOT NULL,
    dealer_name VARCHAR(120) NOT NULL,
    mobile_number VARCHAR(15),
    location VARCHAR(200),
    photo_id INT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    INDEX idx_consulting_dealer_finance (finance_id),
    FOREIGN KEY (photo_id) REFERENCES documents(id)
);

-- =====================================================
-- 2. Create consulting_workshops table
-- =====================================================
CREATE TABLE IF NOT EXISTS consulting_workshops (
    id INT AUTO_INCREMENT PRIMARY KEY,
    finance_id INT NOT NULL,
    workshop_name VARCHAR(120) NOT NULL,
    mobile_number VARCHAR(15),
    location VARCHAR(200),
    specialization VARCHAR(100),
    photo_id INT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    INDEX idx_consulting_workshop_finance (finance_id),
    FOREIGN KEY (photo_id) REFERENCES documents(id)
);

-- =====================================================
-- 3. Create consulting_brokers table
-- =====================================================
CREATE TABLE IF NOT EXISTS consulting_brokers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    finance_id INT NOT NULL,
    broker_name VARCHAR(120) NOT NULL,
    mobile_number VARCHAR(15),
    commission_type VARCHAR(20) DEFAULT 'fixed' NOT NULL,
    default_commission INT,
    photo_id INT,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    INDEX idx_consulting_broker_finance (finance_id),
    FOREIGN KEY (photo_id) REFERENCES documents(id)
);

-- =====================================================
-- 4. Create consulting_broker_commissions table
-- =====================================================
CREATE TABLE IF NOT EXISTS consulting_broker_commissions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    finance_id INT NOT NULL,
    broker_id INT NOT NULL,
    vehicle_id BIGINT NOT NULL,
    commission_amount INT NOT NULL,
    commission_type VARCHAR(20) DEFAULT 'buy' NOT NULL,
    status ENUM('pending', 'paid') DEFAULT 'pending' NOT NULL,
    paid_date DATETIME,
    note TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    INDEX idx_consulting_broker_commission_broker (broker_id),
    INDEX idx_consulting_broker_commission_vehicle (vehicle_id),
    INDEX idx_consulting_broker_commission_finance (finance_id),
    INDEX idx_consulting_broker_commission_status (status),
    FOREIGN KEY (broker_id) REFERENCES consulting_brokers(id),
    FOREIGN KEY (vehicle_id) REFERENCES auto_consulting(id)
);

-- =====================================================
-- 5. Add dealer_id column to auto_consulting table
-- =====================================================
ALTER TABLE auto_consulting
ADD COLUMN IF NOT EXISTS dealer_id INT NULL,
ADD INDEX IF NOT EXISTS ix_auto_consulting_dealer_id (dealer_id);

-- Add foreign key (run separately if the above doesn't support IF NOT EXISTS)
-- ALTER TABLE auto_consulting
-- ADD CONSTRAINT fk_auto_consulting_dealer FOREIGN KEY (dealer_id) REFERENCES consulting_dealers(id);

-- =====================================================
-- 6. Add workshop_id column to vehicle_expenses table
-- =====================================================
ALTER TABLE vehicle_expenses
ADD COLUMN IF NOT EXISTS workshop_id INT NULL,
ADD INDEX IF NOT EXISTS ix_vehicle_expenses_workshop_id (workshop_id);

-- Add foreign key (run separately if the above doesn't support IF NOT EXISTS)
-- ALTER TABLE vehicle_expenses
-- ADD CONSTRAINT fk_vehicle_expenses_workshop FOREIGN KEY (workshop_id) REFERENCES consulting_workshops(id);

-- =====================================================
-- VERIFICATION QUERIES
-- =====================================================
-- Run these to verify the tables were created:
-- SHOW TABLES LIKE 'consulting%';
-- DESCRIBE consulting_dealers;
-- DESCRIBE consulting_workshops;
-- DESCRIBE consulting_brokers;
-- DESCRIBE consulting_broker_commissions;
-- SHOW COLUMNS FROM auto_consulting LIKE 'dealer_id';
-- SHOW COLUMNS FROM vehicle_expenses LIKE 'workshop_id';
