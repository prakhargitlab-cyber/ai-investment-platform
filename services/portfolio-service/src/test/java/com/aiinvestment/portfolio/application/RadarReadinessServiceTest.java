package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.*;
import com.aiinvestment.shared.domain.AssetType;
import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import java.math.BigDecimal;
import java.time.Instant;
import java.util.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

/** Pure mocks and synthetic persisted records; no providers, application startup or database. */
class RadarReadinessServiceTest {
    final CanonicalIdentityBootstrapStore bootstrap=mock(CanonicalIdentityBootstrapStore.class);
    final RadarInitializationStore initialization=mock(RadarInitializationStore.class);
    final InstrumentMasterRepository masters=mock(InstrumentMasterRepository.class);
    final InstrumentProviderMappingRepository mappings=mock(InstrumentProviderMappingRepository.class);
    final RadarReadinessService service=new RadarReadinessService(bootstrap,initialization,masters,mappings);
    final InstrumentMasterEntity equity=master("INE009A01021","EQUITY",AssetType.EQUITY);
    final InstrumentMasterEntity etf=master("INF204KB14I2","NIFTYBEES",AssetType.ETF);

    @BeforeEach void defaults() {
        when(bootstrap.lease()).thenReturn(lease("other",false,true));
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("NOT_STARTED",null,0,null,"ETF_INITIALIZATION_REQUIRED"));
        when(masters.findByCountryIgnoreCaseAndPrimaryExchangeIgnoreCaseAndStatusIgnoreCase("IN","NSE","ACTIVE")).thenReturn(List.of());
    }
    @Test void freshDatabaseIsBlockedAndHasNoSideEffects() {
        when(bootstrap.lease()).thenReturn(lease("none",false,false));
        var result=service.readiness();
        assertThat(result.equity().status()).isEqualTo("BLOCKED");
        assertThat(result.etf().canonical_count()).isZero();
        assertThat(result.etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_CANONICAL_UNIVERSE_EMPTY");
        verify(bootstrap).lease(); verifyNoMoreInteractions(bootstrap);
        verify(initialization).state(); verifyNoMoreInteractions(initialization);
        verifyNoInteractions(mappings);
    }
    @Test void activeCanonicalImportIsInitializingUntilCompletion() {
        when(bootstrap.lease()).thenReturn(lease("import",true,false));
        assertThat(service.readiness().equity().status()).isEqualTo("INITIALIZING");
    }
    @Test void freshScheduledInitialDelayIsInitializingOnlyWhenBootstrapEnabled() {
        when(bootstrap.lease()).thenReturn(lease(null,false,false));
        assertThat(service.readiness().equity().status()).isEqualTo("INITIALIZING");
        org.springframework.test.util.ReflectionTestUtils.setField(service,"bootstrapEnabled",false);
        assertThat(service.readiness().equity().status()).isEqualTo("BLOCKED");
    }
    @Test void nonemptyEtfSubsetNeverBecomesReadyWithoutCompleteSnapshot() {
        rows(equity,etf);
        var result=service.readiness();
        assertThat(result.equity().status()).isEqualTo("BLOCKED");
        assertThat(result.equity().codes()).extracting(RadarReadinessService.Code::code).containsExactly("EQUITY_ETF_CLASSIFICATION_REQUIRED");
        assertThat(result.etf_initialization_allowed()).isTrue();
        assertThat(result.etf().status()).isEqualTo("BLOCKED");
        assertThat(result.etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_INITIALIZATION_REQUIRED");
    }
    @Test void completedSnapshotSurvivesServiceRestartAndYahooMappingLease() {
        rows(equity,etf); completed(List.of(etf));
        when(bootstrap.lease()).thenReturn(lease("yahoo-worker",true,true));
        var restarted=new RadarReadinessService(bootstrap,initialization,masters,mappings).readiness();
        assertThat(restarted.equity().status()).isEqualTo("READY");
        assertThat(restarted.etf().status()).isEqualTo("READY");
        assertThat(restarted.etf().codes()).isEmpty();
    }
    @Test void completed359SnapshotIsReadyEvenWhenAnOldOutcomeCodeRemains() {
        var etfs=synthetic359Etfs();
        var all=new ArrayList<>(etfs); all.add(equity);
        rows(all.toArray(InstrumentMasterEntity[]::new));
        when(initialization.state()).thenReturn(new RadarInitializationStore.State(
                "COMPLETED","previous-owner",359,SYNTHETIC_359_DIGEST,"ETF_SECURITY_MASTER_UNAVAILABLE"));

        var result=service.readiness();

        assertThat(result.equity()).isEqualTo(new RadarReadinessService.Market("READY",1,List.of()));
        assertThat(result.etf()).isEqualTo(new RadarReadinessService.Market("READY",359,List.of()));
        assertThat(result.etf_initialization_allowed()).isTrue();
        verify(initialization).state(); verifyNoMoreInteractions(initialization);
        verify(bootstrap).lease(); verifyNoMoreInteractions(bootstrap);
    }
    @Test void deletedCandidateAfterInitializationBlocksReadiness() {
        rows(equity,etf);
        var second=master("INF732E01045","JUNIORBEES",AssetType.ETF);
        completed(List.of(etf,second));
        assertThat(service.readiness().etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_CANONICAL_SNAPSHOT_MISMATCH");
        assertThat(service.readiness().equity().status()).isEqualTo("BLOCKED");
    }
    @Test void sameCountDifferentIdentityDoesNotPassSnapshot() {
        rows(equity,etf);
        completed(List.of(master("INF732E01045","JUNIORBEES",AssetType.ETF)));
        assertThat(service.readiness().etf().status()).isEqualTo("BLOCKED");
    }
    @Test void runningInitializerRequiresLiveMatchingOwner() {
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("RUNNING","initializer",0,null,"ETF_INITIALIZATION_IN_PROGRESS"));
        when(bootstrap.lease()).thenReturn(lease("initializer",true,true));
        assertThat(service.readiness().etf().status()).isEqualTo("INITIALIZING");
        when(bootstrap.lease()).thenReturn(lease("other",true,true));
        assertThat(service.readiness().etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_INITIALIZATION_INTERRUPTED");
        when(bootstrap.lease()).thenReturn(lease("initializer",false,true));
        assertThat(service.readiness().etf().status()).isEqualTo("FAILED");
    }
    @ParameterizedTest @ValueSource(strings={"ETF_SECURITY_MASTER_UNAVAILABLE","ETF_OFFICIAL_SOURCE_UNAVAILABLE","ETF_OFFICIAL_IDENTITY_INVALID","ETF_OFFICIAL_IDENTITY_CONFLICT"})
    void durableFailureExposesOnlySafeCode(String code) {
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("FAILED","old",0,null,code));
        assertThat(service.readiness().etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly(code);
    }
    @Test void arbitraryStoredFailureCannotReachResponse() {
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("FAILED","old",0,null,"untrusted diagnostic payload"));
        assertThat(service.readiness().etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_INITIALIZATION_FAILED");
        assertThat(service.readiness().toString()).doesNotContain("untrusted");
    }
    @ParameterizedTest @ValueSource(strings={"MISSING","INVALID","WRONG_ISIN","WRONG_SYMBOL","WRONG_CURRENCY","WRONG_EXCHANGE","BROKER_ONLY","DUPLICATE"})
    void everyEtfNeedsExactTrustedNseMapping(String variant) {
        rows(equity,etf); completed(List.of(etf));
        var etfMapping=new InstrumentProviderMappingEntity(UUID.randomUUID(),etf.getInstrumentId(),"NSE",
                variant.equals("WRONG_SYMBOL")?"OTHER":"NIFTYBEES",variant.equals("WRONG_ISIN")?"INF732E01045":"INF204KB14I2",
                variant.equals("WRONG_EXCHANGE")?"BSE":"NSE",variant.equals("WRONG_CURRENCY")?"USD":"INR",
                variant.equals("INVALID")?"INVALID":"VERIFIED",variant.equals("BROKER_ONLY")?"BROKER_IMPORT_IDENTITY":"NSE_OFFICIAL_ETF_BOOTSTRAP",BigDecimal.ONE,Instant.now());
        var list=new ArrayList<InstrumentProviderMappingEntity>(); list.add(mapping(equity));
        if (!variant.equals("MISSING")) list.add(etfMapping);
        if (variant.equals("DUPLICATE")) list.add(etfMapping);
        when(mappings.findByInstrumentIdIn(anyCollection())).thenReturn(list);
        assertThat(service.readiness().etf().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_CANONICAL_IDENTITY_INVALID");
    }
    @Test void invalidCheckDigitDoesNotPassReadiness() {
        assertThat(RadarCanonicalIdentity.validIsin("INF204KB14I2")).isTrue();
        assertThat(RadarCanonicalIdentity.validIsin("INF204KB14I3")).isFalse();
        assertThat(RadarCanonicalIdentity.validIsin(null)).isFalse();
    }
    @Test void invalidEquityMappingBlocksOnlyEquity() {
        rows(equity,etf); completed(List.of(etf));
        when(mappings.findByInstrumentIdIn(anyCollection())).thenReturn(List.of(mapping(etf)));
        assertThat(service.readiness().equity().codes()).extracting(RadarReadinessService.Code::code).containsExactly("EQUITY_CANONICAL_IDENTITY_INVALID");
        assertThat(service.readiness().etf().status()).isEqualTo("READY");
        assertThat(service.readiness().etf_initialization_allowed()).isFalse();
    }
    @Test void previousVerifiedClassificationKeepsEquityReadyAfterLaterSourceOutage() {
        rows(equity,etf); completed(List.of(etf));
        var completed=initialization.state();
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("FAILED","refresh",completed.expectedCount(),completed.digest(),"ETF_SECURITY_MASTER_UNAVAILABLE"));
        var result=service.readiness();
        assertThat(result.equity().status()).isEqualTo("READY"); assertThat(result.etf().status()).isEqualTo("FAILED");
        assertThat(result.etf_initialization_allowed()).isTrue();
    }
    @Test void firstEtfInitializationReportsEquityInitializingButPermitsOperatorAdmission() {
        rows(equity);
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("RUNNING","initializer",0,null,"ETF_INITIALIZATION_IN_PROGRESS"));
        when(bootstrap.lease()).thenReturn(lease("initializer",true,true));
        var result=service.readiness();
        assertThat(result.equity().status()).isEqualTo("INITIALIZING"); assertThat(result.etf_initialization_allowed()).isTrue();
    }
    @Test void deliberateRefreshTemporarilyBlocksEquityEvenWithPreviousClassification() {
        rows(equity,etf); completed(List.of(etf));
        var previous=initialization.state();
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("RUNNING","refresh",previous.expectedCount(),previous.digest(),"ETF_INITIALIZATION_IN_PROGRESS"));
        when(bootstrap.lease()).thenReturn(lease("refresh",true,true));
        assertThat(service.readiness().equity().status()).isEqualTo("INITIALIZING");
        when(bootstrap.lease()).thenReturn(lease("refresh",false,true));
        assertThat(service.readiness().equity().codes()).extracting(RadarReadinessService.Code::code).containsExactly("ETF_INITIALIZATION_INTERRUPTED");
        assertThat(service.readiness().equity().status()).isEqualTo("FAILED");
    }
    void rows(InstrumentMasterEntity... rows) {
        when(masters.findByCountryIgnoreCaseAndPrimaryExchangeIgnoreCaseAndStatusIgnoreCase("IN","NSE","ACTIVE")).thenReturn(List.of(rows));
        when(mappings.findByInstrumentIdIn(anyCollection())).thenReturn(Arrays.stream(rows).map(RadarReadinessServiceTest::mapping).toList());
    }
    void completed(List<InstrumentMasterEntity> etfs) {
        var digest=RadarCanonicalIdentity.digest(etfs.stream().map(m -> RadarCanonicalIdentity.key(m.getIsin(),m.getPrimarySymbol())).toList());
        when(initialization.state()).thenReturn(new RadarInitializationStore.State("COMPLETED","old",etfs.size(),digest,"ETF_INITIALIZATION_COMPLETED"));
    }
    static InstrumentMasterEntity master(String isin,String symbol,AssetType type) {
        return new InstrumentMasterEntity(UUID.randomUUID(),isin,"Synthetic fixture",type,"INR","IN","NSE",symbol,"ACTIVE",Instant.now());
    }
    static InstrumentProviderMappingEntity mapping(InstrumentMasterEntity master) {
        return new InstrumentProviderMappingEntity(UUID.randomUUID(),master.getInstrumentId(),"NSE",master.getPrimarySymbol(),master.getIsin(),"NSE","INR","VERIFIED","NSE_OFFICIAL_ETF_BOOTSTRAP",BigDecimal.ONE,Instant.now());
    }
    static CanonicalIdentityBootstrapStore.Lease lease(String owner,boolean active,boolean loaded) {
        return new CanonicalIdentityBootstrapStore.Lease(owner,active?Instant.now().plusSeconds(300):Instant.EPOCH,loaded?Instant.now():null);
    }
    // Synthetic identities only. Digest independently calculated from the fixed 359 sorted ISIN:symbol lines.
    static final String SYNTHETIC_359_DIGEST="5548321700dd2abe87c5c0741ce005a86ca69c3284722cd9f0bca0249ddcc2e0";
    static List<InstrumentMasterEntity> synthetic359Etfs() {
        var result=new ArrayList<InstrumentMasterEntity>();
        for (int index=1;index<=359;index++) {
            String stem=String.format(Locale.ROOT,"INF%08d",index);
            String isin=java.util.stream.IntStream.range(0,10).mapToObj(d -> stem+d)
                    .filter(RadarCanonicalIdentity::validIsin).findFirst().orElseThrow();
            result.add(master(isin,String.format(Locale.ROOT,"FIXTURE%04d",index),AssetType.ETF));
        }
        return result;
    }
}
