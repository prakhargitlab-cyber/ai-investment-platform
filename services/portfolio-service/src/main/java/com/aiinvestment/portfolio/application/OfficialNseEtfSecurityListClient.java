package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.InstrumentMasterEntity;
import org.apache.commons.csv.CSVFormat;
import org.apache.commons.csv.CSVParser;
import org.apache.commons.csv.CSVRecord;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.StringReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/** Uses NSE's public ETF securities available-for-trading CSV for exact-ISIN identity resolution. */
@Component
public class OfficialNseEtfSecurityListClient implements NseOfficialEtfSecurityList {
    private static final String USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";
    private final String securityListUrl;
    private final HttpClient http;

    @Autowired
    public OfficialNseEtfSecurityListClient(@Value("${nse.official.etf-security-list-url:https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv}") String securityListUrl) {
        this(securityListUrl, HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(Duration.ofSeconds(5))
            .followRedirects(HttpClient.Redirect.NORMAL)
            .build());
    }

    OfficialNseEtfSecurityListClient(String securityListUrl, HttpClient http) {
        this.securityListUrl = securityListUrl;
        this.http = http;
    }

    @Override
    public Lookup lookupByIsin(String isin) {
        String expected = InstrumentMasterEntity.normalizeIsin(isin);
        if (expected == null) return Lookup.noIsinMatch();
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(securityListUrl)).timeout(Duration.ofSeconds(10))
                    .header("Accept", "text/csv,text/plain;q=0.9,*/*;q=0.8")
                    .header("Accept-Language", "en-US,en;q=0.9").header("Referer", "https://www.nseindia.com/")
                    .header("User-Agent", USER_AGENT).GET().build();
            HttpResponse<String> response = http.send(request, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
            if (response.statusCode() != 200) return Lookup.unavailable();
            return parse(expected, response.body());
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            return Lookup.unavailable();
        } catch (Exception exception) {
            return Lookup.unavailable();
        }
    }

    /**
     * Fetches the ETF list ONCE and requires every row to be well formed -- used by bounded bulk passes
     * (see NseOfficialEtfSecurityList#listAll) instead of calling {@link #lookupByIsin} once per
     * instrument, which would re-download and re-parse the entire CSV for every single lookup.
     * Unlike lookupByIsin, failure is signaled by throwing IllegalStateException rather than
     * returning a status value, so a caller can tell "fetched successfully, zero/no matching rows"
     * apart from "could not fetch" and avoid treating a failed fetch as authoritative absence.
     */
    @Override
    public List<Listing> listAll() {
        HttpRequest request = HttpRequest.newBuilder(URI.create(securityListUrl)).timeout(Duration.ofSeconds(10))
                .header("Accept", "text/csv,text/plain;q=0.9,*/*;q=0.8")
                .header("Accept-Language", "en-US,en;q=0.9").header("Referer", "https://www.nseindia.com/")
                .header("User-Agent", USER_AGENT).GET().build();
        HttpResponse<String> response;
        try {
            response = http.send(request, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("NSE_ETF_LIST_UNAVAILABLE", exception);
        } catch (Exception exception) {
            throw new IllegalStateException("NSE_ETF_LIST_UNAVAILABLE", exception);
        }
        if (response.statusCode() != 200) throw new IllegalStateException("NSE_ETF_LIST_UNAVAILABLE");
        try {
            return parseAll(response.body());
        } catch (Exception exception) {
            throw new IllegalStateException("NSE_ETF_LIST_INVALID", exception);
        }
    }

    static List<Listing> parseAll(String csv) throws Exception {
        List<Listing> out = new ArrayList<>();
        try (CSVParser parser = CSVFormat.DEFAULT.builder().setHeader().setSkipHeaderRecord(true).setTrim(true)
                .setDuplicateHeaderMode(org.apache.commons.csv.DuplicateHeaderMode.DISALLOW).build()
                .parse(new StringReader(csv))) {
            if (!parser.getHeaderMap().keySet().containsAll(List.of("Symbol", "SecurityName", "ISINNumber")))
                throw new IllegalArgumentException("NSE_ETF_LIST_REQUIRED_HEADERS_MISSING");
            for (CSVRecord row : parser) {
                if (!row.isConsistent()) throw new IllegalArgumentException("NSE_ETF_LIST_INVALID_RECORD");
                String isin = value(row, "ISINNumber");
                String symbol = value(row, "Symbol");
                String securityName = value(row, "SecurityName");
                // Dropping one malformed row would falsely certify a partial source as complete,
                // and can conceal a malformed duplicate of a valid identity later in this file.
                if (!RadarCanonicalIdentity.validIsin(isin) || symbol == null || securityName == null)
                    throw new IllegalArgumentException("NSE_ETF_LIST_INVALID_IDENTITY");
                out.add(new Listing(symbol, isin, securityName, value(row, "Underlying")));
            }
        }
        return out;
    }

    static Lookup parse(String expectedIsin, String csv) throws Exception {
        expectedIsin = InstrumentMasterEntity.normalizeIsin(expectedIsin);
        if (expectedIsin == null) return Lookup.noIsinMatch();
        List<Lookup> matches = new ArrayList<>();
        try (CSVParser parser = CSVFormat.DEFAULT.builder().setHeader().setSkipHeaderRecord(true).setTrim(true).build()
                .parse(new StringReader(csv))) {
            if (!parser.getHeaderMap().keySet().containsAll(List.of("Symbol", "SecurityName", "ISINNumber"))) return Lookup.invalid();
            for (CSVRecord row : parser) {
                String isin = InstrumentMasterEntity.normalizeIsin(value(row, "ISINNumber"));
                if (!expectedIsin.equals(isin)) continue;
                String symbol = value(row, "Symbol");
                String securityName = value(row, "SecurityName");
                if (symbol == null || securityName == null) return Lookup.invalid();
                matches.add(Lookup.matched(symbol, isin, securityName, value(row, "Underlying")));
            }
        }
        if (matches.isEmpty()) return Lookup.noIsinMatch();
        if (matches.size() != 1) return Lookup.ambiguous();
        return matches.get(0);
    }

    private static String value(CSVRecord row, String header) {
        if (!row.isMapped(header)) return null;
        String value = row.get(header);
        return value == null || value.isBlank() ? null : value.trim();
    }
}
