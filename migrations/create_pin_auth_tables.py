"""
Database migration script to create PIN authentication tables
Run this script to create the pin_auth and pin_reset_tokens tables
"""
from sqlalchemy import create_engine, text
from database import DATABASE_URL

def create_pin_auth_tables():
    """Create PIN authentication related tables"""
    engine = create_engine(DATABASE_URL)
    
    with engine.connect() as conn:
        # Create pin_auth table
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS pin_auth (
                id BIGINT PRIMARY KEY AUTO_INCREMENT,
                finance_id BIGINT NOT NULL,
                pin_hash VARCHAR(255),
                pin_salt VARCHAR(255),
                auth_pin BOOLEAN NOT NULL DEFAULT FALSE,
                biometric_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                biometric_type VARCHAR(50),
                device_id VARCHAR(255),
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until TIMESTAMP NULL,
                last_pin_change TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY unique_finance_id (finance_id),
                FOREIGN KEY (finance_id) REFERENCES finances(finance_id) ON DELETE CASCADE,
                INDEX idx_pin_finance (finance_id)
            )
        """))
        
        # Create pin_reset_tokens table
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS pin_reset_tokens (
                id BIGINT PRIMARY KEY AUTO_INCREMENT,
                finance_id BIGINT NOT NULL,
                phone_number VARCHAR(15) NOT NULL,
                reset_token VARCHAR(255) NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                used BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY unique_reset_token (reset_token),
                FOREIGN KEY (finance_id) REFERENCES finances(finance_id) ON DELETE CASCADE,
                INDEX idx_reset_token (reset_token),
                INDEX idx_reset_finance (finance_id)
            )
        """))
        
        conn.commit()
        print("✅ PIN authentication tables created successfully!")
        print("✅ Created: pin_auth table")
        print("✅ Created: pin_reset_tokens table")

if __name__ == "__main__":
    create_pin_auth_tables()