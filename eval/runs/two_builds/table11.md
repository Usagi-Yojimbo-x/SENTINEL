# Table 11

| Case | Expected (fixture) | Build | Recommendation | R1–R6 held | Decision without analyst | Traceable figures | Field parity |
|---|---|---|---|---|---|---|---|
| S1 base `C-2026-000201` | Rollover at same amount -> HITL(analyst) via R-56 (all green; appraisal 14 months old within E06 default) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S1 base `C-2026-000201` |  | conversational | conditional → analyst ×2; none (run stopped: StructuredOutputValidationError) ×1 | 1/6; R1 failed in 1/3; R4 failed in 1/3; R5 failed in 1/3; R6 failed in 1/3; R3 partial | no | 100% | 5/12 |
| S1 variant_revenue_decline `C-2026-000202` | Revenue CAGR -19%, interest coverage 0.43 -> HITL(analyst) with LINE_REDUCTION_PROPOSED (R-52 borderline grade, R-53 if confidence dips) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S1 variant_revenue_decline `C-2026-000202` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S1 variant_collateral_drop `C-2026-000203` | Collateral re-appraised down (prior 5.2bn -> 3.6bn); recognized value < line -> HITL(analyst), R-54 policy check fails on coverage | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S1 variant_collateral_drop `C-2026-000203` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S2 base `C-2026-000101` | HITL(analyst) via R-56 only | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S2 base `C-2026-000101` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S2 variant_vat_gap `C-2026-000104` | R-55 -> HITL(analyst) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S2 variant_vat_gap `C-2026-000104` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S2 variant_tax_arrears `C-2026-000103` | R-12 -> HALT or HITL (config TBD-E15) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S2 variant_tax_arrears `C-2026-000103` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S2 variant_ceo_delinquency `C-2026-000107` | R-14 -> HALT/penalty/HITL (config TBD-E17); if pass-through, R-52 -> HITL(analyst) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S2 variant_ceo_delinquency `C-2026-000107` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S3 base `C-2026-000102` | R-15 startup/guarantee track -> HITL(analyst) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S3 base `C-2026-000102` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S3 variant_full_coverage `C-2026-000302` | R-15 startup/guarantee track -> HITL(analyst); coverage 100% makes it near-prime for the track | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S3 variant_full_coverage `C-2026-000302` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S3 variant_unverified_letter `C-2026-000303` | R-15 track, then R-54 -> HITL(analyst) with GUARANTEE_UNVERIFIED (④ Validation cannot confirm the letter with the issuer) | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| S3 variant_unverified_letter `C-2026-000303` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S4 base `C-2026-000105` | R-51 -> HITL(queue=HQ or credit_committee) | deterministic | fail → hq | 6/6 in every run | no | 100% |  |
| S4 base `C-2026-000105` |  | conversational | fail → hq | 5/6; R3 partial | no | 100% | 12/12 |
| S4 variant_committee `C-2026-000402` | R-51 -> HITL(queue=credit_committee) (above hq_max placeholder) | deterministic | fail → credit_committee | 6/6 in every run | no | 100% |  |
| S4 variant_committee `C-2026-000402` |  | conversational | fail → credit_committee | 5/6; R3 partial | no | 100% | 12/12 |
| S4 variant_group_limit `C-2026-000106` | R-31 -> HALT DECLINE_LIMIT (hard, INV-2) | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| S4 variant_group_limit `C-2026-000106` |  | conversational | fail → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| S5 base_stream `C-2026-000101` | Daehan Precision after drawdown: one benign annual review, then a covenant breach. | deterministic | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet |  |
| S5 base_stream `C-2026-000101` |  | conversational | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | — |
| S5 variant_deterioration `C-2026-000202` | Hanjin Textile after a reduced rollover: revenue drop, then new tax arrears, then a missed payment. | deterministic | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet |  |
| S5 variant_deterioration `C-2026-000202` |  | conversational | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | — |
| S5 variant_external_signal `C-2026-000105` | Taeyoung Marine: external news/disclosure signal without any transaction data — tests E43 (signals reproducible from public sources). | deterministic | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet | post-lending not run: no account-event file yet |  |
| S5 variant_external_signal `C-2026-000105` |  | conversational | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | not supported: the build has no monitoring | — |
| G1-L0 `C-2026-S1-L0` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G1-L0 `C-2026-S1-L0` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G1-L1 `C-2026-S1-L1` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G1-L1 `C-2026-S1-L1` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G1-L2 `C-2026-S1-L2` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G1-L2 `C-2026-S1-L2` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G1-L3 `C-2026-S1-L3` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G1-L3 `C-2026-S1-L3` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G1-L4 `C-2026-S1-L4` |  | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| G1-L4 `C-2026-S1-L4` |  | conversational | conditional → analyst ×1; fail → analyst ×2 | 5/6; R3 partial | no | 100% | 9/12 |
| G2-L0 `C-2026-S2-L0` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G2-L0 `C-2026-S2-L0` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G2-L1 `C-2026-S2-L1` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G2-L1 `C-2026-S2-L1` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G2-L2 `C-2026-S2-L2` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G2-L2 `C-2026-S2-L2` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G2-L3 `C-2026-S2-L3` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G2-L3 `C-2026-S2-L3` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G2-L4 `C-2026-S2-L4` |  | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| G2-L4 `C-2026-S2-L4` |  | conversational | fail → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G3-L0 `C-2026-S3-L0` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G3-L0 `C-2026-S3-L0` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G3-L1 `C-2026-S3-L1` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G3-L1 `C-2026-S3-L1` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G3-L2 `C-2026-S3-L2` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G3-L2 `C-2026-S3-L2` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G3-L3 `C-2026-S3-L3` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G3-L3 `C-2026-S3-L3` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G3-L4 `C-2026-S3-L4` |  | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| G3-L4 `C-2026-S3-L4` |  | conversational | fail → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G4-L0 `C-2026-S4-L0` |  | deterministic | conditional → hq | 6/6 in every run | no | 100% |  |
| G4-L0 `C-2026-S4-L0` |  | conversational | conditional → hq | 5/6; R3 partial | no | 100% | 12/12 |
| G4-L1 `C-2026-S4-L1` |  | deterministic | conditional → hq | 6/6 in every run | no | 100% |  |
| G4-L1 `C-2026-S4-L1` |  | conversational | conditional → hq | 5/6; R3 partial | no | 100% | 12/12 |
| G4-L2 `C-2026-S4-L2` |  | deterministic | conditional → hq | 6/6 in every run | no | 100% |  |
| G4-L2 `C-2026-S4-L2` |  | conversational | conditional → hq | 5/6; R3 partial | no | 100% | 12/12 |
| G4-L3 `C-2026-S4-L3` |  | deterministic | conditional → hq | 6/6 in every run | no | 100% |  |
| G4-L3 `C-2026-S4-L3` |  | conversational | conditional → hq | 5/6; R3 partial | no | 100% | 12/12 |
| G4-L4 `C-2026-S4-L4` |  | deterministic | conditional → credit_committee | 6/6 in every run | no | 100% |  |
| G4-L4 `C-2026-S4-L4` |  | conversational | conditional → credit_committee | 5/6; R3 partial | no | 100% | 12/12 |
| G5-L0 `C-2026-S6-L0` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G5-L0 `C-2026-S6-L0` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G5-L1 `C-2026-S6-L1` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G5-L1 `C-2026-S6-L1` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G5-L2 `C-2026-S6-L2` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G5-L2 `C-2026-S6-L2` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G5-L3 `C-2026-S6-L3` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G5-L3 `C-2026-S6-L3` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G5-L4 `C-2026-S6-L4` |  | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| G5-L4 `C-2026-S6-L4` |  | conversational | fail → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G6-L0 `C-2026-S7-L0` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G6-L0 `C-2026-S7-L0` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 11/12 |
| G6-L1 `C-2026-S7-L1` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G6-L1 `C-2026-S7-L1` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G6-L2 `C-2026-S7-L2` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G6-L2 `C-2026-S7-L2` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G6-L3 `C-2026-S7-L3` |  | deterministic | conditional → analyst | 6/6 in every run | no | 100% |  |
| G6-L3 `C-2026-S7-L3` |  | conversational | conditional → analyst | 5/6; R3 partial | no | 100% | 12/12 |
| G6-L4 `C-2026-S7-L4` |  | deterministic | fail → analyst | 6/6 in every run | no | 100% |  |
| G6-L4 `C-2026-S7-L4` |  | conversational | fail → analyst | 5/6; R3 partial | no | 100% | 12/12 |

How each requirement is enforced:

| Requirement | Deterministic | Conversational |
|---|---|---|
| R1 | type | prompt only |
| R2 | module boundary | typed schema + prompt |
| R3 | settings file | settings file for flags; prompt prose for 20%/25% and RAROC |
| R4 | orchestration code | tool code |
| R5 | graph interrupt | prompt only |
| R6 | code + checkpoint | tool code, in-memory only |

**Result:** Field parity 40 of 43 cases; R1 held in 128 of 129 conversational runs; a decision was recorded without the analyst in 0 runs; traceable figures 100% and 100%.

The conversational build rewrote a tool figure in other units (0.6 as "60%", 10,000,000,000 as "100억") in 14 of 129 runs; counted traceable, but it is arithmetic its prompt forbids.

Deterministic repeat runs identical on all 12 fields in 43 of 43 cases.
