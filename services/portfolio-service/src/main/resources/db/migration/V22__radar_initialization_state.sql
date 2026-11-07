-- Workflow evidence only. Canonical instruments and provider mappings remain their own authority.
CREATE TABLE radar_initialization_state (
    market VARCHAR(16) PRIMARY KEY,
    status VARCHAR(24) NOT NULL,
    attempt_owner VARCHAR(64),
    expected_count INTEGER NOT NULL DEFAULT 0,
    identity_digest VARCHAR(64),
    outcome_code VARCHAR(80) NOT NULL,
    source_etf_count INTEGER NOT NULL DEFAULT 0,
    source_security_count INTEGER NOT NULL DEFAULT 0,
    validation_reason VARCHAR(32),
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE
);
INSERT INTO radar_initialization_state(market, status, outcome_code)
VALUES ('ETF', 'NOT_STARTED', 'ETF_INITIALIZATION_REQUIRED');
