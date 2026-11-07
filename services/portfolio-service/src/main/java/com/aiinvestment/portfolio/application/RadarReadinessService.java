package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.*;
import com.aiinvestment.shared.domain.AssetType;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import java.time.Instant;
import java.util.*;
import java.util.stream.Collectors;

/** Business initialization readiness, not market evidence/readiness or an actionable recommendation. */
@Service
public class RadarReadinessService {
    @org.springframework.beans.factory.annotation.Value("${market.identity-bootstrap.enabled:true}")
    private boolean bootstrapEnabled=true;
    private final CanonicalIdentityBootstrapStore bootstrap;
    private final RadarInitializationStore initialization;
    private final InstrumentMasterRepository masters;
    private final InstrumentProviderMappingRepository mappings;
    public RadarReadinessService(CanonicalIdentityBootstrapStore bootstrap, RadarInitializationStore initialization,
            InstrumentMasterRepository masters, InstrumentProviderMappingRepository mappings) {
        this.bootstrap=bootstrap; this.initialization=initialization; this.masters=masters; this.mappings=mappings;
    }
    @Transactional(readOnly=true,isolation=Isolation.REPEATABLE_READ)
    public Readiness readiness() {
        var lease = bootstrap.lease();
        var state = initialization.state();
        var rows = masters.findByCountryIgnoreCaseAndPrimaryExchangeIgnoreCaseAndStatusIgnoreCase("IN","NSE","ACTIVE");
        var byId = rows.isEmpty() ? Map.<UUID,List<InstrumentProviderMappingEntity>>of()
                : mappings.findByInstrumentIdIn(rows.stream().map(InstrumentMasterEntity::getInstrumentId).toList())
                        .stream().collect(Collectors.groupingBy(InstrumentProviderMappingEntity::getInstrumentId));
        var equity = rows.stream().filter(m -> m.getAssetType()==AssetType.EQUITY).toList();
        var etf = rows.stream().filter(m -> m.getAssetType()==AssetType.ETF).toList();
        Instant now = Instant.now();
        Market equityStatus;
        if (lease.universeLoadedAt()==null) equityStatus = lease.active(now) || (bootstrapEnabled && lease.owner()==null)
                ? market("INITIALIZING",equity.size(),"CANONICAL_BOOTSTRAP_IN_PROGRESS")
                : market("BLOCKED",equity.size(),"EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE");
        else if (equity.isEmpty()) equityStatus=market("BLOCKED",0,"EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE");
        else if (!valid(equity,byId)) equityStatus=market("BLOCKED",equity.size(),"EQUITY_CANONICAL_IDENTITY_INVALID");
        else equityStatus=new Market("READY",equity.size(),List.of());
        boolean initializationAllowed="READY".equals(equityStatus.status());
        boolean validEtfs=!etf.isEmpty() && valid(etf,byId);
        String digest = validEtfs ? RadarCanonicalIdentity.digest(etf.stream()
                .map(m -> RadarCanonicalIdentity.key(m.getIsin(),m.getPrimarySymbol())).toList()) : null;
        // Expected count/digest are written only by a fully committed initialization. A later
        // source outage does not erase that evidence or reclassify established equities.
        boolean classificationProved=validEtfs && state.expectedCount()>0
                && state.expectedCount()==etf.size() && Objects.equals(digest,state.digest());
        Market etfStatus;
        if ("RUNNING".equals(state.status())) etfStatus = lease.active(now) && Objects.equals(lease.owner(),state.owner())
                ? market("INITIALIZING",etf.size(),"ETF_INITIALIZATION_IN_PROGRESS")
                : market("FAILED",etf.size(),"ETF_INITIALIZATION_INTERRUPTED");
        else if ("FAILED".equals(state.status())) etfStatus=market("FAILED",etf.size(),safeFailure(state.outcomeCode()));
        else if (!"COMPLETED".equals(state.status())) etfStatus=market("BLOCKED",etf.size(),etf.isEmpty()?"ETF_CANONICAL_UNIVERSE_EMPTY":"ETF_INITIALIZATION_REQUIRED");
        else if (!validEtfs) etfStatus=market("BLOCKED",etf.size(),"ETF_CANONICAL_IDENTITY_INVALID");
        else {
            etfStatus = classificationProved
                    ? new Market("READY",etf.size(),List.of()) : market("BLOCKED",etf.size(),"ETF_CANONICAL_SNAPSHOT_MISMATCH");
        }
        if (initializationAllowed && "RUNNING".equals(state.status())) equityStatus="INITIALIZING".equals(etfStatus.status())
                ? market("INITIALIZING",equity.size(),"ETF_INITIALIZATION_IN_PROGRESS")
                : market("FAILED",equity.size(),"ETF_INITIALIZATION_INTERRUPTED");
        else if (initializationAllowed && !classificationProved)
            equityStatus=market("BLOCKED",equity.size(),"EQUITY_ETF_CLASSIFICATION_REQUIRED");
        return new Readiness(equityStatus,etfStatus,initializationAllowed);
    }
    private static boolean valid(List<InstrumentMasterEntity> rows,Map<UUID,List<InstrumentProviderMappingEntity>> byId) {
        Set<String> isins=new HashSet<>(),symbols=new HashSet<>();
        return rows.stream().allMatch(m -> isins.add(m.getIsin()) && symbols.add(m.getPrimarySymbol())
                && RadarCanonicalIdentity.valid(m,byId.getOrDefault(m.getInstrumentId(),List.of())));
    }
    private static String safeFailure(String code) {
        return Set.of("ETF_OFFICIAL_SOURCE_UNAVAILABLE","ETF_SECURITY_MASTER_UNAVAILABLE","ETF_OFFICIAL_IDENTITY_INVALID","ETF_OFFICIAL_IDENTITY_CONFLICT","ETF_CANONICAL_IDENTITY_INVALID","ETF_INITIALIZATION_FAILED").contains(String.valueOf(code))
                ? code : "ETF_INITIALIZATION_FAILED";
    }
    private static Market market(String status,int count,String code) {
        String message = switch(code) {
            case "CANONICAL_BOOTSTRAP_IN_PROGRESS" -> "Official NSE canonical universe import is in progress.";
            case "EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE" -> "A completed official NSE canonical universe import is required.";
            case "EQUITY_CANONICAL_IDENTITY_INVALID" -> "One or more Equity canonical identities lack exact verified NSE mappings.";
            case "EQUITY_ETF_CLASSIFICATION_REQUIRED" -> "An administrator must complete official ETF classification before Equity Radar can run.";
            case "ETF_INITIALIZATION_REQUIRED" -> "An administrator must initialize the official NSE ETF universe.";
            case "ETF_CANONICAL_UNIVERSE_EMPTY" -> "The ETF canonical universe is empty; an administrator must initialize the official NSE ETF universe.";
            case "ETF_INITIALIZATION_IN_PROGRESS" -> "Official NSE ETF initialization is in progress.";
            case "ETF_INITIALIZATION_INTERRUPTED" -> "The previous ETF initialization lost its lease; an administrator may retry.";
            case "ETF_OFFICIAL_SOURCE_UNAVAILABLE" -> "Both official NSE sources must be available; an administrator may retry.";
            case "ETF_SECURITY_MASTER_UNAVAILABLE" -> "The official NSE security master is unavailable; an administrator may retry.";
            case "ETF_OFFICIAL_IDENTITY_INVALID" -> "Official NSE identity data is malformed or duplicated; initialization was rejected.";
            case "ETF_OFFICIAL_IDENTITY_CONFLICT" -> "Official NSE identity data is malformed, ambiguous or conflicting; initialization was rejected.";
            case "ETF_CANONICAL_IDENTITY_INVALID" -> "One or more ETF canonical identities lack exact verified NSE mappings.";
            case "ETF_CANONICAL_SNAPSHOT_MISMATCH" -> "The canonical ETF universe differs from the last completed official initialization.";
            default -> "ETF initialization failed; an administrator may retry after investigation.";
        };
        boolean retryable = Set.of("CANONICAL_BOOTSTRAP_IN_PROGRESS","ETF_INITIALIZATION_IN_PROGRESS",
                "ETF_INITIALIZATION_INTERRUPTED","ETF_OFFICIAL_SOURCE_UNAVAILABLE","ETF_SECURITY_MASTER_UNAVAILABLE","ETF_INITIALIZATION_FAILED").contains(code);
        return new Market(status,count,List.of(new Code(code,message,retryable)));
    }
    public record Readiness(Market equity,Market etf,boolean etf_initialization_allowed) {
        public Readiness(Market equity,Market etf) { this(equity,etf,false); }
    }
    public record Market(String status,int canonical_count,List<Code> codes) {}
    public record Code(String code,String message,boolean retryable) {}
}
