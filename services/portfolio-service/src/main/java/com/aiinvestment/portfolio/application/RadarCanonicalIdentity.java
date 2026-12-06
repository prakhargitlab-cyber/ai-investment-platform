package com.aiinvestment.portfolio.application;

import com.aiinvestment.portfolio.infrastructure.persistence.InstrumentMasterEntity;
import com.aiinvestment.portfolio.infrastructure.persistence.InstrumentProviderMappingEntity;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.*;

/** Exact persisted NSE identity checks. No provider calls and no implicit mapping repairs. */
final class RadarCanonicalIdentity {
    private RadarCanonicalIdentity() {}
    static boolean valid(InstrumentMasterEntity master, List<InstrumentProviderMappingEntity> mappings) {
        String isin = master.getIsin();
        String symbol = master.getPrimarySymbol();
        if (!validIsin(isin)
                || symbol == null || symbol.isBlank() || !symbol.equals(symbol.trim().toUpperCase(Locale.ROOT))
                || symbol.chars().anyMatch(Character::isISOControl)
                || !"ACTIVE".equals(master.getStatus()) || !"IN".equals(master.getCountry())
                || !"INR".equals(master.getCurrency()) || !"NSE".equals(master.getPrimaryExchange())) return false;
        var nse = mappings.stream().filter(m -> "NSE".equals(m.getProvider())).toList();
        if (nse.size() != 1) return false;
        var mapping = nse.get(0);
        return master.getInstrumentId().equals(mapping.getInstrumentId())
                && "VERIFIED".equals(mapping.getStatus()) && isin.equals(mapping.getProviderInstrumentId())
                && symbol.equals(mapping.getProviderSymbol()) && "NSE".equals(mapping.getExchange())
                && "INR".equals(mapping.getCurrency()) && mapping.getVerifiedAt() != null
                && mapping.getConfidence() != null && mapping.getConfidence().compareTo(new BigDecimal("0.90")) >= 0
                && mapping.getResolutionSource() != null && !mapping.getResolutionSource().isBlank()
                && !"BROKER_IMPORT_IDENTITY".equals(mapping.getResolutionSource());
    }
    static String digest(Collection<String> identities) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(String.join("\n",new TreeSet<>(identities)).getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException("SHA256_UNAVAILABLE"); }
    }
    static String key(String isin, String symbol) { return isin + ":" + symbol; }
    static boolean validIsin(String value) {
        if (value==null || !value.equals(InstrumentMasterEntity.normalizeIsin(value))) return false;
        StringBuilder digits=new StringBuilder();
        for (char c:value.toCharArray()) digits.append(Character.getNumericValue(c));
        int sum=0; boolean twice=false;
        for (int i=digits.length()-1;i>=0;i--) {
            int d=digits.charAt(i)-'0'; if (twice) { d*=2; if(d>9)d-=9; }
            sum+=d; twice=!twice;
        }
        return sum%10==0;
    }
}
