package com.aiinvestment.portfolio.application;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import java.sql.Timestamp;
import java.time.Instant;

/** Durable completion evidence, not a second canonical instrument registry. */
@Repository
public class RadarInitializationStore {
    private final JdbcTemplate jdbc;
    public RadarInitializationStore(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public State state() {
        return jdbc.queryForObject("SELECT status,attempt_owner,expected_count,identity_digest,outcome_code FROM portfolio.radar_initialization_state WHERE market='ETF'",
                (rs,n) -> new State(rs.getString(1),rs.getString(2),rs.getInt(3),rs.getString(4),rs.getString(5)));
    }
    public void started(String owner, Instant now) {
        int count = jdbc.update("UPDATE portfolio.radar_initialization_state SET status='RUNNING',attempt_owner=?,outcome_code='ETF_INITIALIZATION_IN_PROGRESS',source_etf_count=0,source_security_count=0,validation_reason=NULL,started_at=?,completed_at=NULL WHERE market='ETF' AND EXISTS (SELECT 1 FROM portfolio.canonical_identity_bootstrap b WHERE b.region='INDIA' AND b.lease_owner=? AND b.lease_until>?)",
                owner,Timestamp.from(now),owner,Timestamp.from(now));
        if (count != 1) throw new IllegalStateException("ETF_INITIALIZATION_STATE_UNAVAILABLE");
    }
    public void completed(String owner, int count, String digest, Instant now) {
        int changed = jdbc.update("UPDATE portfolio.radar_initialization_state SET status='COMPLETED',expected_count=?,identity_digest=?,outcome_code='ETF_INITIALIZATION_COMPLETED',completed_at=? WHERE market='ETF' AND attempt_owner=? AND status='RUNNING'",
                count,digest,Timestamp.from(now),owner);
        if (changed != 1) throw new IllegalStateException("ETF_INITIALIZATION_OWNERSHIP_LOST");
    }
    public void sources(String owner,int etfs,int securities) {
        jdbc.update("UPDATE portfolio.radar_initialization_state SET source_etf_count=?,source_security_count=? WHERE market='ETF' AND attempt_owner=? AND status='RUNNING'",etfs,securities,owner);
    }
    public void failed(String owner, String code, String validationReason, Instant now) {
        jdbc.update("UPDATE portfolio.radar_initialization_state SET status='FAILED',outcome_code=?,validation_reason=?,completed_at=? WHERE market='ETF' AND attempt_owner=? AND status='RUNNING'",
                code,validationReason,Timestamp.from(now),owner);
    }
    public record State(String status, String owner, int expectedCount, String digest, String outcomeCode) {}
}
