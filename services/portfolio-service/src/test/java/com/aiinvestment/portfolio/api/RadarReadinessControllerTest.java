package com.aiinvestment.portfolio.api;

import com.aiinvestment.portfolio.application.*;
import com.aiinvestment.portfolio.infrastructure.persistence.AppUserProvisioner;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** Standalone MockMvc: no application context, network, database or user creation. */
class RadarReadinessControllerTest {
    final RadarReadinessService readiness=mock(RadarReadinessService.class);
    final NseEtfUniverseApplyService apply=mock(NseEtfUniverseApplyService.class);
    final AppUserProvisioner users=mock(AppUserProvisioner.class);
    final MockMvc mvc=MockMvcBuilders.standaloneSetup(new RadarReadinessController(readiness,apply)).build();
    static final String GET="/api/v1/market-universe/india/radars/readiness";
    static final String POST="/api/v1/market-universe/india/nse-etf/initialize";
    @Test void readinessRequiresAuthenticationBeforeAnyDatabaseService() throws Exception {
        mvc.perform(get(GET)).andExpect(status().isUnauthorized());
        verifyNoInteractions(readiness,apply,users);
    }
    @Test void authenticatedReadinessIsDbOnlyAndUsesSnakeCaseCount() throws Exception {
        when(readiness.readiness()).thenReturn(new RadarReadinessService.Readiness(
                new RadarReadinessService.Market("READY",2,List.of()),
                new RadarReadinessService.Market("BLOCKED",0,List.of(new RadarReadinessService.Code("ETF_CANONICAL_UNIVERSE_EMPTY","Administrator initialization is required.",false))),true));
        mvc.perform(auth(get(GET),"ANALYST")).andExpect(status().isOk())
                .andExpect(jsonPath("$.equity.canonical_count").value(2))
                .andExpect(jsonPath("$.etf.status").value("BLOCKED"))
                .andExpect(jsonPath("$.etf_initialization_allowed").value(true))
                .andExpect(jsonPath("$.etf.codes[0].code").value("ETF_CANONICAL_UNIVERSE_EMPTY"));
        verify(readiness).readiness(); verifyNoInteractions(apply,users);
    }
    @Test void initializerRequiresAuthentication() throws Exception {
        mvc.perform(post(POST)).andExpect(status().isUnauthorized()); verifyNoInteractions(readiness,apply,users);
    }
    @Test void ready359SnapshotUsesTheCompleteSnakeCaseJsonContract() throws Exception {
        when(readiness.readiness()).thenReturn(new RadarReadinessService.Readiness(
                new RadarReadinessService.Market("READY",1,List.of()),
                new RadarReadinessService.Market("READY",359,List.of()),true));
        mvc.perform(auth(get(GET),"USER")).andExpect(status().isOk())
                .andExpect(content().contentTypeCompatibleWith("application/json"))
                .andExpect(content().json("""
                    {"equity":{"status":"READY","canonical_count":1,"codes":[]},
                     "etf":{"status":"READY","canonical_count":359,"codes":[]},
                     "etf_initialization_allowed":true}
                    """,true));
        verify(readiness).readiness(); verifyNoInteractions(apply,users);
    }
    @ParameterizedTest
    @CsvSource({"FAILED,ETF_INITIALIZATION_FAILED,true", "BLOCKED,ETF_INITIALIZATION_REQUIRED,false",
            "INITIALIZING,ETF_INITIALIZATION_IN_PROGRESS,true"})
    void nonReadyStatusesPreserveCodeMessageAndRetryability(String state,String code,boolean retryable) throws Exception {
        when(readiness.readiness()).thenReturn(new RadarReadinessService.Readiness(
                new RadarReadinessService.Market("READY",1,List.of()),
                new RadarReadinessService.Market(state,359,List.of(new RadarReadinessService.Code(code,"Synthetic status",retryable))),true));
        mvc.perform(auth(get(GET),"USER")).andExpect(status().isOk())
                .andExpect(jsonPath("$.etf.status").value(state))
                .andExpect(jsonPath("$.etf.canonical_count").value(359))
                .andExpect(jsonPath("$.etf.canonicalCount").doesNotExist())
                .andExpect(jsonPath("$.etf.codes[0].code").value(code))
                .andExpect(jsonPath("$.etf.codes[0].message").value("Synthetic status"))
                .andExpect(jsonPath("$.etf.codes[0].retryable").value(retryable));
        verify(readiness).readiness(); verifyNoInteractions(apply,users);
    }
    @Test void initializerRequiresAdminBeforeAnySourceRead() throws Exception {
        mvc.perform(auth(post(POST),"ANALYST")).andExpect(status().isForbidden()); verifyNoInteractions(readiness,apply,users);
    }
    @Test void explicitAdminInitializationCallsExistingApplyAdmissionOnly() throws Exception {
        when(apply.initialize()).thenReturn(Optional.of(new NseEtfInitializationService.Result("COMPLETED","ETF_INITIALIZATION_COMPLETED",2,1,1,0)));
        mvc.perform(auth(post(POST),"ADMIN")).andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("COMPLETED")).andExpect(jsonPath("$.expected_count").value(2));
        verify(apply).initialize(); verifyNoMoreInteractions(apply); verifyNoInteractions(readiness,users);
    }
    @Test void sameJvmApplyGuardBusyAndDatabaseLeaseBusyBothReturn409() throws Exception {
        when(apply.initialize()).thenReturn(Optional.empty());
        mvc.perform(auth(post(POST),"ADMIN")).andExpect(status().isConflict());
        when(apply.initialize()).thenReturn(Optional.of(new NseEtfInitializationService.Result("BUSY","CANONICAL_BOOTSTRAP_IN_PROGRESS",0,0,0,0)));
        mvc.perform(auth(post(POST),"ADMIN")).andExpect(status().isConflict())
                .andExpect(jsonPath("$.code").value("CANONICAL_BOOTSTRAP_IN_PROGRESS"));
    }
    @Test void failedSourceIsExplicitFailureRatherThanFakeCompletion() throws Exception {
        when(apply.initialize()).thenReturn(Optional.of(new NseEtfInitializationService.Result("FAILED","ETF_SECURITY_MASTER_UNAVAILABLE",0,0,0,0)));
        mvc.perform(auth(post(POST),"ADMIN")).andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("FAILED")).andExpect(jsonPath("$.code").value("ETF_SECURITY_MASTER_UNAVAILABLE"));
    }
    static MockHttpServletRequestBuilder auth(MockHttpServletRequestBuilder request,String role) {
        return request.header("X-AIP-User-Id","00000000-0000-0000-0000-000000000777")
                .header("X-AIP-User-Issuer","test").header("X-AIP-User-Subject","radar-readiness-fixture").header("X-AIP-User-Roles",role);
    }
}
