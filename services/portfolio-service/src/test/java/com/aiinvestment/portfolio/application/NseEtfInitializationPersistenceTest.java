package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.*;
import com.aiinvestment.shared.domain.AssetType;
import com.aiinvestment.portfolio.api.RadarReadinessController;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.*;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ContextConfiguration;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import java.math.BigDecimal;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

/** Embedded, randomly named H2 only; no component scan/startup scheduler or external datasource.
 * Official source responses below are synthetic. NOT live NSE verification. */
@DataJpaTest(showSql=false,properties={"spring.flyway.enabled=false","spring.jpa.hibernate.ddl-auto=create-drop",
        "spring.jpa.properties.hibernate.default_schema=PUBLIC","spring.jpa.show-sql=false"})
@AutoConfigureTestDatabase(replace=AutoConfigureTestDatabase.Replace.ANY)
@ContextConfiguration(classes=NseEtfInitializationPersistenceTest.Config.class)
@Transactional(propagation=Propagation.NOT_SUPPORTED)
class NseEtfInitializationPersistenceTest {
    // Explicit lite configuration: production's broad ComponentScan must not discover test fixtures.
    @EntityScan(basePackageClasses=InstrumentMasterEntity.class)
    @EnableJpaRepositories(basePackageClasses=InstrumentMasterRepository.class)
    @Import({InstrumentMasterService.class,AuthoritativeAssetTypeReclassificationService.class,NseEtfUniverseBootstrapService.class,
            NseEtfInitializationService.class,NseEtfInitializationTransaction.class,CanonicalIdentityBootstrapStore.class,
            RadarInitializationStore.class,RadarReadinessService.class})
    static class Config {}
    @MockBean NseOfficialEtfSecurityList officialEtfs;
    @MockBean NseOfficialSecurityMaster officialSecurities;
    @Autowired NseEtfInitializationService initialization;
    @Autowired RadarReadinessService readiness;
    @Autowired CanonicalIdentityBootstrapStore lease;
    @Autowired RadarInitializationStore state;
    @Autowired InstrumentMasterRepository masters;
    @Autowired InstrumentProviderMappingRepository mappings;
    @Autowired JdbcTemplate jdbc;

    @BeforeEach void setup() {
        assertThat(jdbc.queryForObject("select h2version()",String.class)).isNotBlank();
        jdbc.execute("CREATE SCHEMA IF NOT EXISTS portfolio");
        jdbc.execute("CREATE TABLE IF NOT EXISTS portfolio.canonical_identity_bootstrap(region VARCHAR(16) PRIMARY KEY,lease_owner VARCHAR(64),lease_until TIMESTAMP WITH TIME ZONE NOT NULL,universe_loaded_at TIMESTAMP WITH TIME ZONE,reference_loaded_at TIMESTAMP WITH TIME ZONE)");
        jdbc.execute("CREATE TABLE IF NOT EXISTS portfolio.radar_initialization_state(market VARCHAR(16) PRIMARY KEY,status VARCHAR(24) NOT NULL,attempt_owner VARCHAR(64),expected_count INTEGER NOT NULL DEFAULT 0,identity_digest VARCHAR(64),outcome_code VARCHAR(80) NOT NULL,source_etf_count INTEGER NOT NULL DEFAULT 0,source_security_count INTEGER NOT NULL DEFAULT 0,validation_reason VARCHAR(32),started_at TIMESTAMP WITH TIME ZONE,completed_at TIMESTAMP WITH TIME ZONE)");
        jdbc.update("DELETE FROM portfolio.radar_initialization_state"); jdbc.update("DELETE FROM portfolio.canonical_identity_bootstrap");
        jdbc.update("INSERT INTO portfolio.canonical_identity_bootstrap(region,lease_until,universe_loaded_at) VALUES ('INDIA',?,?)",Timestamp.from(Instant.EPOCH),Timestamp.from(Instant.now()));
        jdbc.update("INSERT INTO portfolio.radar_initialization_state(market,status,outcome_code) VALUES ('ETF','NOT_STARTED','ETF_INITIALIZATION_REQUIRED')");
        mappings.deleteAll(); masters.deleteAll(); reset(officialEtfs,officialSecurities);
        when(officialEtfs.listAll()).thenReturn(List.of(NseEtfInitializationServiceTest.ETF));
        when(officialSecurities.listedEquities()).thenReturn(List.of(NseEtfInitializationServiceTest.EQUITY));
    }
    @Test void officialInitializationPreservesExistingUuidIsinAndAllMappingsAndOtherEquities() {
        var existing=save("INF204KB14I2","NIFTYBEES",AssetType.EQUITY);
        var equity=save("INE009A01021","EQUITY",AssetType.EQUITY);
        var provider=new InstrumentProviderMappingEntity(UUID.randomUUID(),existing.getInstrumentId(),"YAHOO_FINANCE","NIFTYBEES.NS","NIFTYBEES.NS","NSE","INR","VERIFIED","SYNTHETIC_TEST_ONLY",BigDecimal.ONE,Instant.now());
        mappings.saveAndFlush(provider);
        var beforeMappings=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_provider_mappings ORDER BY mapping_id");
        var beforeEquity=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master WHERE instrument_id=?",equity.getInstrumentId());
        var first=initialization.initialize();
        assertThat(first.status()).isEqualTo("COMPLETED"); assertThat(first.reclassified()).isEqualTo(1);
        var changed=masters.findById(existing.getInstrumentId()).orElseThrow();
        assertThat(changed.getIsin()).isEqualTo(existing.getIsin()); assertThat(changed.getPrimarySymbol()).isEqualTo(existing.getPrimarySymbol());
        assertThat(changed.getAssetType()).isEqualTo(AssetType.ETF);
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_provider_mappings ORDER BY mapping_id")).isEqualTo(beforeMappings);
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master WHERE instrument_id=?",equity.getInstrumentId())).isEqualTo(beforeEquity);
        var beforeMasters=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master ORDER BY instrument_id");
        var retry=initialization.initialize();
        assertThat(retry.status()).isEqualTo("COMPLETED"); assertThat(retry.existing()).isEqualTo(1); assertThat(retry.reclassified()).isZero();
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master ORDER BY instrument_id")).isEqualTo(beforeMasters);
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_provider_mappings ORDER BY mapping_id")).isEqualTo(beforeMappings);
        assertThat(readiness.readiness().etf().status()).isEqualTo("READY");
        verify(officialEtfs,times(2)).listAll(); verify(officialSecurities,times(2)).listedEquities();
    }
    @Test void failureRollsBackAllNewRowsAndReclassificationsAndRecordsSafeFailure() {
        var etf=save("INF204KB14I2","NIFTYBEES",AssetType.EQUITY);
        var conflict=save("INF732E01045","JUNIORBEES",AssetType.EQUITY);
        mappings.deleteAll(mappings.findByInstrumentId(conflict.getInstrumentId()));
        when(officialEtfs.listAll()).thenReturn(List.of(NseEtfInitializationServiceTest.ETF,
                new NseOfficialEtfSecurityList.Listing("HDFCNEXT50","INF179KC1HS2","Synthetic new ETF",null),
                new NseOfficialEtfSecurityList.Listing("JUNIORBEES","INF732E01045","Synthetic conflicting ETF",null)));
        var beforeMasters=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master ORDER BY instrument_id");
        var beforeMappings=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_provider_mappings ORDER BY mapping_id");
        var result=initialization.initialize();
        assertThat(result.status()).isEqualTo("FAILED");
        assertThat(result.code()).isEqualTo("ETF_CANONICAL_IDENTITY_INVALID");
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master ORDER BY instrument_id")).isEqualTo(beforeMasters);
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_provider_mappings ORDER BY mapping_id")).isEqualTo(beforeMappings);
        assertThat(state.state().status()).isEqualTo("FAILED");
        assertThat(masters.findById(etf.getInstrumentId()).orElseThrow().getAssetType()).isEqualTo(AssetType.EQUITY);
    }
    @Test void missingEtfUsesExistingBootstrapCreationPathAndNoSecondSourceFetch() {
        save("INE009A01021","EQUITY",AssetType.EQUITY);
        var result=initialization.initialize();
        assertThat(result.status()).isEqualTo("COMPLETED"); assertThat(result.created()).isEqualTo(1);
        var etf=masters.findByNormalizedIsin("INF204KB14I2").orElseThrow();
        assertThat(etf.getAssetType()).isEqualTo(AssetType.ETF);
        assertThat(mappings.findByInstrumentId(etf.getInstrumentId())).singleElement().satisfies(m ->
                assertThat(m.getResolutionSource()).isEqualTo("NSE_OFFICIAL_ETF_BOOTSTRAP"));
        verify(officialEtfs).listAll(); verify(officialSecurities).listedEquities();
    }
    @Test void snapshotPersistsAcrossReadinessInstancesAndMissingRowsAreDetected() {
        save("INE009A01021","EQUITY",AssetType.EQUITY);
        assertThat(initialization.initialize().status()).isEqualTo("COMPLETED");
        clearInvocations(officialEtfs,officialSecurities);
        var restarted=new RadarReadinessService(lease,state,masters,mappings);
        assertThat(restarted.readiness().etf().status()).isEqualTo("READY");
        var etf=masters.findByNormalizedIsin("INF204KB14I2").orElseThrow();
        mappings.deleteAll(mappings.findByInstrumentId(etf.getInstrumentId())); masters.deleteById(etf.getInstrumentId());
        assertThat(restarted.readiness().etf().status()).isEqualTo("BLOCKED");
        verifyNoInteractions(officialEtfs,officialSecurities);
    }
    @Test void completed359SnapshotStaysReadyInHttpResponseDespitePastResearchCycleFailures() throws Exception {
        var etfs=RadarReadinessServiceTest.synthetic359Etfs();
        var all=new ArrayList<>(etfs); all.add(RadarReadinessServiceTest.master("INE009A01021","EQUITY",AssetType.EQUITY));
        masters.saveAllAndFlush(all);
        mappings.saveAllAndFlush(all.stream().map(RadarReadinessServiceTest::mapping).toList());
        jdbc.update("UPDATE portfolio.radar_initialization_state SET status='COMPLETED',expected_count=359,identity_digest=?,outcome_code='ETF_INITIALIZATION_COMPLETED' WHERE market='ETF'",
                RadarReadinessServiceTest.SYNTHETIC_359_DIGEST);
        // Research-cycle failures are separate persisted evidence, never initialization state.
        jdbc.execute("CREATE SCHEMA IF NOT EXISTS research");
        jdbc.execute("CREATE TABLE IF NOT EXISTS research.global_opportunity_cycle_run(cycle_id VARCHAR(36) PRIMARY KEY,market VARCHAR(16),status VARCHAR(24),error_code VARCHAR(80))");
        jdbc.update("INSERT INTO research.global_opportunity_cycle_run VALUES (?,?,?,?)",UUID.randomUUID().toString(),"ETF","FAILED","ETF_CANONICAL_UNIVERSE_EMPTY");
        var previousCycles=jdbc.queryForList("SELECT * FROM research.global_opportunity_cycle_run");
        var beforeState=jdbc.queryForList("SELECT * FROM portfolio.radar_initialization_state");
        var apply=mock(NseEtfUniverseApplyService.class);
        var mvc=org.springframework.test.web.servlet.setup.MockMvcBuilders
                .standaloneSetup(new RadarReadinessController(readiness,apply)).build();

        mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                .get("/api/v1/market-universe/india/radars/readiness")
                .header("X-AIP-User-Id","00000000-0000-0000-0000-000000000777")
                .header("X-AIP-User-Issuer","test").header("X-AIP-User-Subject","synthetic-reader")
                .header("X-AIP-User-Roles","USER"))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.status().isOk())
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath("$.equity.status").value("READY"))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath("$.etf.status").value("READY"))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath("$.etf.canonical_count").value(359))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath("$.etf.codes").isEmpty());
        assertThat(jdbc.queryForList("SELECT * FROM portfolio.radar_initialization_state")).isEqualTo(beforeState);
        assertThat(jdbc.queryForList("SELECT * FROM research.global_opportunity_cycle_run")).isEqualTo(previousCycles);
        verifyNoInteractions(officialEtfs,officialSecurities,apply);
    }
    @Test void officialSecurityOutagePersistsAcrossRestartWithoutMutation() {
        save("INF204KB14I2","NIFTYBEES",AssetType.EQUITY);
        var before=jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master");
        when(officialSecurities.listedEquities()).thenReturn(List.of());
        assertThat(initialization.initialize().code()).isEqualTo("ETF_SECURITY_MASTER_UNAVAILABLE");
        assertThat(jdbc.queryForList("SELECT * FROM PUBLIC.instrument_master")).isEqualTo(before);
        assertThat(new RadarReadinessService(lease,state,masters,mappings).readiness().etf().codes())
                .extracting(RadarReadinessService.Code::code).containsExactly("ETF_SECURITY_MASTER_UNAVAILABLE");
    }
    @Test void activeSchedulerLeasePreventsInitializerSourceCallsAndCanonicalWrites() {
        assertThat(lease.claim("scheduler",Instant.now())).isTrue();
        assertThat(initialization.initialize().status()).isEqualTo("BUSY");
        assertThat(masters.count()).isZero(); verifyNoInteractions(officialEtfs,officialSecurities);
        lease.release("scheduler");
    }
    @Test void actualConcurrentInitializationPreventsTickAcquisition() throws Exception {
        var entered=new CountDownLatch(1); var release=new CountDownLatch(1);
        when(officialEtfs.listAll()).thenAnswer(invocation -> {
            entered.countDown(); if (!release.await(5,TimeUnit.SECONDS)) throw new IllegalStateException("fixture timeout");
            return List.of(NseEtfInitializationServiceTest.ETF);
        });
        var nifty=mock(Nifty500ReferenceService.class); var instruments=mock(InstrumentMasterService.class);
        var reconciliation=mock(GlobalInstrumentReconciliationService.class);
        var tick=new CanonicalIdentityBootstrap(officialSecurities,nifty,instruments,reconciliation,lease);
        var executor=Executors.newSingleThreadExecutor();
        try {
            var pending=executor.submit(initialization::initialize);
            assertThat(entered.await(5,TimeUnit.SECONDS)).isTrue();
            tick.tick(); verifyNoInteractions(nifty,instruments,reconciliation,officialSecurities);
            release.countDown(); assertThat(pending.get(10,TimeUnit.SECONDS).status()).isEqualTo("COMPLETED");
        } finally { release.countDown(); tick.stop(); executor.shutdownNow(); }
    }
    @Test void staleOwnerCannotReleaseOrWriteAfterLeaseTakeover() {
        assertThat(lease.claim("first",Instant.now())).isTrue();
        jdbc.update("UPDATE portfolio.canonical_identity_bootstrap SET lease_until=?",Timestamp.from(Instant.EPOCH));
        assertThat(lease.claim("second",Instant.now())).isTrue();
        assertThatThrownBy(() -> lease.lockOwnedLease("first",Instant.now())).hasMessage("CANONICAL_BOOTSTRAP_OWNERSHIP_LOST");
        assertThatThrownBy(() -> lease.requireOwnership("first",Instant.now())).hasMessage("CANONICAL_BOOTSTRAP_OWNERSHIP_LOST");
        lease.release("first"); assertThat(lease.lease().owner()).isEqualTo("second"); assertThat(lease.lease().active(Instant.now())).isTrue();
    }
    InstrumentMasterEntity save(String isin,String symbol,AssetType type) {
        var master=masters.saveAndFlush(RadarReadinessServiceTest.master(isin,symbol,type));
        mappings.saveAndFlush(RadarReadinessServiceTest.mapping(master)); return master;
    }
}
