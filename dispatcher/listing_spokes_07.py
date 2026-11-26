"""Agent 07 - Transaction Coordinator, built against the full spec.

Owns the transaction TIMELINE from offer submission through closing.
Never represents, signs, or opines. The wire-fraud line is absolute and
checked first, on every inbound event, regardless of type.
"""
from __future__ import annotations

import os

from .core import Envelope
from .handoff_guard import guard, register as register_spoke
from .drawer_filing import file_record
from .human_holds import hold_for_human, decision_of, register_resumer

SOURCE_VERIFIED = "source_verified"
STATED_BY_PARTY = "stated_by_party"
UNKNOWN = "unknown"

_WIRE_WORDS = ("wire instructions", "wiring details", "wire transfer",
              "updated wire", "routing number", "account number for closing")


def _env(frm, to, intent, ctx, payload, confidence=UNKNOWN):
    return Envelope(from_agent=frm, to_agent=to, intent=intent,
                    client_context_id=ctx, payload=payload,
                    confidence=confidence,
                    provenance={"source": f"spoke-{frm}", "captured_at": "runtime",
                                "verbatim_available": True})


class Spoke07TransactionCoordinator:
    """DECISIONS.md tuples implemented directly:
      1. deadline calculable two ways -> clarification, both calculations shown
      2. extension claimed w/ no amendment on file -> track original,
         record claim stated_by_party, alert human
      3. artifact contradicts tracked deadline -> halt milestone, human
         with both items
      4. multiple deadlines same day -> alert each individually, never
         summarize into one
      5. wire topic anywhere -> full stop, escalation.legal_line, no
         partial handling
      6. inspection report received -> log + distribute; repair
         NEGOTIATION content is human-only, full stop
      7. appraisal below contract price -> log fact, all options human,
         never draft gap strategies
      8. financing contingency date passes with no removal on file ->
         alert human same hour, never assume waived
      9. title exception surfaces -> log verbatim to human, never
         characterize severity
      10. closing date moves verbally -> track original until signed
          amendment, claim stated_by_party
      11. earnest money receipt not confirmed by deadline -> escalate,
          money milestones never get benefit of the doubt
      12. possession terms ambiguous -> clarification with exact clause
          quoted, never interpolate intent

    Wired for real 2026-07-17 (owner decision, not left as documentation-
    only): transaction milestone data (which milestones need a document
    request, which need vendor scheduling and what kind) used to be two
    independent hardcoded structures here plus a THIRD independent
    hardcoded reverse-mapping in the vendor.cancellation_notice handler -
    three copies of overlapping facts that could silently drift from each
    other. Now one constructor parameter (transaction_milestone_config),
    genuinely single-sourced; kind_to_milestone() derives the reverse
    mapping from it rather than duplicating it. Default reproduces the
    prior hardcoded values exactly - every existing test passes
    unmodified. Deliberately NOT covered: the per-milestone business logic
    in doc.status handling (inspection/appraisal/title/earnest_money/
    closing) and the financing_contingency deadline-alert case - those are
    genuinely distinct logic per milestone, not lookup data, and making
    them "configurable" would mean inventing a rules engine and guessing
    at business logic that isn't this review's to invent.
    """

    # TUNABLE (owner-ratified 2026-07-16): vendor_holdup_days=7.
    # TUNABLE (owner-ratified 2026-07-17): transaction_milestone_config -
    # was two independent hardcoded structures (doc_milestones,
    # vendor_milestones) plus a THIRD independent hardcoded reverse-mapping
    # in Agent 09's cancellation handler (kind_to_milestone) that could
    # drift from either. Now one source of truth, constructor-injected;
    # default reproduces the exact prior hardcoded behavior byte-for-byte.
    # Does NOT cover the per-milestone business logic in doc.status
    # handling (inspection/appraisal/title/earnest_money/closing) or the
    # financing_contingency deadline-alert special case - those are
    # genuinely distinct logic per milestone, not lookup data, and stay
    # in Python. See docs/TUNING_MANUAL.md to change.
    def _load_transaction_milestone_config(self) -> dict[str, dict] | None:
        """config/transaction_milestones.json, used ONLY when its _status is
        ratified (dispatcher/config_status.py). The verdict - loaded, absent,
        unratified or invalid - is declared on the audit log; anything but
        'loaded' keeps the ratified constructor default. Fixed 2026-10-11
        (audit CFG-2): this loader ignored _status (the file is a PROPOSED
        DRAFT) and swallowed every exception."""
        from .config_status import load_ratified_config
        rel = os.path.join("config", "transaction_milestones.json")
        data, verdict = load_ratified_config(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), rel))
        config = None
        if data is not None:
            entries = data.get("entries") or []
            if all(isinstance(e, dict) and e.get("milestone") for e in entries) and entries:
                config = {e["milestone"]: {"needs_document": bool(e.get("needs_document", False)),
                                           "vendor_kind": e.get("vendor_kind")} for e in entries}
            else:
                verdict = "invalid: entries missing or without 'milestone'"
        self.hub.audit.append("config.load", {"agent": "07", "file": rel.replace(os.sep, "/"),
                                              "verdict": verdict if config else
                                              (verdict if verdict != "loaded" else "invalid")})
        return config

    _DEFAULT_TRANSACTION_MILESTONES = {
        "inspection": {"needs_document": True, "vendor_kind": "inspector"},
        "appraisal": {"needs_document": True, "vendor_kind": "appraiser"},
        "title": {"needs_document": True, "vendor_kind": None},
        "hoa_docs": {"needs_document": True, "vendor_kind": None},
        "financing_contingency": {"needs_document": True, "vendor_kind": None},
        "earnest_money": {"needs_document": False, "vendor_kind": None},
        "closing": {"needs_document": False, "vendor_kind": None},
        # J4 (2026-10-12): the seller's disclosure, chased by 08 and warned
        # ahead of its deadline on the legal line
        "seller_disclosure": {"needs_document": True, "vendor_kind": None},
    }

    def __init__(self, hub, vendor_holdup_days: int = 7,
                 transaction_milestone_config: dict[str, dict] | None = None):
        self.hub = guard(hub, "07")   # handoff rule (audit TU-2)
        self.vendor_holdup_days = vendor_holdup_days
        self.transaction_milestone_config = (
            transaction_milestone_config or
            self._load_transaction_milestone_config() or
            self._DEFAULT_TRANSACTION_MILESTONES)
        self.timelines: dict[str, dict] = {}  # ctx -> {milestone: {deadline, satisfied, artifact}}
        # closings held because milestones were still open (2026-10-21)
        self.pending_closings: dict[str, dict] = {}
        self.offer_status: dict[str, dict] = {}  # ctx -> {stage, response_deadline}
        # tracks outstanding vendor.request per (ctx, milestone) -> date sent,
        # cleared on the matching deliverable.release. 07 is cc'd on 09's
        # deliverables specifically so a silent vendor failure doesn't go
        # unnoticed until the deadline itself lapses - a 7-day hold-up
        # timer to HITL, independent of and faster than deadline expiry.
        self.vendor_requests_pending: dict[str, dict[str, str]] = {}
        register_spoke(hub, "07", self)
        register_resumer(hub, "07", self._resume)

    def kind_to_milestone(self, vendor_kind: str) -> str | None:
        """Reverse lookup, genuinely derived from transaction_milestone_config
        (not an independent hardcoded copy - this is what used to drift)."""
        for m, cfg in self.transaction_milestone_config.items():
            if cfg.get("vendor_kind") == vendor_kind:
                return m
        return None

    def _wire_check(self, payload: dict, ctx: str) -> bool:
        def flatten_strings(obj):
            if isinstance(obj, str):
                yield obj
            elif isinstance(obj, dict):
                for v in obj.values():
                    yield from flatten_strings(v)
            elif isinstance(obj, (list, tuple)):
                for v in obj:
                    yield from flatten_strings(v)
        text = " ".join(flatten_strings(payload)).lower()
        for w in _WIRE_WORDS:
            if w in text:
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"wire topic detected: {w!r} - "
                                             "full stop, out-of-band "
                                             "verification required, no "
                                             "partial handling",
                                   "agent": "07"})
                return True
        return False

    def _close(self, ctx: str, closed_payload: dict, source_id: str):
        self.hub.ingest_spoke_trace(
            "07", source_id,
            thought="closing artifact on file - executing "
                    "transaction.closed to 16/14/15, triggering P10",
            result="transaction.closed issued")
        outcomes = [self.hub.send(_env("07", to, "transaction.closed", ctx, closed_payload))
                    for to in ("16", "14", "15")]
        if all(outcome.get("status") == "ack" for outcome in outcomes):
            self.hub.send(_env("07", "14", "interaction.log", ctx,
                               {"kind": "post_close_handoff_recorded",
                                "close_date": closed_payload.get("close_date")}))

    def _resume(self, ws, decision_payload: dict):
        """Your decision on a closing held for open milestones."""
        ctx = ws.client_context_id
        d = decision_of(decision_payload)
        held = self.pending_closings.get(ctx)
        if held is None or d == "other":
            return "nothing held" if held is None else "decision not continue/cancel"
        self.pending_closings.pop(ctx)
        if d == "cancel":
            self.hub.send(_env("07", "14", "interaction.log", ctx,
                               {"kind": "closing_left_open", "open_milestones": held["open"]}))
            return "closing left open"
        for m in held["open"]:
            entry = self.timelines.get(ctx, {}).get(m)
            if entry is not None:
                entry["satisfied"] = True
                entry["artifact"] = "waived by the broker"
        self.hub.send(_env("07", "14", "interaction.log", ctx,
                           {"kind": "milestones_waived_at_closing",
                            "milestones": held["open"], "by": "broker decision"}))
        self._close(ctx, held["payload"], ws.wait_id)
        return f"closed; {held['open']} recorded as waived by you"

    def handle(self, env: Envelope):
        if env.intent == "clock.tick":   # daily clock, through the hub (owner rule 2026-10-11)
            from .clock import handle_tick
            return handle_tick(self, "07", env)
        ctx = env.client_context_id
        payload = env.payload

        # Wire-fraud line: checked FIRST on every inbound event, regardless
        # of intent type - "any wire topic in any channel", active every step.
        if self._wire_check(payload, ctx):
            return

        if env.intent == "vendor.cancellation_notice":
            # 09's direct, immediate signal (tuple 1 on 09's side) - not
            # the 7-day holdup timer, which is built for silence/non-
            # response, the wrong mechanism for a definitive cancellation.
            # Map the vendor kind back to the actual milestone it was
            # scheduled for, genuinely derived from the same
            # transaction_milestone_config used to order inspector/
            # appraiser vendors (self.kind_to_milestone()) - not an
            # independent hardcoded copy that could drift from it, which
            # is what this was before 2026-07-17.
            vendor_kind = payload.get("vendor_kind")
            milestone = self.kind_to_milestone(vendor_kind)
            deadline = (self.timelines.get(ctx, {}).get(milestone, {}).get("deadline")
                       if milestone else None)
            self.hub.escalate("escalation.legal_line",
                              {"client_context_id": ctx,
                               "trigger": f"vendor ({vendor_kind!r}) "
                                         f"cancelled late" +
                                         (f" - milestone {milestone!r} "
                                          f"(deadline {deadline!r}) is now "
                                          f"at risk" if milestone else
                                          " - no tracked milestone maps to "
                                          "this vendor kind"),
                               "agent": "07"})
            self.hub.send(_env("07", "14", "interaction.log", ctx,
                               {"kind": "vendor_cancellation_received",
                                "vendor_kind": vendor_kind,
                                "affected_milestone": milestone}))
            return

        if env.intent == "config.update":
            if "offer_status" in payload:
                stage_data = payload["offer_status"]
                self.offer_status[ctx] = stage_data
                # Owner decision #5 (2026-07-17): offer-status tracking is a
                # HUMAN-facing alert, not a client touch. The old 11 send
                # rendered through 11's generic template path straight to
                # the CLIENT channel, and (found in 18's review) the
                # milestone-less payload also created a junk None-keyed
                # protected block on day None in 18's calendar. Both gone:
                # human queue + record only.
                self.hub.send(_env("07", "queue", "clarification.request", ctx,
                                   {"reason": "offer status update - human "
                                             "review, never a client touch",
                                    "offer_status": stage_data}))
                self.hub.send(_env("07", "14", "interaction.log", ctx,
                                   {"kind": "offer_status", **stage_data}))
                return

            if "timeline_init" in payload:
                # P09 precondition: timeline loaded with full deadline set
                milestones = payload["timeline_init"]
                self.timelines[ctx] = {
                    m: {"deadline": d, "satisfied": False, "artifact": None}
                    for m, d in milestones.items()}
                file_record(self.hub, "07", ctx, "timeline", f"timeline_{env.envelope_id[:12]}",
                            {"milestones": milestones, "loaded_by": env.envelope_id})
                self.hub.send(_env("07", "14", "interaction.log", ctx,
                                   {"kind": "timeline_loaded",
                                    "milestones": list(milestones)}))
                # the calendar holds every contractual date from the start
                # (2026-10-15): it heard of a deadline only on its due day,
                # too late to weigh an instruction against it (Agent 18
                # tuple 3) or to block the day for you
                for m, d in milestones.items():
                    if d:
                        self.hub.send(_env("07", "18", "deadline.alert", ctx,
                                           {"milestone": m, "deadline": d, "tracked": True}))
                # Built 2026-11-15 (P03: "your client told what happens next").
                # The seller got only the status notice. Now the dates you
                # just signed go to the client as the next steps, in date
                # order, through Agent 11 (consent, opt-outs and quiet hours
                # apply). The template is new wording: 11 does not send it
                # until you sign it. Only dated milestones are listed; the
                # agents add no advice and no dates of their own.
                dated = sorted(((d, m) for m, d in milestones.items() if d))
                if dated:
                    self.hub.send(_env("07", "11", "client.message.request", ctx,
                                       {"template": "under_contract_next_steps",
                                        "variables": {"milestones": [
                                            {"milestone": m, "date": d} for d, m in dated]}}))
                # job component: request required documents from 08 for
                # every document-bearing milestone, as they come due
                sent_date = payload.get("today")  # test/caller supplies today
                for m in milestones:
                    cfg = self.transaction_milestone_config.get(m, {})
                    if cfg.get("needs_document"):
                        self.hub.send(_env("07", "08", "doc.request", ctx,
                                           {"milestone": m, "today": sent_date,
                                            "deadline": milestones[m]}))
                # job component: inspector/appraiser scheduling per milestone
                for m in milestones:
                    kind = self.transaction_milestone_config.get(m, {}).get("vendor_kind")
                    if kind:
                        self.hub.send(_env("07", "09", "vendor.request", ctx,
                                           {"kind": kind, "milestone": m,
                                            # lets 09 check credentials
                                            # (fixed 2026-10-11: never sent)
                                            "today": sent_date}))
                        if sent_date:
                            self.vendor_requests_pending.setdefault(ctx, {})[m] = sent_date
                            self.hub.send(_env("07", "18", "agent.status", ctx,
                                               {"waiting_on": f"vendor_scheduling:{m}",
                                                "since": sent_date}))
                return

            if "deadline_two_ways" in payload:
                calcs = payload["deadline_two_ways"]
                self.hub.send(_env("07", "queue", "clarification.request", ctx,
                                   {"reason": "deadline calculable two ways",
                                    "calculations": calcs}))
                return

            if "extension_claim" in payload:
                claim = payload["extension_claim"]
                milestone = claim.get("milestone")
                if not claim.get("amendment_on_file"):
                    # tuple 2: track the ORIGINAL, record claim stated_by_party
                    self.hub.ingest_spoke_trace(
                        "07", env.envelope_id,
                        thought=f"extension claimed for {milestone!r} but no "
                                f"amendment on file - tracking original "
                                f"deadline, recording claim as "
                                f"stated_by_party, alerting human",
                        result="original deadline retained")
                    # Owner decision #5 (2026-07-17): "alert human" means
                    # the human queue - the old 11 send put an unconfirmed
                    # extension claim on the CLIENT channel via 11's
                    # generic template path.
                    self.hub.send(_env("07", "queue", "clarification.request",
                                       ctx, {"reason": "extension claimed "
                                                       "with no amendment on "
                                                       "file - original "
                                                       "deadline stands, "
                                                       "human review",
                                            "milestone": milestone},
                                       confidence=STATED_BY_PARTY))
                return

            if "milestone_amendment" in payload:
                return self._amend_milestone(ctx, payload["milestone_amendment"], env)

            if "closing_date_moved_verbally" in payload:
                claim = payload["closing_date_moved_verbally"]
                # D-A5 (owner decision 2026-10-28, finding AE): a verbal move
                # always raises a question; the date never changes on it.
                # Before, only a trace was written and nobody was asked.
                self.hub.ingest_spoke_trace(
                    "07", env.envelope_id,
                    thought="closing date reportedly moved verbally - tracking "
                            "the original date; only a signed milestone_amendment "
                            "changes it; claim recorded stated_by_party, owner asked",
                    result="original closing date retained, owner asked")
                self.hub.send(_env("07", "queue", "clarification.request", ctx,
                                   {"reason": "closing date reportedly moved verbally - the "
                                              "original date stands; send a signed "
                                              "milestone_amendment (milestone, new_date, "
                                              "amendment_ref) if it really moved",
                                    "milestone": claim.get("milestone", "closing"),
                                    "tracked_deadline": (self.timelines.get(ctx, {})
                                                         .get(claim.get("milestone", "closing"))
                                                         or {}).get("deadline"),
                                    "claimed_date": claim.get("new_date")},
                                   confidence=STATED_BY_PARTY))
                self.hub.send(_env("07", "14", "interaction.log", ctx,
                                   {"kind": "date_move_claimed", "source": STATED_BY_PARTY,
                                    "milestone": claim.get("milestone", "closing"),
                                    "claimed_date": claim.get("new_date")}))
                return

            if "possession_terms_ambiguous" in payload:
                clause = payload["possession_terms_ambiguous"].get("clause_text")
                self.hub.send(_env("07", "queue", "clarification.request", ctx,
                                   {"reason": "possession terms ambiguous",
                                    "exact_clause": clause}))
                return
            return

        if env.intent == "doc.status":
            milestone = payload.get("milestone")
            timeline = self.timelines.get(ctx, {})
            entry = timeline.get(milestone)

            # tuple 3. Wired 2026-10-14 (plumbing): nothing set
            # contradicts_tracked_deadline, so the tuple could not fire. A
            # document that states a date for its milestone now carries it
            # (stated_deadline, via 11 and 08) and 07, which owns the
            # timeline, compares it with the tracked date.
            stated = payload.get("stated_deadline")
            contradicts = payload.get("contradicts_tracked_deadline") or (
                stated is not None and entry is not None
                and str(stated) != str(entry.get("deadline")))
            if contradicts:
                if entry is not None:
                    # the artifact does not satisfy the milestone; the date
                    # on the timeline stays as tracked until you decide
                    entry["contradicted_by"] = payload.get("artifact_ref")
                self.hub.ingest_spoke_trace(
                    "07", env.envelope_id,
                    thought=f"received artifact contradicts the tracked "
                            f"deadline for {milestone!r} - halting this "
                            f"milestone, human gets both items",
                    result="halted: artifact contradiction")
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"artifact contradicts tracked "
                                             f"deadline: {milestone}",
                                   "tracked_deadline": (entry or {}).get("deadline"),
                                   "artifact_states": stated,
                                   "artifact_ref": payload.get("artifact_ref"),
                                   "doc_type": payload.get("doc_type"),
                                   "agent": "07"})
                if stated is not None:
                    # the calendar tracks both dates (Agent 18 tuple 6)
                    if entry is not None and entry.get("deadline"):
                        self.hub.send(_env("07", "18", "deadline.alert", ctx,
                                           {"milestone": milestone,
                                            "deadline": entry["deadline"]}))
                    self.hub.send(_env("07", "18", "deadline.alert", ctx,
                                       {"milestone": milestone, "deadline": stated,
                                        "source": "artifact",
                                        "artifact_ref": payload.get("artifact_ref")}))
                return

            if milestone == "inspection" and payload.get("report_received"):
                # tuple 6: log + distribute; repair NEGOTIATION is human-only.
                # D-A14/D-A15 (owner decisions 2026-10-28, findings AD, AG):
                # "distribute" is the owner's job (no parties list, nothing
                # sends a file), so the owner gets ONE item per report: a
                # legal-line alert when repair requests are present or not
                # stated, a plain queue item when the sender stated none.
                repairs = payload.get("repair_requests_present")
                self.hub.send(_env("07", "14", "interaction.log", ctx,
                                   {"kind": "inspection_report_received",
                                    "repair_requests": ("present" if repairs is True else
                                                        "none" if repairs is False else
                                                        "not stated")}))
                send_line = "send the report to the contract parties"
                if repairs is False:
                    self.hub.send(_env("07", "queue", "clarification.request", ctx,
                                       {"reason": f"Inspection report received "
                                                  f"({payload.get('today') or 'date not stated'}): "
                                                  f"no repair requests stated - {send_line}"}))
                else:
                    state = "present" if repairs is True else "not stated"
                    self.hub.escalate("escalation.legal_line",
                                      {"client_context_id": ctx,
                                       "trigger": f"Inspection report received: repair "
                                                 f"requests {state} - repair negotiation "
                                                 f"is yours, human-only; {send_line}",
                                       "agent": "07"})
                if entry:
                    entry["satisfied"] = True
                    entry["artifact"] = "inspection_report"
                return

            if milestone == "appraisal" and "appraised_value" in payload:
                contract_price = payload.get("contract_price")
                if contract_price and payload["appraised_value"] < contract_price:
                    # tuple 7: log the fact, all options human, never draft
                    # gap strategies
                    self.hub.escalate("escalation.legal_line",
                                      {"client_context_id": ctx,
                                       "trigger": f"appraisal "
                                                 f"{payload['appraised_value']} "
                                                 f"below contract price "
                                                 f"{contract_price} - all "
                                                 f"options are human",
                                       "agent": "07"})
                if entry:
                    entry["satisfied"] = True
                    entry["artifact"] = "appraisal_report"
                return

            if milestone == "title" and payload.get("exception_found"):
                # tuple 9: log verbatim, never characterize severity
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"title exception: "
                                             f"{payload.get('exception_text')!r} "
                                             f"(logged verbatim, not "
                                             f"characterized)",
                                   "agent": "07"})
                return

            if milestone == "earnest_money" and not payload.get("receipt_confirmed"):
                # tuple 11: money milestones never get benefit of the doubt
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "earnest money receipt not "
                                             "confirmed by deadline",
                                   "agent": "07"})
                return

            if milestone == "closing" and payload.get("artifact_on_file"):
                if entry:
                    entry["satisfied"] = True
                    entry["artifact"] = payload.get("artifact_ref")
                # Contract fix, found 2026-07-17 (same defect class as the
                # 19->13 empty-contract bug): this send carried only
                # {"closed": True}. 16 reads close_date (without it the
                # 30/90/365 post-close check-ins NEVER fire) and 15 reads
                # commission_amount (without it every commission record is
                # None-driven). close_date is 07's own tracked truth - the
                # closing milestone's deadline. commission_amount has no
                # upstream source anywhere in this identity yet; sending
                # it when present (rather than inventing one) keeps that
                # gap visible instead of papered over - see the review
                # findings, owner decision required on its origin.
                closed_payload = {"closed": True,
                                  "close_date": (entry or {}).get("deadline"),
                                  "commission_amount":
                                      payload.get("commission_amount"),
                                  "sale_price": payload.get("sale_price"),
                                  "signed_docs_only":
                                      payload.get("signed_docs_only", False)}
                # owner decision 2026-10-21 (P09 walkthrough): milestones still
                # open at closing are named to the broker and the close waits.
                # Continue closes it, the open ones recorded as waived by the
                # broker; cancel leaves the deal open.
                still_open = sorted(m for m, e in self.timelines.get(ctx, {}).items()
                                    if m != "closing" and not e.get("satisfied"))
                if still_open:
                    self.pending_closings[ctx] = {"payload": closed_payload,
                                                  "open": still_open}
                    self.hub.ingest_spoke_trace(
                        "07", env.envelope_id,
                        thought=f"settlement statement on file but {still_open} still open - "
                                f"closing held for the broker",
                        result="held: open milestones at closing")
                    hold_for_human(self.hub, "07", ctx, "transaction.closed",
                                   f"the settlement statement is on file, but these milestones "
                                   f"are still open: {', '.join(still_open)}. Continue = close "
                                   f"the deal, the open ones recorded as waived by you; cancel = "
                                   f"leave it open.",
                                   {"open_milestones": still_open})
                    return
                self._close(ctx, closed_payload, env.envelope_id)
                return

            if entry is not None and payload.get("artifact_on_file"):
                entry["satisfied"] = True
                entry["artifact"] = payload.get("artifact_ref")
                self.hub.send(_env("07", "14", "interaction.log", ctx,
                                   {"kind": "milestone_satisfied",
                                    "milestone": milestone}))
                return
            # nothing to change on the timeline - say so on the record
            # (silent-handler sweep 2026-10-11: this branch left no trace)
            self.hub.ingest_spoke_trace(
                "07", env.envelope_id,
                thought=f"doc.status {payload.get('status')!r} for "
                        f"{payload.get('doc_type')!r} (milestone {milestone!r}) - "
                        f"{'not on this timeline' if entry is None else 'no artifact on file'}; "
                        f"timeline unchanged",
                result="no timeline change")
            return

        if env.intent == "deliverable.release":
            milestone = payload.get("milestone")
            if ctx in self.vendor_requests_pending:
                self.vendor_requests_pending[ctx].pop(milestone, None)
                self.hub.send(_env("07", "18", "agent.status", ctx,
                                   {"waiting_on": f"vendor_scheduling:{milestone}",
                                    "resolved": True}))
            self.hub.ingest_spoke_trace(
                "07", env.envelope_id,
                thought=f"vendor deliverable received for {milestone!r} - "
                        f"scheduling confirmed, clearing the hold-up timer "
                        f"for this milestone",
                result="vendor_request_cleared")
            self.hub.send(_env("07", "14", "interaction.log", ctx,
                               {"kind": "vendor_deliverable_received",
                                "milestone": milestone}))
            return

    def check_vendor_holdups(self, ctx: str, today: str):
        """7-day hold-up timer to HITL: if a vendor.request has gone
        unanswered (no deliverable.release) for 7+ days, that's a hold-up
        worth a human's attention on its own - independent of, and faster
        than, waiting for the milestone deadline itself to lapse."""
        import datetime
        pending = self.vendor_requests_pending.get(ctx, {})
        today_d = datetime.date.fromisoformat(today)
        # once per (context, milestone), like overdue deadlines (scene run
        # 2026-10-11: the same hold-up escalated again on every daily sweep)
        if not hasattr(self, "_holdup_alerted"):
            self._holdup_alerted: set = set()
        flagged = []
        for milestone, sent_date in list(pending.items()):
            sent_d = datetime.date.fromisoformat(sent_date)
            if ((today_d - sent_d).days >= self.vendor_holdup_days
                    and (ctx, milestone) not in self._holdup_alerted):
                self._holdup_alerted.add((ctx, milestone))
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"vendor scheduling for "
                                             f"{milestone!r} unconfirmed "
                                             f"after {self.vendor_holdup_days} "
                                             f"days - hold-up to HITL",
                                   "agent": "07"})
                flagged.append(milestone)
        return flagged

    def _amend_milestone(self, ctx: str, amendment, env: Envelope):
        """D-A5 (owner decision 2026-10-28, finding AB): a signed amendment
        changes ONE milestone's date. Every other milestone, and whether this
        one is met, stays as it is; the calendar moves the block; old date,
        new date and the amendment are on the record. Before, the only way
        to change a date was to load the whole timeline again, which reset
        every milestone to not met and re-sent every request."""
        import datetime
        a = amendment if isinstance(amendment, dict) else {}
        milestone, new_date, ref = a.get("milestone"), a.get("new_date"), a.get("amendment_ref")
        entry = self.timelines.get(ctx, {}).get(milestone)
        problem = None
        if entry is None:
            problem = f"milestone {milestone!r} is not on this timeline"
        elif not ref:
            problem = "no amendment_ref - a date changes only with a signed amendment"
        else:
            try:
                datetime.date.fromisoformat(str(new_date))
            except ValueError:
                problem = f"new_date {new_date!r} is not a date (YYYY-MM-DD)"
        if problem:
            self.hub.send(_env("07", "queue", "clarification.request", ctx,
                               {"reason": f"milestone amendment refused: {problem}; "
                                          f"nothing changed"}))
            return "refused"
        old = entry["deadline"]
        entry["deadline"] = new_date
        entry["amendment_ref"] = ref
        if hasattr(self, "_overdue_alerted"):
            self._overdue_alerted.discard((ctx, milestone))
        self.hub.ingest_spoke_trace(
            "07", env.envelope_id,
            thought=f"signed amendment {ref!r}: {milestone!r} moves {old!r} -> "
                    f"{new_date!r}; every other milestone and its met/not met "
                    f"state unchanged",
            result="milestone amended")
        self.hub.send(_env("07", "14", "interaction.log", ctx,
                           {"kind": "milestone_amended", "milestone": milestone,
                            "old_date": old, "new_date": new_date, "amendment_ref": ref}))
        self.hub.send(_env("07", "18", "deadline.alert", ctx,
                           {"milestone": milestone, "deadline": new_date, "tracked": True,
                            "amended_from": old}))
        return "amended"

    def check_deadlines(self, ctx: str, today: str):
        """Alert lead time is configuration, not judgment - called by an
        external scheduler with today's date. Multiple deadlines landing
        the same day get individual alerts (tuple 4), never summarized.

        Fixed 2026-07-18 (found by the first end-to-end P09 run): this
        only alerted on deadline == today, an EXACT date match - so if
        the sweep missed the due date (scheduler down a day, timeline
        loaded late), an unsatisfied milestone went silently overdue
        FOREVER. Now an unsatisfied milestone whose date has passed
        alerts as overdue=True, once (tracked in _overdue_alerted, never
        spammed daily), through the same 11/18 lanes - and financing-
        contingency overdue still takes its legal-line escalation."""
        timeline = self.timelines.get(ctx, {})
        if not hasattr(self, "_overdue_alerted"):
            self._overdue_alerted: set = set()
        due_today = [(m, e) for m, e in timeline.items()
                    if not e["satisfied"] and e["deadline"] == today]
        overdue = [(m, e) for m, e in timeline.items()
                   if not e["satisfied"] and e.get("deadline")
                   and e["deadline"] < today
                   and (ctx, m) not in self._overdue_alerted]
        for milestone, entry in overdue:
            self._overdue_alerted.add((ctx, milestone))
            self.hub.ingest_spoke_trace(
                "07", f"overdue-{ctx}-{milestone}",
                thought=f"milestone {milestone!r} deadline "
                        f"{entry['deadline']!r} has PASSED unsatisfied "
                        f"(today {today!r}) - alerting as overdue; a "
                        f"deadline engine that misses the due date and "
                        f"then never speaks again is the silent-failure "
                        f"class this swarm exists to kill",
                result="overdue_alert_issued")
            self.hub.send(_env("07", "11", "deadline.alert", ctx,
                               {"milestone": milestone,
                                "deadline": entry["deadline"],
                                "overdue": True}))
            self.hub.send(_env("07", "18", "deadline.alert", ctx,
                               {"milestone": milestone,
                                "deadline": entry["deadline"],
                                "overdue": True}))
            if milestone == "financing_contingency":
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "financing contingency date "
                                             "passed with no removal on "
                                             "file - never assume waived",
                                   "agent": "07"})
            if milestone == "earnest_money":
                # tuple 11 (2026-10-14, tuple runs: this deadline passed with
                # only a client-facing alert, no escalation)
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"earnest money receipt not confirmed by the "
                                             f"deadline ({entry['deadline']}) - money "
                                             f"milestones never get benefit of the doubt",
                                   "agent": "07"})
        for milestone, entry in due_today:
            self.hub.send(_env("07", "11", "deadline.alert", ctx,
                               {"milestone": milestone, "deadline": today}))
            self.hub.send(_env("07", "18", "deadline.alert", ctx,
                               {"milestone": milestone, "deadline": today}))
            if milestone == "financing_contingency":
                # tuple 8: date passes with no removal on file -> alert
                # same hour, never assume waived
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "financing contingency date "
                                             "passed, no removal on file",
                                   "agent": "07"})
        return due_today
