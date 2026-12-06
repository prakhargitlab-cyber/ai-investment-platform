package com.aiinvestment.portfolio.api;

import com.aiinvestment.portfolio.application.NseEtfInitializationService;
import com.aiinvestment.portfolio.application.NseEtfUniverseApplyService;
import com.aiinvestment.portfolio.application.RadarReadinessService;
import com.aiinvestment.shared.web.auth.AuthenticatedUserResolver;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/v1/market-universe/india")
public class RadarReadinessController {
    private final RadarReadinessService readiness;
    private final NseEtfUniverseApplyService initialization;
    public RadarReadinessController(RadarReadinessService readiness,NseEtfUniverseApplyService initialization) {
        this.readiness=readiness; this.initialization=initialization;
    }
    @GetMapping("/radars/readiness")
    public RadarReadinessService.Readiness readiness(HttpServletRequest request) {
        AuthenticatedUserResolver.require(request);
        return readiness.readiness();
    }
    @PostMapping("/nse-etf/initialize")
    public ResponseEntity<NseEtfInitializationService.Result> initialize(HttpServletRequest request) {
        var user=AuthenticatedUserResolver.require(request);
        if (user.roles().stream().noneMatch("ADMIN"::equalsIgnoreCase))
            throw new ResponseStatusException(HttpStatus.FORBIDDEN,"Admin role required");
        var result=initialization.initialize().orElseGet(() -> new NseEtfInitializationService.Result("BUSY","CANONICAL_BOOTSTRAP_IN_PROGRESS",0,0,0,0));
        return ResponseEntity.status("BUSY".equals(result.status())?HttpStatus.CONFLICT:HttpStatus.OK).body(result);
    }
}
