# Generic Onkyo Input Names Implementation Plan

**Goal:** Use receiver-reported input names, including custom names when exposed
by the receiver, without requiring a model selection.

**Design:** Read-only eISCP NRIQSTN on a separate short-lived TCP connection.
Bound response size and time; parse only enabled main-zone selector names for
existing supported input IDs. Keep command IDs and saved actions unchanged.
Query in an Onkyo-owned background worker when the input editor opens or Refresh
is selected. Cache names in memory by profile ID and host/port; standard labels
remain the fallback. No discovery, hardware or network calls during tests.

**Approach:** Extend the shared AVR contract with per-profile label access and
optional refresh/loading hooks. Use the existing loading-form polling flow,
not a new UI transport or periodic receiver polling. No model-specific tables,
schema changes, dependencies, startup queries or writes to receiver settings.

- [x] Add failing parser, fragmented NRI transport, limits and failure tests.
- [x] Add bounded NRI parsing/query and background per-profile cache.
- [x] Add failing grouped UI refresh/label/scoping/unchanged-ID tests.
- [x] Wire grouped forms and summaries to per-profile labels and refresh.
- [x] Update documentation and translations; run full hardware-free checks.

Validation: 596 standard-library tests passed (2 skipped), including 8 dedicated
Onkyo name tests. The standalone Node slot-refresh regression passed through
the available Node runtime. Compileall, pip check, build-script parse-only checks,
and working/staged whitespace checks passed. No live app, hardware or network
validation was run. Read-only review approved after fixing unsaved selection
preservation and a five-second editor-visible deadline independent of OS DNS.

Review focus: fragmented/large packets, malformed XML/DTD, invalid selectors,
same input IDs on different profiles, edited/deleted profile cache isolation,
shutdown/overlapping refreshes and unreachable/unsupported receivers.
