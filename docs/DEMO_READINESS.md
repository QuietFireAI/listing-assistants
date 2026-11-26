# Demo readiness

Use the Broker Desk Playbook Show with synthetic data. A path passing its
checks establishes the covered behavior in this build. It leaves the
broker's sign-off, unbuilt steps and live integrations as separate decisions.
See [verified scenario criteria](PLAYBOOK_SUCCESS_CRITERIA.md) and the
[tuple report](../synth/tuples/REPORT.md).
Use the [operator testing playbook](TESTING_PLAYBOOK.md) as a run sheet for
all 24 cards and the buyer journey.

## First drive

1. Open **ListingAssistants Playbook Show**, or run
   `python tools/desk.py --playbooks` from a source checkout. Use separate
   synthetic state for concurrent trials.
2. Run **P01** first. Show the photographer's booking hold and the signed
   release for that envelope. Inspect the synthetic Outbox and the
   after-action report. Missing photo proof keeps the asset gate closed.
3. Run **P14**. Mark the complaint handled and observe that the outbound
   hold remains. Release it with the separate signed action.
4. Run **P09**. Show the open milestone and the broker's continue or cancel
   decision. Verify the close record and the three acknowledged deliveries
   to Agents 14, 15 and 16.
5. Use **P16** and **P17** for an operator review with populated records.
   Their run tables remain proposed. Review gaps and source evidence
   before relying on the reports in an office.

The Show runs in playbook order. To exercise just the first-drive
scenarios from a source checkout, run
`python synth/tuples/run_tuples.py --set playbooks P01 P14 P09`.

The [Windows Quickstart](../QUICKSTART_WINDOWS.md) covers installation.
The [Broker Desk manual](BROKER_DESK_MANUAL.md) covers the operator controls.
The synthetic show supplies its own settings. Use an approved roster,
signed rules, consent, and office settings when creating your own trials.
Review older open-house entries and held property-check bookings in the Desk
before changing or releasing them. Existing records can predate the stable
calendar ID or the vacant-watch purpose used by the new checks.

## What the result means

| Result | Evidence |
|---|---|
| Recorded | The dispatcher persisted the envelope. |
| Acknowledged | The intended handler accepted the envelope. For a message request, this still allows an internal hold. |
| Held | The task awaits a named decision, consent, a clock window, or other stated prerequisite. |
| Released to Outbox | The local external sink acknowledged the released message. |
| Externally delivered | A provider independently confirmed delivery. The synthetic demo never shows this result. |

A completed run has a start, completion, and after-action report tied to
the same run ID. Scenario checks verify the report digest and local audit
chain. For a signed disclosure, compare the hold and release on the same
envelope. To detect removal of the end of the audit log, retain the
anchor from `python tools/console.py verify` independently and later use
`python tools/console.py verify --anchor '<saved anchor JSON>'`.

## Scenario and exception coverage

| Playbook | What to look for |
|---|---|
| P01 New Listing Onboarding | Missing photo proof and a declined booking keep the asset release closed. Seller copy flagged by Agent 04 gets a separate review report without a release verdict. |
| P02 Price Adjustment | A held ad showing the previous price must be declined or replaced before the broker can release it. Matching consumes signed price updates through Agent 13. |
| P03 Under-Contract Transition | Exercise the approved inspector in a synthetic roster and a signed date amendment. Confirm the amendment names one milestone. |
| P04 Open House Cycle | A signed change replaces the local calendar entry and a signed cancellation removes it. Check vendor logistics separately. Promotion and sign-in sheet ingestion remain outside scope. |
| P05 Expired or Withdrawn | A held listing ad cannot be released after withdrawal. Platform takedown confirmation is a separate integration. |
| P06 New Buyer Onboarding | Test an expired buyer agreement and a signed replacement. An on-file flag can carry a broker-signed expiry date. Filing and opening the agreement itself remain manual. |
| P07 Tour Day | Try an unknown timezone and two offset representations of the same time. When feedback could refer to two tours, identify the listing or time before resolving the wait. |
| P08 Offer to Acceptance | A broker-entered correction or withdrawal reaches review. Offer-document chasing and offer deadline tracking remain manual. |
| P09 Contract to Close | Restart with a closing decision pending. The signed choice applies to the open milestone. The process does not calculate contract dates. |
| P10 Close and Follow-up | Closing handoff completes after Agents 14, 15 and 16 acknowledge the close. The 30-, 90-, and 365-day milestones track their own outcomes. Run a quiet-hours hold, morning release, opt-out, and repeated clock check. |
| P11 Speed to Lead | The direct request for a person completes as a broker handoff without a score. A second channel updates the existing lead and preserves supplied facts. |
| P12 Farm Campaign | Revised content gets another compliance verdict and a separate hold. Live ad delivery remains outside the demo. |
| P13 Referral and Anniversary | Test an opt-out after setup and before the due date. The demo date-trigger path does not establish a separate solicitation cadence. |
| P14 Complaint Response | Handling the alert and lifting the hold are separate actions. Routine messages between those actions stay held. |
| P15 CMA and Appointment | Show provenance, a conflict between comp sources, and the separately entered broker calendar instruction. The broker supplies comparable data. |
| P16 Morning Operations | Seed all briefing sections. Ordinary status progression stays in the record without being described as conflicting evidence. Agent 17 contributes compliance notices. |
| P17 End-of-Day Books | Verify the audit chain, one report for the synthetic day, and the handoff from the CRM to the books. Independent reconciliation still needs office data. |
| P18 Seller Weekly Report | Restart before the broker decision, decline the report, and repeat that week's clock check without queuing another copy. The report covers showing and feedback counts. |
| P19 Access Custody | Use an opaque custody reference and check expiry, the once-only alert, and closure. Never enter a real access code in a demo. |
| P20 Vacant Property Watch | Mark the property occupied with a visit still held. An obsolete visit should be declined and cannot be released. Utilities and unusual-activity monitoring remain outside the demo. |
| P21 Lead Re-Score | With an open broker escalation, the scheduled rescore requests clarification. A lead that stays warm keeps its nurture path. |
| P22 Feedback and Match Refresh | Repeat the same eligible listing on the feedback day and check for one match record. This is a synthetic date check, rather than evidence of a live timing SLA. |
| P23 Price Review | A stale comparable is omitted from the thin package and the surviving sources show retrieval dates. Automatic ingestion of listing activity and financial context remains outside scope. |
| P24 Prospecting | A missing contact or local list gives `not_checked`. With an identifier and broker-configured local list, the report names that source. The demo creates an opportunity for the broker without outreach. |

The exception scenarios are in
[`tests_listing/test_demo_readiness.py`](../tests_listing/test_demo_readiness.py).
Other cases use the linked tuple and unit tests named in the scenario report.

