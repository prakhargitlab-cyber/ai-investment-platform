package com.aiinvestment.portfolio.application;

import org.springframework.stereotype.Service;
import java.time.Instant;
import java.util.*;

/** Explicit ADMIN initialization. Two bounded official reads, no Yahoo/research/provider enrichment. */
@Service
public class NseEtfInitializationService {
    private final CanonicalIdentityBootstrapStore lease;
    private final RadarInitializationStore state;
    private final NseOfficialEtfSecurityList etfs;
    private final NseOfficialSecurityMaster securities;
    private final NseEtfInitializationTransaction transaction;
    public NseEtfInitializationService(CanonicalIdentityBootstrapStore lease, RadarInitializationStore state,
            NseOfficialEtfSecurityList etfs, NseOfficialSecurityMaster securities, NseEtfInitializationTransaction transaction) {
        this.lease=lease; this.state=state; this.etfs=etfs; this.securities=securities; this.transaction=transaction;
    }
    public Result initialize() {
        String owner = UUID.randomUUID().toString();
        if (!lease.claim(owner,Instant.now())) return new Result("BUSY","CANONICAL_BOOTSTRAP_IN_PROGRESS",0,0,0,0);
        try {
            if (lease.lease().universeLoadedAt()==null)
                return new Result("BLOCKED","EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE",0,0,0,0);
            state.started(owner,Instant.now());
            final List<NseOfficialEtfSecurityList.Listing> listings;
            final List<NseOfficialSecurityMaster.Listing> master;
            try {
                listings = etfs.listAll();
                if (listings==null || listings.isEmpty())
                    throw new IllegalStateException("ETF_OFFICIAL_SOURCE_UNAVAILABLE");
            } catch (RuntimeException unavailable) {
                if ("NSE_ETF_LIST_INVALID".equals(unavailable.getMessage()))
                    return failed(owner,"ETF_OFFICIAL_IDENTITY_INVALID",0,0,"MALFORMED");
                return failed(owner,"ETF_OFFICIAL_SOURCE_UNAVAILABLE",0,0,null);
            }
            try {
                master = securities.listedEquities();
                if (master==null || master.isEmpty()) throw new IllegalStateException("ETF_SECURITY_MASTER_UNAVAILABLE");
            } catch (RuntimeException unavailable) { return failed(owner,"ETF_SECURITY_MASTER_UNAVAILABLE",listings.size(),0,null); }
            state.sources(owner,listings.size(),master.size());
            final List<NseEtfListingValidation.Candidate> validated;
            try { validated = validateSources(listings,master); }
            catch (RuntimeException invalid) {
                String reason = invalid instanceof ValidationFailure ? invalid.getMessage() : "MALFORMED";
                return failed(owner,Set.of("IV_CONFLICT","IDENTITY_CONFLICT").contains(reason)
                        ? "ETF_OFFICIAL_IDENTITY_CONFLICT" : "ETF_OFFICIAL_IDENTITY_INVALID",listings.size(),master.size(),reason);
            }
            try { return transaction.apply(owner,validated).sources(listings.size(),master.size()); }
            catch (RuntimeException failure) {
                String code = "ETF_CANONICAL_IDENTITY_INVALID".equals(failure.getMessage())
                        ? "ETF_CANONICAL_IDENTITY_INVALID" : "ETF_INITIALIZATION_FAILED";
                return failed(owner,code,listings.size(),master.size(),null);
            }
        } finally { lease.release(owner); }
    }
    private Result failed(String owner, String code,int etfs,int securities,String reason) {
        state.sources(owner,etfs,securities);
        state.failed(owner,code,reason,Instant.now());
        return new Result("FAILED",code,0,0,0,0,etfs,securities,reason);
    }
    static List<NseEtfListingValidation.Candidate> validateSources(List<NseOfficialEtfSecurityList.Listing> listings,
            List<NseOfficialSecurityMaster.Listing> master) {
        if (listings.isEmpty() || listings.size()>1000 || master.isEmpty() || master.size()>10000)
            throw new ValidationFailure("MALFORMED");
        for (var row : listings) {
            if (row==null || !exactIsin(row.isin()) || !exactSymbol(row.symbol()))
                throw new ValidationFailure("MALFORMED");
        }
        var validation = NseEtfListingValidation.validate(listings);
        if (!validation.malformed().isEmpty()) throw new ValidationFailure("MALFORMED");
        if (!validation.duplicates().isEmpty()) throw new ValidationFailure("DUPLICATE");
        Map<String,NseOfficialSecurityMaster.Listing> byIsin = new HashMap<>();
        Map<String,String> bySymbol = new HashMap<>();
        for (var row : master) {
            if (row==null || !exactIsin(row.isin()) || !exactSymbol(row.symbol())
                    || row.companyName()==null || row.companyName().isBlank() || row.series()==null || row.series().isBlank())
                throw new ValidationFailure("MALFORMED");
            if (byIsin.putIfAbsent(row.isin(),row)!=null || bySymbol.putIfAbsent(row.symbol(),row.isin())!=null)
                throw new ValidationFailure("DUPLICATE");
        }
        Set<String> symbols = new HashSet<>();
        for (var row : validation.accepted()) {
            if (!exactIsin(row.isin()) || !exactSymbol(row.symbol())) throw new ValidationFailure("MALFORMED");
            if (!symbols.add(row.symbol())) throw new ValidationFailure("DUPLICATE");
            var matching = byIsin.get(row.isin());
            if (matching!=null && "IV".equalsIgnoreCase(matching.series())) throw new ValidationFailure("IV_CONFLICT");
            if ((matching!=null && !row.symbol().equals(matching.symbol()))
                    || (bySymbol.containsKey(row.symbol()) && !row.isin().equals(bySymbol.get(row.symbol()))))
                throw new ValidationFailure("IDENTITY_CONFLICT");
        }
        return List.copyOf(validation.accepted());
    }
    private static boolean exactIsin(String value) {
        return RadarCanonicalIdentity.validIsin(value);
    }
    private static boolean exactSymbol(String value) {
        return value!=null && !value.isBlank() && value.equals(value.trim().toUpperCase(Locale.ROOT))
                && value.chars().noneMatch(Character::isISOControl);
    }
    private static final class ValidationFailure extends IllegalArgumentException {
        ValidationFailure(String reason) { super(reason); }
    }
    public record Result(String status,String code,int expected_count,int created,int reclassified,int existing,
                         int source_etf_count,int source_security_count,String validation_reason) {
        public Result(String status,String code,int expected_count,int created,int reclassified,int existing) {
            this(status,code,expected_count,created,reclassified,existing,0,0,null);
        }
        Result sources(int etfs,int securities) {
            return new Result(status,code,expected_count,created,reclassified,existing,etfs,securities,null);
        }
    }
}
