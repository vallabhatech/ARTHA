# Repository audit and development evidence

Audited on 2026-12-13. Original Python implementation and evaluator were empty. The challenge includes all 37 worked samples, 500 scored requests, 30 campaign briefs, eight SQLite databases, creative images and videos. Read AGENTS.md, README.md, problem_statement.md, SUBMISSION.md, agent_trace_instructions.md and dataset/output_json.md before implementation.

| Database/table | Rows at audit | Important key / risk |
| --- | ---: | --- |
| case_scopes | 1,239 | scope_id; case_id, eligibility and shared scope cap; city name is insufficient |
| ads | 221 | ad_id and campaign_id; campaign versus peer, actual media path |
| delivery_report | 2,155 | delivery_id; scope_id and served ad_id are authoritative |
| outcome_reports | 4,571 | delivery_id,event,reported_on; cumulative snapshots replace prior values |
| secondary_reports | 2,193 | delivery_id,metric,reported_on; numerator, denominator and review window |
| ad_limits | 792 | scope/ad plus publication and effective dates; textual current trafficking instructions |
| ab_tests | 210 | comparison_id,arm_id,delivery_id; both arms and assignment/design text |
| video_segment_metrics | 594 | delivery and original-video timestamp bounds; engagement is not qualifying outcomes |

The sample evaluator parses every JSON field in all 37 worked outputs. The deterministic allocation comparison matches 37/37; all expected primary values, secondary values, statuses and limit verdicts match 37/37 (rounding tolerance 0.011 for published rounded values). Expected outputs are only read in the development evaluator. This is not a semantic agent score.

Sample questions exercise cumulative/qualifying outcomes, pending versus zero, eligibility, floors and ceilings, pooled ratios, capacity, marginal returns, net contribution, counterfactual reversals, creative copy, controlled versus confounded comparisons, peer benchmarks, video timestamps and proposed experiment costs. The scored set additionally contains per-ad signed contribution terms, minimum evidence requirements, multiple independent audits, indivisible full reservations, superseded trafficking notes and delivery-window creative restrictions. A regex allocation script would not cover that scope.

Executed 21 adversarial/metamorphic tests: read-only access; exact cutoff including inserted future reports; reorder invariance; cumulative snapshot replacement and duplicate handling; ambiguous snapshot rejection; missing/zero/pending states; exact inequality boundaries; incomplete windows; changed caps; ineligible audiences; missing guardrails; fulfillment capacity; fixed-block floor projection; counterfactual arithmetic; safe expression evaluation; unsupported constraint rejection; experiment cost/deadline; model cache keys; independent rejection of forged metrics.

All 500 scored cases loaded through read-only retrieval and deterministic reconstruction without exceptions. Without semantic terms, reconstructed primary statuses comprised 1,449 confirmed, 94 unavailable and 31 pending candidate metrics. These counts are diagnostics, not scored predictions. Missing contribution values intentionally remain unavailable until supported terms are extracted.

One implementation defect was found and fixed during baseline execution: SQLite attachment URIs require URI handling enabled on the connection. The read-only regression test now checks write rejection. A real-agent smoke invocation correctly failed before any model call because ARTHA_API_KEY, ARTHA_BASE_URL and ARTHA_MODEL are not configured.

No real-model sample run or 500-case scored run has occurred. There is no final output.csv, code.zip or complete chat_transcript.zip. API credential/provider configuration, real-model failure analysis, final usage/pricing checks and closed-session coding trace export remain required. No leaderboard performance is claimed.
