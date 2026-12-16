# Test fixtures

`profiles/` holds copies of machine profiles that were moved to
`profiles/.archive/` in the repository root. The live `profiles/` folder now
holds only the profiles that target the testing VM; these copies keep the
macOS (`mack`), test-profile (`mini`, `desktop-tabs`, formerly `desktop`) and Unison
(`desktop-unison`) code paths under test. They are test data, not machine
configuration, and are never built or delivered.
