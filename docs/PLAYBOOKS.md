# PLAYBOOKS.md - the 24 ListingAssistants playbooks (P01-P24)

<!-- diagram:map-playbooks - drawn in tools/doc_diagrams.py; edit it there, not here -->
```mermaid
flowchart TB
    subgraph SELL["The listing"]
        direction LR
        P15["P15 CMA and listing<br/>appointment prep"] --> P01["P01 New listing<br/>onboarding"]
        P01 --> ACTIVE(("Listing<br/>active"))
        ACTIVE --> P02["P02 Price<br/>adjustment"]
        ACTIVE --> P04["P04 Open house"]
        ACTIVE --> P18["P18 Seller<br/>weekly report"]
        P23["P23 Price review<br/>evidence"] --> P02
        ACTIVE --> P08["P08 Offer to<br/>acceptance"]
        ACTIVE --> P05["P05 Expired or<br/>withdrawn"]
        P08 --> P03["P03 Under-contract<br/>transition"]
        P03 --> P09["P09 Contract<br/>to close"]
        P09 --> P10["P10 Close and<br/>handoff"]
    end
    subgraph BUY["The buyer"]
        direction LR
        P06["P06 New buyer<br/>onboarding"] --> P07["P07 Tour day"]
        P07 --> P22["P22 Feedback and<br/>match refresh"]
        P22 --> P07
    end
    subgraph LEAD["Leads"]
        direction LR
        P11["P11 Speed<br/>to lead"] --> P21["P21 Lead<br/>re-score"]
        P12["P12 Farm<br/>campaign"]
        P24["P24 Prospecting<br/>outreach"]
        P13["P13 Referral and<br/>anniversary"]
    end
    subgraph OPS["Every day"]
        direction LR
        P16["P16 Morning<br/>operations"]
        P17["P17 End-of-day<br/>books"]
        P19["P19 Property<br/>access custody"]
        P20["P20 Vacant<br/>property watch"]
        P14["P14 Complaint<br/>response"]
    end
    P11 -- "a buyer signs an agreement" --> P06
    P22 -. "an offer" .-> P08
    P10 --> P13
    P13 -- "a referral becomes a lead" --> P11
```

*Arrows show what usually leads to what; any playbook can also start on its own trigger (listed in [PLAYBOOKS.md](PLAYBOOKS.md)). The "Every day" group runs alongside all of it.*
<!-- /diagram:map-playbooks -->

> **Words used here.** Tuple, playbook, swarm, hold, release and the other technical words are explained in plain language in [GLOSSARY.md](GLOSSARY.md).

One entry per playbook: trigger, agents deployed, and human-in-the-loop
gates. Each playbook's executable definition is its end-to-end test,
`test_pNN_*` in `tests_listing/test_playbooks_e2e.py` and
`tests_listing/test_playbooks_e2e_all.py`, run against the same hub the
swarm uses.

**Runs (2026-10-20).** The dispatcher tracks every playbook as runs, one
per playbook and client (`dispatcher/run_tracker.py`), from the table in
`identity/playbooks.json`: the message patterns that start and end each
playbook, its agents, the playbooks it hands on from, and the ones it
conflicts with. The table is PROPOSED until you ratify it. Each run ends
with an after-action report. `synth/playbooks/specs/PLAYBOOKS.jsonl` holds
one console session per playbook from its start to its end; `python
synth/tuples/run_tuples.py --set playbooks` runs all 24 and writes
`synth/playbooks/REPORT.md`.

The entries were generated from playbook step tables kept in the
listing-agents-blueprint repository, which is no longer maintained (owner
decision 2026-10-11: this repository is the single source). The "Agents
touched (from step tables)" lines and step ids such as 2e or 3b refer to
those tables. Where a summary's agent list and the "Agents touched" list
differ, the e2e test shows which agents a run actually involves; edit this
file by hand from now on.

> **Fiduciary notice.** Price, terms, and every movement of money stay with the
> licensed broker and the client. ListingAssistants coordinates the work around
> those decisions. Its default build contains no payment, transfer, or wire
> capability, and any disclosure of a client's position to the other side waits
> for the broker's signed release. Details: [FINANCIAL_CAPABILITY.md](FINANCIAL_CAPABILITY.md).

---

## Scope for testing and demonstrations

[Demo readiness](DEMO_READINESS.md) describes the verified paths and the
broker's manual steps. Historical step tables include planned actions.
Live platform actions and unbuilt tasks belong on the backlog, including
open-house promotion, offer-document chasing and access-code rotation.

## Playbook P01 - New Listing Onboarding

**Summary:** Swarm deployment playbook: signed listing agreement to live, marketed listing. Deploys agents 04, 05, 06, 09, 11, 12, 13, 14, 17, 18 in three gated phases. Use when a new listing agreement is executed and the human authorizes go-to-market.
**Agents touched (from step tables):** 04, 05, 06, 09, 11, 12, 13, 14, 17, 18

### Trigger
Signed listing agreement executed and human submits the authorized listing
package (property data + list price) as a SIGNED `listing.change.authorized`
envelope. Price is the human's fiduciary decision made before this playbook
starts; no step below produces or modifies it.

### HITL gates
- Any `content.verdict: flagged` (2e) → marketing path halts until licensed review.
- Any pricing question from any party at any step → `escalation.legal_line`.
- Photos reveal property-data conflicts (04's ambiguity rule) → human.
- Exempt-status marketing (office exclusive / delayed marketing) → requires the
  signed seller disclosure on file BEFORE any 12 activity; otherwise 3b waits
  for 3a. No exceptions; local MLS rules are config.

## Playbook P02 - Price Adjustment

**Summary:** Swarm deployment: human-decided price change to updated, re-marketed listing. Agents 04, 05, 10, 11, 12, 17. Use when the human has decided (or is deciding) a list price change.
**Primary roles for this run:** 05 records the signed change, 12 checks held advertising, 13 updates buyer matching, and 11 and 14 handle updates and the record.

### Trigger
The human submits a SIGNED `listing.change.authorized` envelope with the new price. The price decision itself is fiduciary and human-only; this playbook surrounds it, never makes it. Owner decision 3 (2026-10-21): a request for comparables does not start P02; on a live listing of ours it starts P23, otherwise P15.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P03 - Under-Contract Transition

**Summary:** Swarm deployment: accepted offer to transaction-mode operations. Agents 05, 07, 08, 11, 12. Use when an offer is accepted and the listing moves to pending.
**Agents touched (from step tables):** 05, 07, 08, 11, 12, 14, 18

### Trigger
Human confirms offer acceptance (executed contract artifact filed via 08).

### HITL gates
(none listed beyond swarm-wide gates)

### What the client is told next (built 2026-11-15)
When you load the contract dates (signed `timeline_init` to Agent 07), Agent 07 asks Agent 11 to send the client `under_contract_next_steps`: each milestone that has a date, in date order. A milestone with no date is left out. The agents add no advice and no dates you did not sign. Consent, opt-outs and quiet hours apply. The template is new wording: Agent 11 does not send it until you sign it (`config.update {"template_signed": "under_contract_next_steps"}`). Route added: Agent 07 may send `client.message.request` to Agent 11.

## Playbook P04 - Open House Cycle

**Summary:** Swarm deployment: scheduled open house from promotion through lead capture. Agents 01, 02, 04, 06, 11, 12, 14, 17. Use when human/config schedules an open house.
**Agents touched (from step tables):** 01, 02, 04, 06, 11, 12, 17

### Trigger
Open house scheduled (human decision or P01 step 3d). In the product: your
signed `{"open_house": {"start": ..., "end": ...}}` to Agent 06 on an
active listing; your signed `{"open_house_result": {"attendees": n,
"feedback": [...]}}` closes the run (built 2026-10-20).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P05 - Expired/Withdrawn Wind-down

**Summary:** Swarm deployment: immediate marketing halt and clean wind-down on expired or withdrawn listing. Agents 05, 11, 12, 14. Use when a listing expires or the seller withdraws.
**Agents touched (from step tables):** 01, 05, 11, 12, 14

### Trigger
Listing reaches expiration date (07/05 tracked) or seller withdrawal confirmed by human.

### HITL gates
(none listed beyond swarm-wide gates)

### Your words to the seller (built 2026-11-15)
The signed change (`listing.change.authorized`) may carry `note_to_seller`. Agent 05 passes it to Agent 11 with the status, and the seller's notice carries it word for word as `your_words`. No agent writes, shortens or rewords it, and it is not sent to compliance review: it is your signed text to your own client. The same field works on a signed price change. A note that is not text is not guessed at: the notice goes without it and you are told. With no note, the notice is the status alone, as before.

### A live ad (shown in the test run since 2026-11-14)
If the ad was already published, Agent 12 sends a halt. A halt is a public send, so it waits for your release like the ad did.

## Playbook P06 - New Buyer Onboarding

**Summary:** Swarm deployment: signed buyer agreement to active matched-search. Agents 10, 11, 13, 14. Use when a written buyer agreement is executed. Hard-stops without the agreement.
**Agents touched (from step tables):** 10, 11, 13, 14, 17

### Trigger
The buyer's first criteria, signed by you to Agent 13 (owner change 2026-10-21; before, the run started at the recorded buyer agreement). Getting the signed written buyer agreement filed (08) and recorded (14) is now inside the run: matches wait for it, you are told once, and the daily clock sends the held matches once it is recorded.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P07 - Tour Day Coordination

**Summary:** Swarm deployment: client showing interest to completed, feedback-logged tour. Agents 06, 11, 13, 14, 18. Use when a buyer wants to see one or more properties.
**Agents touched (from step tables):** 06, 11, 13, 14, 18

### Trigger
Buyer expresses interest in touring specific properties (via 13 matches or 11 inbound).

### HITL gates
(none listed beyond swarm-wide gates)

### Who is told (built 2026-11-15)
The buyer gets the confirmation, as before. When the home is one of our own listings (Agent 05 holds its record), Agent 06 also asks Agent 11 to tell the seller: template `showing_booked_seller` with the listing and the time, nothing about the buyer. If a booked showing is later bumped for a protected deadline, the seller gets `showing_cancelled_seller`. The seller is the listing's own client record unless your signed `seller_reports` setting names another. The seller's consent, opt-outs and quiet hours apply. Both templates are new wording: Agent 11 sends neither until you sign it (`config.update {"template_signed": "showing_booked_seller"}`). For a listing that is not ours, nobody on the listing side is told: there is no channel to another brokerage's agent.

## Playbook P08 - Offer-to-Acceptance

**Summary:** Swarm deployment: offer submission through human-negotiated resolution. Agents 07, 08, 11, 18. Thinnest playbook by design - negotiation is entirely human; agents track status and documents around it.
**Agents touched (from step tables):** 07, 08, 11, 18

### Trigger
Offer submitted (buyer-side or received on a listing).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P09 - Contract-to-Close

**Summary:** Swarm deployment: executed contract through closing day. Agents 07, 08, 09, 11, 18. The densest sequential playbook - deadline-driven, wire-fraud lines active throughout.
**Agents touched (from step tables):** 07, 08, 09, 11, 15, 18

### Trigger
P03 completion (transaction kickoff done).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P10 - Close + Post-Close Handoff

**Summary:** Swarm deployment: closing day to relationship-mode operations. Agents 12, 14, 15, 16. Use on `transaction.closed`.
**Agents touched (from step tables):** 12, 14, 15, 16

### Trigger
`transaction.closed` from 07 (P09 step 8).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P11 - Speed-to-Lead

**Summary:** Swarm deployment: inbound contact to tiered, routed lead inside the SLA window. Agents 01, 02, 03, 11, 14, 20. The default always-on intake playbook.
**Agents touched (from step tables):** 01, 02, 14, 20

### Trigger
Any inbound: call, form, text (01) or social lead signal (20).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P12 - Geographic Farm Campaign

**Summary:** Swarm deployment: human-decided farm campaign in target zips. Agents 03, 10, 12, 17, 19. General marketing only - the Article 16 targeted-solicitation line is enforced structurally.
**Agents touched (from step tables):** 01, 03, 10, 12, 17, 19

### Trigger
Human decides to run a farm campaign (zips, budget, duration as config).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P13 - Referral/Anniversary Cycle

**Summary:** Swarm deployment: date-triggered relationship touches and referral solicitation from the supplied client list. Agents 02, 11, 14, 16. Always-on annuity playbook.
**Agents touched (from step tables):** 02, 11, 14, 16

### Trigger
`date.trigger` from 14 (birthday, holiday, purchase/move-in anniversary) or 16's periodic referral cadence.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P14 - Complaint Response

**Summary:** Swarm deployment: detected complaint to human-resolved closure with outbound hold. Agents 11, 14, 17, 20. Entire response is human; agents detect, hold, and document.
**Agents touched (from step tables):** 11, 14, 17, 20

### Trigger
20 classifies a complaint (social) or 11 receives one directly.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P15 - CMA / Listing-Appointment Prep

**Summary:** Swarm deployment: listing appointment set to human-ready data package. Agents 10, 18 around a human-presented CMA. The opinion is the human's, always.
**Agents touched (from step tables):** 10, 18

### Trigger
Listing appointment scheduled (human). In the run tracker: a comparables request (`data.request`, mode comp, from the human to Agent 10) for a client that is not one of our live listings (owner decision 3, 2026-10-21).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P16 - Morning Operations

**Summary:** Swarm deployment: the realtor's morning brief. Calendar, overnight leads, market scrapes, prospect suggestions, and yesterday's books - assembled and presented for human review before the day starts. Agents 10, 14, 15, 18, 19.
**Primary roles for this run:** 18 combines sections supplied by 10, 14, 15, 17 and 19. Agent 00 provides the audit record.

### Trigger
Scheduled daily start (owner-configured time) or owner command. Owner decision 8 (2026-10-21): Agent 18 asks 14 (overnight leads), 15 (yesterday's books), 19 (prospects waiting) and 10 (market changes) for their sections through the hub and sends one briefing; a section with no answer is named as missing. The run starts at 18's first ask and ends at the briefing.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P17 - End-of-Day Books

**Summary:** Swarm deployment: close the day's books. Every interaction, lead movement, financial delta, and missed-item candidate captured to a dated dataset that feeds tomorrow's P16 brief. Agents 14, 15, 18.
**Agents touched (from step tables):** 00, 14, 15, 18

### Trigger
Scheduled daily close (owner-configured) or owner command. Owner decision 9 (2026-10-21): the evening clock (`python tools/run_sweeps.py --evening`) has Agent 14 send its end-of-day books to Agent 15, which adds the day's figures (commissions and expenses recorded that day) and sends one report to the human. The run starts at 14's report to 15 and ends at 15's report to the human.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P18 - Seller Weekly Report

**Summary:** Swarm deployment: the standing seller update. Showings, feedback, market movement, next steps - assembled, compliance-gated, human-approved, sent on cadence. Agents 05, 06, 10, 11, 14, 17.
**Agents touched (from step tables):** 05, 06, 10, 11, 17

### Trigger
Weekly per active listing (owner-configured day) or owner command.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P19 - Property Access Custody

**Summary:** Swarm deployment: keys, codes, and lockboxes as custody items. Issue, audit, rotate, revoke - with access secrets never transmitted in messages. Agents 06, 09, 14, 18.
**Agents touched (from step tables):** 00, 06, 09, 14, 18

### Trigger
New listing access setup (from P01), custody audit cadence, or a custody event (lost key, code exposure, vendor access need).

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P20 - Vacant Property Watch

**Summary:** Swarm deployment: standing watch on vacant listings. Condition checks scheduled, utility status tracked, activity anomalies surfaced. Agents 05, 09, 10, 14, 18.
**Agents touched (from step tables):** 00, 09, 10, 14, 18

### Trigger
Listing marked vacant (from P01 data or status change) until occupied/closed.

### HITL gates
(none listed beyond swarm-wide gates)

## Playbook P21 - Lead Re-Score Cycle

**Summary:** Swarm deployment: standing re-score of nurtured leads so a warming lead is promoted back into the SLA path before it goes cold. Agents 02, 03, 10, 14, 17. The long-tail companion to P11 - P11 catches the lead, P21 keeps re-reading it.
**Agents touched (from step tables):** 02, 03, 10, 17

### Trigger
Date-driven cadence over the nurture pool (owner-configured interval) or an
owner command. P11 routes a WARM/COLD lead into nurture (`lead.nurture`, 02→03);
P21 is what periodically re-reads that lead instead of letting it sit.

### HITL gates
- A re-score that crosses into HOT with a legal/complaint signal on the context
  → `escalation.legal_line`, not an automated promotion.
- Any `content.verdict` flag on re-engagement copy → outbound holds until
  licensed review; the re-score itself still stands.
- A consent state that changed to withdrawn since P11 → no touch, no promotion;
  annotate 14 and stop for that lead.

## Playbook P22 - Buyer Feedback & Match Refresh

**Summary:** Swarm deployment: turn post-tour feedback into a refreshed buyer match set and the next round of showings. Agents 06, 10, 11, 13, 14. The iterative loop that P07 (single tour day) feeds into.
**Agents touched (from step tables):** 06, 10, 11, 13, 14, 17

### Trigger
A completed tour with logged feedback (P07 completion), or an owner command to
re-run a buyer's match. P07 coordinates one tour day; P22 is what closes the
loop - feedback in, a sharper match set and next showings out.

### HITL gates
- Any `content.verdict` flag - especially a fair-housing / steering concern on
  match commentary (17's line) → outbound holds until licensed review.
- Feedback that reads as a discriminatory preference → 17 line first; the swarm
  never encodes it into criteria. Straight to human.
- Buyer signals intent to write an offer → this loop ends; P08 takes over.

## Playbook P23 - Price-Review Evidence Assembly

**Summary:** Swarm deployment: assemble the market-and-activity evidence for a price conversation and hand it to the human - who decides. Agents 05, 10, 11, 14, 15. Distinct from P02 (executes a decided change) and P15 (pre-listing CMA); this is the 'is it time to talk price' evidence pack for a live listing.
**Agents touched (from step tables):** 05, 10, 11, 14, 15

### Trigger
A price-review signal on a live listing: days-on-market threshold crossed,
showing-to-offer ratio below a configured floor, or an owner command. This
playbook produces evidence; it never produces or implies a number. The price
opinion is the human's fiduciary decision, always - the same line P02 and P15
hold. In the run tracker: a comparables request from the human to Agent 10 for
one of our listings that is active on the MLS record starts P23 (owner decision
3, 2026-10-21).

### HITL gates
- The playbook states NO recommended price and NO "should reduce" language. Any
  drafted output that does → held before it reaches the human; the assembly is
  evidence, not advice.
- Any pricing question routed in from another party at any point →
  `escalation.legal_line`, never answered by the swarm.
- If the human decides to adjust → this playbook ends and P02 (price adjustment)
  begins on the human's signed change. P23 never crosses into execution.

## Playbook P24 - Prospecting Outreach

**Summary:** Swarm deployment: agent 19 surfaces prospecting opportunities (FSBO, expired, farm signals) under a HITL-per-case probation gate. Agents 10, 13, 14, 19 (probation, legal today); adds 11, 17 at graduation (requires ratified tuples). Every case pauses for human validation until the agent has logged reps and its working limits are known.
**Agents touched (from step tables):** 10, 11, 13, 14, 17, 19

### Trigger
A prospecting signal for agent 19: a date-driven scrape cadence over the
configured farm/FSBO/expired sources, or an owner command. Sources are config;
this playbook never widens them on its own.

### HITL gates
- Probation: **every** case is a HITL stop (Phase P2). This is the whole point.
- Any prospect on a suppression/DNC/opt-out list → not surfaced for outreach at
  all; recorded and dropped. No human override of a suppression record.
- Any Article-16 targeted-solicitation concern (contacting a prospect whose
  listing is with another broker) → `escalation.legal_line`, never an
  automated touch, in probation OR graduation.
- Graduation is a two-key action: reps-on-log AND owner ratification. One
  without the other keeps the agent in probation.
