package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.*;
import com.aiinvestment.shared.domain.AssetType;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.time.Instant;
import java.util.*;
import java.util.stream.Collectors;

/** One fenced transaction: no partially published canonical ETF universe on failure. */
@Service
public class NseEtfInitializationTransaction {
    private final CanonicalIdentityBootstrapStore lease;
    private final RadarInitializationStore state;
    private final AuthoritativeAssetTypeReclassificationService reclassification;
    private final NseEtfUniverseBootstrapService bootstrap;
    private final InstrumentMasterRepository masters;
    private final InstrumentProviderMappingRepository mappings;
    public NseEtfInitializationTransaction(CanonicalIdentityBootstrapStore lease, RadarInitializationStore state,
            AuthoritativeAssetTypeReclassificationService reclassification, NseEtfUniverseBootstrapService bootstrap,
            InstrumentMasterRepository masters, InstrumentProviderMappingRepository mappings) {
        this.lease=lease; this.state=state; this.reclassification=reclassification; this.bootstrap=bootstrap; this.masters=masters; this.mappings=mappings;
    }
    @Transactional
    public NseEtfInitializationService.Result apply(String owner, List<NseEtfListingValidation.Candidate> candidates) {
        lease.lockOwnedLease(owner,Instant.now());
        int created=0, reclassified=0, existing=0;
        for (var row : candidates) {
            if (masters.findByNormalizedIsin(row.isin()).isEmpty()) {
                bootstrap.provisionValidatedMissingEtf(row);
                created++;
                continue;
            }
            var result = reclassification.initializeVerifiedEtf(row);
            switch (result.outcome()) {
                case "CREATED" -> created++;
                case "RECLASSIFIED" -> reclassified++;
                default -> existing++;
            }
        }
        // Exact equality also blocks unapproved extra ETF identities, not just missing candidates.
        var current = masters.findByCountryIgnoreCaseAndPrimaryExchangeIgnoreCaseAndStatusIgnoreCase("IN","NSE","ACTIVE")
                .stream().filter(m -> m.getAssetType()==AssetType.ETF).toList();
        var byId = current.isEmpty() ? Map.<UUID,List<InstrumentProviderMappingEntity>>of()
                : mappings.findByInstrumentIdIn(current.stream().map(InstrumentMasterEntity::getInstrumentId).toList())
                        .stream().collect(Collectors.groupingBy(InstrumentProviderMappingEntity::getInstrumentId));
        String expected = RadarCanonicalIdentity.digest(candidates.stream()
                .map(c -> RadarCanonicalIdentity.key(c.isin(),c.symbol())).toList());
        String actual = RadarCanonicalIdentity.digest(current.stream()
                .map(m -> RadarCanonicalIdentity.key(m.getIsin(),m.getPrimarySymbol())).toList());
        if (current.size()!=candidates.size() || !expected.equals(actual)
                || current.stream().anyMatch(m -> !RadarCanonicalIdentity.valid(m,byId.getOrDefault(m.getInstrumentId(),List.of()))))
            throw new IllegalStateException("ETF_CANONICAL_IDENTITY_INVALID");
        state.completed(owner,candidates.size(),expected,Instant.now());
        return new NseEtfInitializationService.Result("COMPLETED","ETF_INITIALIZATION_COMPLETED",candidates.size(),created,reclassified,existing);
    }
}
