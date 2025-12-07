-- Migration to add PIN authentication columns to Finance table
-- Run this after creating the PIN authentication system

-- Add PIN authentication columns
ALTER TABLE finances ADD COLUMN IF NOT EXISTS pin_hash VARCHAR(255) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS pin_salt VARCHAR(255) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS biometric_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS biometric_type VARCHAR(50) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS device_id VARCHAR(255) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS last_pin_change TIMESTAMP NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS reset_otp VARCHAR(10) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS reset_otp_expiry TIMESTAMP NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS reset_token VARCHAR(255) NULL;
ALTER TABLE finances ADD COLUMN IF NOT EXISTS reset_token_expiry TIMESTAMP NULL;

-- Update auth_pin column to be BOOLEAN instead of INTEGER if needed
ALTER TABLE finances ALTER COLUMN auth_pin TYPE BOOLEAN USING (auth_pin::BOOLEAN);
ALTER TABLE finances ALTER COLUMN auth_pin SET DEFAULT FALSE;

-- Create indexes for performance
CREATE INDEX IF NOT EXISTS idx_finance_auth_pin ON finances(auth_pin) WHERE auth_pin = TRUE;
CREATE INDEX IF NOT EXISTS idx_finance_locked_until ON finances(locked_until) WHERE locked_until IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_finance_reset_otp_expiry ON finances(reset_otp_expiry) WHERE reset_otp_expiry IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_finance_reset_token_expiry ON finances(reset_token_expiry) WHERE reset_token_expiry IS NOT NULL;

-- Add comments to document the columns
COMMENT ON COLUMN finances.pin_hash IS 'PBKDF2 hash of the 4-6 digit PIN';
COMMENT ON COLUMN finances.pin_salt IS 'Random salt used for PIN hashing';
COMMENT ON COLUMN finances.auth_pin IS 'Whether PIN authentication is enabled';
COMMENT ON COLUMN finances.biometric_enabled IS 'Whether biometric authentication is enabled';
COMMENT ON COLUMN finances.biometric_type IS 'Type of biometric authentication (fingerprint, face, touch)';
COMMENT ON COLUMN finances.device_id IS 'Device identifier for biometric authentication';
COMMENT ON COLUMN finances.last_pin_change IS 'Timestamp of last PIN change';
COMMENT ON COLUMN finances.failed_attempts IS 'Number of consecutive failed PIN attempts';
COMMENT ON COLUMN finances.locked_until IS 'Account locked until this timestamp due to failed attempts';
COMMENT ON COLUMN finances.reset_otp IS 'OTP for PIN reset (temporary storage)';
COMMENT ON COLUMN finances.reset_otp_expiry IS 'Expiry time for reset OTP';
COMMENT ON COLUMN finances.reset_token IS 'Token for PIN reset after OTP verification';
COMMENT ON COLUMN finances.reset_token_expiry IS 'Expiry time for reset token';