# ListingAssistants operator testing playbook

Run these checks with synthetic data. Record the build or commit, test date,
and operator before you start. Check a box only when you see the stated
result. For a mismatch, record the playbook ID, the last step, the client
context, and what appeared on screen.

- Build or commit ____________________
- Date and operator ____________________
- Issues and evidence ____________________

## How to run a test

- **On screen.** Open **ListingAssistants Playbook Show** from the Windows
  shortcuts. From a source checkout, use
  `python tools/desk.py --playbooks --port 8766` and open
  `http://127.0.0.1:8766`. The Show goes from P01 to P24 and uses a fresh
  synthetic office for each card. Press **Next** once per step. Stop at the
  hold before pressing **Send**, **Continue**, or **Cancel**. Check **Needs
  you**, **What just happened**, and the **Outbox**. Read the after-action
  report or audit details when the card asks for internal evidence.
- **One test on demand.** Run the command under the card from the application
  folder. On a Windows install, run it from `app\` with
  `..\venv\Scripts\python.exe` in place of `python`. The runner uses fresh
  temporary state, prints the result, and names a failed assertion. Add
  `--show P01` in place of the final scenario ID to inspect the inputs.
- **All 24 plus supporting checks.** Run
  `python synth/tuples/run_tuples.py --set playbooks`. See the generated
  [success criteria](PLAYBOOK_SUCCESS_CRITERIA.md) for evidence, linked
  tuple checks, and unbuilt steps. A one-card run checks that card's own
  scenario.

**Held** means the action is waiting. **Released to Outbox** means the local
sink acknowledged it. **Delivered** requires separate provider evidence.
A **Done** or **Called** acknowledgement records your handling of a queue
item. A signed **Continue**, **Cancel**, or **Send** authorizes the specific
action shown. Human-in-the-loop (HITL) cards identify the action or decision
the broker owns.

## P01 — New Listing Onboarding

**Tests.** Signed listing intake, vendor booking, photo evidence, and ad release.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P01`

- [ ] Advance the signed listing intake. The photographer booking is held. Press **Send** and check the booking in the Outbox.
- [ ] Advance the photo delivery with proof. Check that compliance reviewed the listing copy before the marketing hold appeared.
- [ ] Press **Send** on the held campaign. Check the signed release, active status on the record, and seller update in the Outbox.

## P02 — Price Adjustment

**Tests.** A signed price change reaches marketing and matching, with different results for existing and new buyers.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P02`

- [ ] Advance the listing setup, release photography, and advance the signed price change. The listing and seller update show the new price.
- [ ] The existing matched buyer receives a price update without a duplicate match. The newly eligible buyer receives one match.
- [ ] The price-free ad keeps running through the workflow without a price-copy review request. Compare the signed price and updated match evidence in the report.

## P03 — Under-Contract Transition

**Tests.** Executed contract filing, the signed move to Pending, and the broker-supplied timeline.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P03`

- [ ] Release photography and advance the executed contract. Its filing appears before the signed Pending status and seller update.
- [ ] Check the held ad. The broker is asked to decline it and no ad publication occurs on this path.
- [ ] Advance the signed dates. The report shows four calendar deadlines, document requests, and a next-steps message in date order.

## P04 — Open House Cycle

**Tests.** Local scheduling, vendor limits, walk-in capture and attendance.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P04`

- [ ] Release photography and advance the signed open-house date. The calendar records it and the missing approved sign vendor is surfaced to the broker.
- [ ] Advance the walk-in. Its own record has consent and a hot-lead queue item with a five-minute call window.
- [ ] Advance the attendance entry. The listing record shows the supplied attendance and feedback.

## P05 — Expired or Withdrawn Listing

**Tests.** Signed withdrawal and the separate public takedown instruction.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P05`

- [ ] Release the photo booking and original campaign. Advance the signed withdrawal.
- [ ] The record shows Withdrawn and the seller update includes the exact broker note.
- [ ] The halt is held. Press **Send** and check the local Outbox for the halt and its reason. Platform takedown requires provider confirmation.

## P06 — New Buyer Onboarding

**Tests.** A buyer agreement controls release of a matching listing.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P06`

- [ ] Advance buyer criteria, listing setup, and the first clock check. The broker sees the missing agreement and the match waits.
- [ ] Advance the signed on-file setting, then the next clock check. One match reaches the buyer's Outbox.
- [ ] The report shows the signed agreement setting before the match release.

## P07 — Tour Day Coordination

**Tests.** Confirmed showing, calendar buffer, feedback and seller notification boundaries.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P07`

- [ ] Advance the verified buyer's showing request. Observe the calendar entry with a buffer and the buyer confirmation.
- [ ] Advance the next-day check and the reply. Observe the feedback request and verbatim feedback in the record.
- [ ] Advance the showing for the brokerage's listing. The seller update has the listing and time. The outside listing creates no seller message.

## P08 — Offer to Acceptance

**Tests.** Human review of broker-entered offer stages.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P08`

- [ ] Advance the listing setup and the two offer entries. The fixture uses **received** and **rejected**. The final buyer journey below exercises **accepted**.
- [ ] Each entered stage is on the record and comes to the broker for review.
- [ ] Check the Outbox for the offer stage. It produces zero offer messages.

## P09 — Contract to Close

**Tests.** Signed dates, document filing, and a closing hold for an open milestone.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P09`

- [ ] Advance the timeline. Check the dates and next-steps message. The absent approved inspector brings a question to the broker.
- [ ] Advance the settlement statement from the expected sender. Check that it is filed and the decision names the still-open inspection.
- [ ] Press **Continue** in the synthetic office. Check that the broker decision precedes closing and that the recorded sale and commission amounts match the supplied statement.

## P10 — Closing and Follow-up

**Tests.** Closing handoffs and independent 30-, 90-, and 365-day check-ins.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P10`

- [ ] Advance the settlement statement. Check that Agents 14, 15 and 16 all acknowledge the close before the handoff finishes.
- [ ] Advance each scheduled date. Check one acknowledged Outbox release for each check-in and the consent checks in the audit.
- [ ] For the quiet-hours and opt-out variants, run
  `python -m pytest tests_listing/test_demo_readiness.py -k p10 -q` in a
  development checkout with pytest installed. The release variant waits
  until morning and the opt-out variant has zero releases.

## P11 — Speed to Lead

**Tests.** Consent capture, rubric-based qualification, and different warm/hot handoffs.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P11`

- [ ] Advance the warm inquiry. Check the tier, rubric version, and reviewed first nurture message in the Outbox.
- [ ] Advance the hot inquiry. Check **Needs you** for the five-minute call window. The broker owns the call and this fixture produces zero automated messages for the hot lead.
- [ ] Use the report to confirm the warm message was reviewed before release and that both inquiries have their own records.

## P12 — Geographic Farm Campaign

**Tests.** Geography-only targeting, compliance review, and signed publication.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P12`

- [ ] Advance the campaign. Compare its geography-only audience and compliance result to the held copy.
- [ ] Inspect the hold before pressing **Send**. Check for one signed release and the corresponding local Outbox entry.

## P13 — Referral and Anniversary Cycle

**Tests.** Scheduled client-date touches and opt-out.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P13`

- [ ] Advance the settings and clock. The eligible birthday and anniversary are triggered by CRM dates.
- [ ] Check consent before the greetings in the audit and check that the opted-out client has zero Outbox messages.
- [ ] Read the scenario result as evidence of date-triggered touches. A separate automatic referral cadence remains unbuilt.

## P14 — Complaint Response

**Tests.** Complaint escalation, outbound freeze, and separate broker clearance.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P14`

- [ ] Advance the synthetic complaint and the fixture's routine message request. The complaint reaches the broker, the routine message is held, and no reply is drafted.
- [ ] Advance the mark-handled step. Check that the message hold survives the queue acknowledgement.
- [ ] Advance the signed clearance. The hold lifts. The basic fixture does not replay the original routine message.

## P15 — CMA and Listing Appointment Preparation

**Tests.** Broker-provided comparable data, provenance and a package for human review.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P15`

- [ ] Advance the market-data request. The package shows the comparable count, its thin-data flag, and each source and retrieval date.
- [ ] Check that the package reaches the broker and contains zero price recommendations. Calendar instructions are a separate broker action.

## P16 — Morning Operations

**Tests.** A morning report consolidates the previous day's activity.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P16`

- [ ] Advance the lead, then the morning check. Observe one briefing, all expected sections, and yesterday's lead and tier.
- [ ] Review the briefing against the record. The report's run table is proposed and still needs owner sign-off.

## P17 — End-of-Day Books

**Tests.** CRM-to-books handoff, daily figures and local audit verification.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P17`

- [ ] Advance the lead and evening check. Observe one dated report with the day's activity and figures.
- [ ] Check the audit order. Agent 14's records reach Agent 15 before the report. The local audit chain verifies.
- [ ] Review this as a proposed run table. Independent office reconciliation needs separate records.

## P18 — Seller Weekly Report

**Tests.** Signed weekday, report hold and one broker-approved release.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P18`

- [ ] Advance the seller schedule and clock. Showing and feedback counts are prepared on the signed weekday and the report waits in **Needs you**.
- [ ] Press **Continue**. One seller report reaches the Outbox after the signed decision. In a fresh alternate run, **Cancel** leaves it unreleased.

## P19 — Property Access Custody

**Tests.** Access grant and closure under an opaque custody reference.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P19`

- [ ] Advance the signed grant. Check who, expiry, and the opaque custody reference. Use the fixture's reference for the demo.
- [ ] Advance the signed closure. Check the closed custody entry on that same property record.

## P20 — Vacant Property Watch

**Tests.** Signed occupancy starts and ends a watch while the vendor booking waits for authorization.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P20`

- [ ] Release the setup photography booking. Advance the vacant setting and clock. The property-check booking is held.
- [ ] Leave the property check held and advance the occupied setting. Check that the watch ends and this run releases no property check.
- [ ] The exception test attempts the obsolete release after the change. Run
  `python -m pytest tests_listing/test_demo_readiness.py -k p20 -q` in a
  development checkout with pytest installed.

## P21 — Lead Re-Score

**Tests.** Scheduled requalification of an existing warm lead.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P21`

- [ ] Advance the warm inquiry and the seven-day clock. The re-score and rubric version are on the same lead record.
- [ ] The lead remains warm and stays on its existing nurture sequence.

## P22 — Buyer Feedback and Match Refresh

**Tests.** Tour feedback resolves the tour and matching uses the refreshed buyer record.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P22`

- [ ] Advance the showing, clock and feedback reply. Check the reply against the buyer record and the tour's completion.
- [ ] Advance the fitting listing and release photography. Check that the buyer sees one new match in the Outbox.

## P23 — Price-Review Evidence Assembly

**Tests.** Market evidence for an active listing and the boundary around pricing advice.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P23`

- [ ] Advance the listing setup, release photography and advance the price-review request.
- [ ] Check that the package reports its count and thin-data status. Each comparable shows source and retrieval date. The broker gets evidence and owns the pricing decision.

## P24 — Prospecting Outreach

**Tests.** Approved discovery input, local do-not-contact evidence and a broker-facing opportunity.

**Run.** `python synth/tuples/run_tuples.py --set playbooks P24`

- [ ] Advance sources, the local list and the discovery feed. The opportunity reaches the broker and identifies the local list check and absent comparable source.
- [ ] Check the Outbox. This scenario produces zero outreach. A missing contact or list yields `not_checked` in the exception test.

## Final scenario — One buyer from inquiry to recorded purchase

This continuous scenario follows buyer `BUYER-DEMO` and listing
`SYN-L001`. The broker supplies synthetic facts for the representation
agreement, offer acceptance, contract dates and settlement. Negotiation,
executing real documents, payment and title transfer remain human work.

**Automated check.** `python synth/tuples/run_tuples.py --set journeys BUYER-01`

**Step through the same scenario in the Desk.** Open a new PowerShell
window in the application folder. These commands pin the synthetic clock,
create a fresh demo office and open the scripted Desk on port 8771.
For an installed Windows build, use `..\venv\Scripts\python.exe` for each
`python` command below.

```powershell
$demo = Join-Path ([IO.Path]::GetTempPath()) ("listing-buyer-" + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $demo | Out-Null
$env:LISTINGASSISTANTS_STATE_DIR = Join-Path $demo "state"
$env:LISTING_CLOCK_NOW = "2026-10-15T12:00:00"
$script = Join-Path $demo "buyer.jsonl"
python synth/tuples/run_tuples.py --set journeys --show BUYER-01 |
    Set-Content -Encoding ascii -LiteralPath $script
python tools/console.py init
python tools/console.py onboard --name "Synthetic Demo Broker" --login "broker@example.test"
python tools/desk.py --config-dir synth/tuples/config --script $script --port 8771
```

Open `http://127.0.0.1:8771`. Use **Next** to apply each synthetic input.
For signed settings, **Next** applies the example under the demo key. At
the final decision card the Desk waits for your **Continue** or **Cancel**.
When you finish, stop the Desk and close the demo PowerShell window.

| Check | What you should see and why the broker is involved |
|---|---|
| ☐ Inquiry and qualification | The lead is captured with consent, scored HOT and queued with the five-minute call window. This is a broker handoff. Advance the acknowledgement and then the separate signed setting that resolves the open escalation. The call belongs to the broker. |
| ☐ Buyer representation gate | The first tour request raises a clarification because the agreement is missing. Check that there is no calendar confirmation. Advance the signed agreement and identity settings, then the second request. One calendar entry and one buyer confirmation appear for the specified time. |
| ☐ Tour and offer advice | Advance the next-day contact check and the buyer reply. Feedback is filed on the buyer's record. The later question about offering over asking reaches the legal-line queue. The broker handles advice and negotiation. |
| ☐ Offer and acceptance | Advance the broker's received and accepted entries. Each reaches the human review queue. The entries record human-supplied facts about the offer. |
| ☐ Contract dates and inspection | Advance the signed timeline. Calendar items appear and the next-steps template reaches the Outbox. An inspector request needs a broker because the synthetic roster has no approved inspector. Leave inspection open for the final test. |
| ☐ True closing decision | Advance the settlement statement. Check its filing and the **Continue / Cancel** card naming inspection. Even with the statement on file, the deal stays open until the broker signs a decision about the outstanding milestone. |
| ☐ Recorded purchase | In the synthetic office, press **Continue**. The record attributes the inspection waiver to the broker and sends one close each to CRM (14), books (15), and follow-up (16). Look up the P09 and P10 reports in the demo state's `after_action` folder. |
| ☐ Cancel control | Start a fresh demo office and repeat through the closing card. Press **Cancel**. The record shows closing left open and none of the three close handoffs occurs. |

After you stop the Desk, `python tools/console.py verify` in the same
PowerShell window checks the demo office audit. If the terminal reports a
wait, use the named reason and the relevant agent rather than approving a
different card.
