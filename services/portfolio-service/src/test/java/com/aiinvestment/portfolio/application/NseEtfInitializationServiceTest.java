package com.aiinvestment.portfolio.application;

import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import java.time.Instant;
import java.util.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

/** Synthetic official-shaped fixtures only. No network, DB, scheduler or market collection. */
class NseEtfInitializationServiceTest {
    final CanonicalIdentityBootstrapStore lease=mock(CanonicalIdentityBootstrapStore.class);
    final RadarInitializationStore state=mock(RadarInitializationStore.class);
    final NseOfficialEtfSecurityList etfs=mock(NseOfficialEtfSecurityList.class);
    final NseOfficialSecurityMaster securities=mock(NseOfficialSecurityMaster.class);
    final NseEtfInitializationTransaction transaction=mock(NseEtfInitializationTransaction.class);
    final NseEtfInitializationService service=new NseEtfInitializationService(lease,state,etfs,securities,transaction);
    static final NseOfficialEtfSecurityList.Listing ETF=new NseOfficialEtfSecurityList.Listing("NIFTYBEES","INF204KB14I2","Synthetic ETF",null);
    static final NseOfficialSecurityMaster.Listing EQUITY=new NseOfficialSecurityMaster.Listing("EQUITY","INE009A01021","Synthetic Equity","EQ");
    @BeforeEach void defaults() {
        when(lease.claim(anyString(),any())).thenReturn(true);
        when(lease.lease()).thenReturn(RadarReadinessServiceTest.lease("owner",true,true));
        when(etfs.listAll()).thenReturn(List.of(ETF));
        when(securities.listedEquities()).thenReturn(List.of(EQUITY));
        when(transaction.apply(anyString(),anyList())).thenReturn(new NseEtfInitializationService.Result("COMPLETED","ETF_INITIALIZATION_COMPLETED",1,1,0,0));
    }
    @Test void sharedLeaseContentionPreventsEverySourceCall() {
        when(lease.claim(anyString(),any())).thenReturn(false);
        assertThat(service.initialize().status()).isEqualTo("BUSY");
        verifyNoInteractions(etfs,securities,state,transaction); verify(lease,never()).release(anyString());
    }
    @Test void equityCanonicalImportMustFinishBeforeExplicitInitialization() {
        when(lease.lease()).thenReturn(RadarReadinessServiceTest.lease("owner",true,false));
        assertThat(service.initialize().status()).isEqualTo("BLOCKED");
        verifyNoInteractions(etfs,securities,state,transaction); verify(lease).release(anyString());
    }
    @Test void exactlyTwoBoundedOfficialCallsAndOneFencedTransaction() {
        var result=service.initialize();
        assertThat(result.status()).isEqualTo("COMPLETED");
        assertThat(result.source_etf_count()).isEqualTo(1); assertThat(result.source_security_count()).isEqualTo(1);
        verify(etfs,times(1)).listAll(); verify(securities,times(1)).listedEquities();
        verify(transaction,times(1)).apply(anyString(),argThat(rows -> rows.size()==1));
        verify(lease).release(anyString());
    }
    @Test void unavailableEtfSourceIsNotAuthoritativeAbsence() {
        when(etfs.listAll()).thenThrow(new IllegalStateException("untrusted provider body"));
        var result=service.initialize();
        assertThat(result.code()).isEqualTo("ETF_OFFICIAL_SOURCE_UNAVAILABLE");
        assertThat(result.toString()).doesNotContain("untrusted");
        verifyNoInteractions(securities,transaction); verify(state).failed(anyString(),eq(result.code()),isNull(),any());
    }
    @Test void unavailableSecurityMasterCannotPermitEtfCorrection() {
        when(securities.listedEquities()).thenReturn(List.of());
        var result=service.initialize();
        assertThat(result.code()).isEqualTo("ETF_SECURITY_MASTER_UNAVAILABLE");
        assertThat(result.source_etf_count()).isEqualTo(1); verifyNoInteractions(transaction);
    }
    @Test void parsedMalformedEtfFileIsIdentityFailureRatherThanProviderAbsence() {
        when(etfs.listAll()).thenThrow(new IllegalStateException("NSE_ETF_LIST_INVALID"));
        var result=service.initialize();
        assertThat(result.code()).isEqualTo("ETF_OFFICIAL_IDENTITY_INVALID");
        assertThat(result.validation_reason()).isEqualTo("MALFORMED");
        verifyNoInteractions(transaction,securities);
    }
    @ParameterizedTest @ValueSource(strings={"DUPLICATE_ISIN","DUPLICATE_SYMBOL","MALFORMED_DUPLICATE","BAD_CHECKSUM","EMPTY","TOO_MANY","LOWERCASE"})
    void invalidEtfSourceNeverReachesMutation(String variant) {
        List<NseOfficialEtfSecurityList.Listing> rows=switch(variant) {
            case "DUPLICATE_ISIN" -> List.of(ETF,ETF);
            case "DUPLICATE_SYMBOL" -> List.of(ETF,new NseOfficialEtfSecurityList.Listing("NIFTYBEES","INF732E01045","Other",null));
            case "MALFORMED_DUPLICATE" -> List.of(ETF,new NseOfficialEtfSecurityList.Listing("NIFTYBEES",ETF.isin(),"",null));
            case "BAD_CHECKSUM" -> List.of(new NseOfficialEtfSecurityList.Listing("NIFTYBEES","INF204KB14I3","ETF",null));
            case "LOWERCASE" -> List.of(new NseOfficialEtfSecurityList.Listing("NIFTYBEES",ETF.isin().toLowerCase(Locale.ROOT),"ETF",null));
            case "EMPTY" -> List.of();
            default -> Collections.nCopies(1001,ETF);
        };
        when(etfs.listAll()).thenReturn(rows);
        var result=service.initialize();
        assertThat(result.status()).isEqualTo("FAILED"); verifyNoInteractions(transaction);
        if (variant.startsWith("DUPLICATE")) assertThat(result.validation_reason()).isEqualTo("DUPLICATE");
        else if (!variant.equals("EMPTY")) assertThat(result.validation_reason()).isEqualTo("MALFORMED");
    }
    @ParameterizedTest @ValueSource(strings={"DUPLICATE","MALFORMED","IV_CONFLICT","SYMBOL_CONFLICT","ISIN_SYMBOL_CONFLICT"})
    void invalidSecurityMasterRejectsWholePass(String variant) {
        var rows=switch(variant) {
            case "DUPLICATE" -> List.of(EQUITY,EQUITY);
            case "MALFORMED" -> List.of(new NseOfficialSecurityMaster.Listing("EQUITY","bad","Equity","EQ"));
            case "IV_CONFLICT" -> List.of(new NseOfficialSecurityMaster.Listing(ETF.symbol(),ETF.isin(),"Vehicle","IV"));
            case "SYMBOL_CONFLICT" -> List.of(new NseOfficialSecurityMaster.Listing(ETF.symbol(),EQUITY.isin(),"Equity","EQ"));
            default -> List.of(new NseOfficialSecurityMaster.Listing("OTHER",ETF.isin(),"ETF","EQ"));
        };
        when(securities.listedEquities()).thenReturn(rows);
        var result=service.initialize();
        assertThat(result.status()).isEqualTo("FAILED"); verifyNoInteractions(transaction);
        assertThat(result.validation_reason()).isEqualTo(variant.contains("CONFLICT")?(variant.equals("IV_CONFLICT")?"IV_CONFLICT":"IDENTITY_CONFLICT"):variant);
    }
    @Test void transactionFailureNeverClaimsPartialSuccessAndReleasesLease() {
        when(transaction.apply(anyString(),anyList())).thenThrow(new IllegalStateException("untrusted database diagnostic"));
        var result=service.initialize();
        assertThat(result.status()).isEqualTo("FAILED"); assertThat(result.created()).isZero();
        assertThat(result.code()).isEqualTo("ETF_INITIALIZATION_FAILED");
        assertThat(result.toString()).doesNotContain("untrusted"); verify(lease).release(anyString());
    }
    @Test void ordinarySecurityMasterEtfSeriesEqIsNotAnIvConflict() {
        when(securities.listedEquities()).thenReturn(List.of(new NseOfficialSecurityMaster.Listing(ETF.symbol(),ETF.isin(),"ETF","EQ")));
        assertThat(service.initialize().status()).isEqualTo("COMPLETED");
    }
}
