# ETF history: how a calendar year becomes "verified"

`app/etf_history_coverage.VERIFIED_CALENDAR_YEARS` ships **empty**. While a year is not in that set, no ETF whose
history window touches the year can be `COMPLETE` or `COMPLETE_SINCE_VERIFIED_LISTING`; it is reported as
`PARTIAL_CALENDAR_UNVERIFIED` (or a more specific partial/insufficient value) with its missing sessions visible.

The set is a source-code constant. It is not read from application configuration, environment variables, the database
or any request, and the presence of calendar rows in the database never verifies a year by itself.

## Procedure to verify a year (reviewed code change, not configuration)

1. Collect the official NSE trading-holiday circular(s) for the year and every special-session circular (Muhurat
   trading, budget-day or other weekend/holiday sessions). Record their references in the pull request.
2. Export the stored NSE calendar for that year (`market_calendar_exceptions`, markets `NSE`/`XNSE`, kinds `CLOSED` and
   `SPECIAL_SESSION`) with a read-only query and compare it with the circulars **in both directions**: every official
   closure and special session must be stored, and nothing else may be stored. Missing weekday holidays are the usual
   defect (the 2021-2024 calendars are not seeded today).
3. Seed or correct rows only through a separately reviewed, approved data change. The coverage module never writes data.
4. Add the year to `VERIFIED_CALENDAR_YEARS` and update the empty-default test deliberately in the same change.
5. A window is calendar-verified only when **every** year it spans is in the set (a five-year window spans five or six
   years), so a partly verified range stays `PARTIAL_CALENDAR_UNVERIFIED`.

Calendar verification is necessary, not sufficient: completeness still requires every expected session in the window
to be present as a verified bar (leading, interior and trailing).
