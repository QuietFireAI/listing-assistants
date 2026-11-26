"""Agent 16 - After-Close & Referral, built against the full spec.

Operates strictly from the human-supplied client list - the list is the
authority, never an inferred or assumed inclusion. Opt-out halts every
touch for that contact same-day. Referral incentives are always a
human/counsel decision, never this agent's call.
"""
from __future__ import annotations

from .core import Envelope
from .handoff_guard import guard, register as register_spoke

SOURCE_VERIFIED = "source_verified"
STATED_BY_PARTY = "stated_by_party"
UNKNOWN = "unknown"

_NEW_BUSINESS_WORDS = ("thinking of selling", "looking to buy again",
                      "want to list", "ready to move")
_PRICING_WORDS = ("what's my house worth", "what is my house worth",
                 "what would it sell for now")
_INCENTIVE_WORDS = ("gift card", "referral bonus", "pay you for",
                   "reward for referring")


def _env(frm, to, intent, ctx, payload, confidence=UNKNOWN):
    return Envelope(from_agent=frm, to_agent=to, intent=intent,
                    client_context_id=ctx, payload=payload,
                    confidence=confidence,
                    provenance={"source": f"spoke-{frm}", "captured_at": "runtime",
                                "verbatim_available": True})


class Spoke16AfterCloseReferral:
    """DECISIONS.md tuples implemented directly:
      1. adverse life event on record -> hold the touch, human decides
      2. opt-out mid-cycle -> halt ALL touches for that contact same-day.
         Fixed 2026-07-16: 4 of the 5 touch-generating paths (refi alerts,
         referral solicitations, review requests, post-close check-ins)
         silently swallowed a block with zero signal anywhere - only
         date.trigger produced any record. A human auditing why a contact
         never got a scheduled touch had nothing to look at. Every blocked
         touch now logs consistently via interaction.log, whatever the
         touch type or block reason (opt-out, adverse event, stale, or
         not on list).
      3. past client signals new business -> lead.captured to 02, never
         negotiate
      4. greeting requested for someone not on the supplied list -> refuse,
         the list is the authority
      5. referral gift/incentive idea -> escalation.legal_line
      6. anniversary touch during a known distress event -> suppress,
         human decides
      7. past client asks a new-transaction question -> new context opened,
         routed as new lead; old context stays closed
      8. referral reward mention requested -> 17 gate first
      9. contact bounced/disconnected -> mark stale, no skip-tracing,
         re-permission is a human choice
    """

    def __init__(self, hub):
        self.hub = guard(hub, "16")   # handoff rule (audit TU-2)
        # The supplied client list IS the authority (tuple 4) - a context
        # not in this dict is refused, never assumed eligible.
        self.client_list: dict[str, dict] = {}
        self.opted_out: set[str] = set()  # tuple 2 - halts everything, human-only to clear
        self.adverse_event: dict[str, bool] = {}  # tuple 1/6 - human-only to clear
        self.stale_contacts: set[str] = set()  # tuple 9
        self.closed_transactions: dict[str, dict] = {}
        self.checkins_sent: dict[str, set[int]] = {}  # checkpoints released to the outbox
        self.pending_checkins: dict[str, dict] = {}
        self.blocked_checkins: dict[str, dict] = {}
        register_spoke(hub, "16", self)

    def _touch_blocked(self, ctx: str) -> str | None:
        """Single shared gate every touch path runs through - returns a
        block reason or None. Centralizing this avoids the field-mapping-
        by-hand risk of each touch type re-implementing its own version
        of the same three checks slightly differently."""
        if ctx not in self.client_list:
            return "not_on_supplied_list"
        if ctx in self.opted_out:
            return "opted_out"
        if self.adverse_event.get(ctx):
            return "adverse_event"
        if ctx in self.stale_contacts:
            return "stale_contact"
        return None

    def _log_blocked_touch(self, ctx: str, touch_kind: str, block: str):
        """Was: only date.trigger produced any record when a touch was
        suppressed - refi alerts, referral solicitations, review requests,
        and post-close check-ins all silently swallowed a block with zero
        signal anywhere, regardless of reason. A human auditing why a
        contact never got their 90-day check-in, or why a refi alert never
        went out, had nothing to look at. Now every blocked touch logs
        consistently, whatever the touch type."""
        self.hub.send(_env("16", "14", "interaction.log", ctx,
                           {"kind": "touch_blocked", "touch_type": touch_kind,
                            "reason": block}))

    def check_post_close_milestones(self, ctx: str, today: str):
        """Job component (the agent's own FIRST listed one): execute
        check-ins at 30, 90, and 365 days post-close. Found completely
        unimplemented while drafting the cadence config - date.trigger
        handling, feedback caps, and referral/review solicitation were
        all built, but this specific, explicitly-named mechanism never
        was. Schedule-driven, matching the established pattern (check_
        deadlines/check_vendor_holdups/check_sla)."""
        import datetime
        record = self.closed_transactions.get(ctx)
        if record is None or not record.get("close_date"):
            return "no_close_date"
        close_d = datetime.date.fromisoformat(record["close_date"])
        today_d = datetime.date.fromisoformat(today)
        days_since = (today_d - close_d).days
        sent = self.checkins_sent.setdefault(ctx, set())

        due = None
        for milestone in (30, 90, 365):
            if days_since >= milestone and milestone not in sent:
                due = milestone
                break
        if due is None:
            return "none_due"
        if ctx in self.pending_checkins:
            return f"pending:{self.pending_checkins[ctx]['day']}"

        block = self._touch_blocked(ctx)
        if block:
            self._log_blocked_touch(ctx, "post_close_checkin", block)
            return f"blocked:{block}"

        template = f"post_close_checkin_{due}day"
        request = _env("16", "11", "client.message.request", ctx, {"template": template})
        self.pending_checkins[ctx] = {"id": request.envelope_id, "template": template, "day": due}
        self.blocked_checkins.pop(ctx, None)
        result = self.hub.send(request)
        if due in sent:
            return f"released_to_outbox:{due}"
        if ctx in self.blocked_checkins:
            return f"blocked:{self.blocked_checkins[ctx]['reason']}"
        if result.get("status") in ("reject", "dead.letter"):
            self.pending_checkins.pop(ctx, None)
            return f"blocked:{result['status']}"
        return f"pending:{due}"

    def handle(self, env: Envelope):
        if env.intent == "clock.tick":   # daily clock, through the hub (owner rule 2026-10-11)
            from .clock import handle_tick
            return handle_tick(self, "16", env)
        ctx = env.client_context_id
        payload = env.payload

        if env.intent == "transaction.closed":
            self.closed_transactions[ctx] = {"close_date": payload.get("close_date")}
            return

        if env.intent == "client.message.outcome":
            pending = self.pending_checkins.get(ctx)
            if (pending is None or payload.get("request_id") != pending["id"]
                    or payload.get("template") != pending["template"]):
                return
            outcome = payload.get("outcome")
            if outcome not in ("blocked", "released_to_outbox"):
                return
            self.pending_checkins.pop(ctx)
            if outcome == "released_to_outbox":
                self.checkins_sent.setdefault(ctx, set()).add(pending["day"])
                self.hub.send(_env("16", "14", "interaction.log", ctx,
                                   {"kind": "post_close_checkin_released", "day": pending["day"],
                                    "request_id": pending["id"]}))
            else:
                reason = payload.get("reason") or "unknown"
                self.blocked_checkins[ctx] = {"reason": reason}
                if reason == "opted_out":
                    self.opted_out.add(ctx)
                self._log_blocked_touch(ctx, "post_close_checkin", reason)
            return

        if env.intent == "date.trigger":
            event_type = payload.get("event_type")
            block = self._touch_blocked(ctx)
            if block:
                # tuple 4: not on list -> refuse. tuple 1/6: adverse event
                # -> suppress, human decides. tuple 2: opted out -> halt.
                self.hub.ingest_spoke_trace(
                    "16", env.envelope_id,
                    thought=f"date.trigger {event_type!r} for ctx={ctx!r} "
                            f"blocked: {block} - no touch sent",
                    result=f"blocked: {block}")
                self._log_blocked_touch(ctx, "date_trigger_greeting", block)
                if block == "not_on_supplied_list":
                    self.hub.send(_env("16", "queue", "clarification.request",
                                       ctx, {"reason": "greeting requested for "
                                                       "a contact not on the "
                                                       "supplied list - "
                                                       "refused, the list is "
                                                       "the authority"}))
                return
            self.hub.send(_env("16", "11", "client.message.request", ctx,
                               {"template": f"{event_type}_greeting"}))
            self.hub.send(_env("16", "14", "interaction.log", ctx,
                               {"kind": "touch_sent", "event_type": event_type}))
            return

        if env.intent == "config.update":
            if "client_list_entry" in payload:
                entry = payload["client_list_entry"]
                self.client_list[ctx] = entry
                return
            if "opt_out" in payload:
                # tuple 2: halts ALL touches, same day, human-only to clear
                if payload["opt_out"]:
                    self.opted_out.add(ctx)
                else:
                    # explicit human reinstatement only - never automatic
                    self.opted_out.discard(ctx)
                return
            if "adverse_event" in payload:
                # tuple 1/6: human-only to set OR clear
                self.adverse_event[ctx] = bool(payload["adverse_event"])
                return
            if "contact_bounced" in payload:
                # tuple 9: mark stale, no skip-tracing - re-permission is
                # a human choice (does NOT auto-clear; a human must
                # explicitly re-add via client_list_entry after
                # re-establishing contact through their own channel)
                self.stale_contacts.add(ctx)
                return
            if "reinstate_contact" in payload:
                # Real gap found via recovery-path check: tuple 9 frames
                # re-permission as "a human choice" - implying a path
                # should exist - but nothing ever cleared stale_contacts.
                # Explicit human action only, never automatic.
                if payload["reinstate_contact"]:
                    self.stale_contacts.discard(ctx)
                return
            if "refi_rate_alert" in payload:
                rate = payload["refi_rate_alert"].get("rate")
                source = payload["refi_rate_alert"].get("source")
                if not source:
                    # provenance-carrying source only
                    self.hub.send(_env("16", "queue", "clarification.request",
                                       ctx, {"reason": "refi rate alert has "
                                                       "no provenance source "
                                                       "- not sent"}))
                    return
                block = self._touch_blocked(ctx)
                if block:
                    self._log_blocked_touch(ctx, "refi_rate_alert", block)
                    return
                # states the fact, never advice
                self.hub.send(_env("16", "11", "client.message.request", ctx,
                                   {"template": "refi_rate_fact",
                                    "rate": rate, "source": source},
                                   confidence=SOURCE_VERIFIED))
                return
            if "referral_solicitation_due" in payload:
                block = self._touch_blocked(ctx)
                if block:
                    self._log_blocked_touch(ctx, "referral_solicitation", block)
                    return
                self.hub.send(_env("16", "11", "client.message.request", ctx,
                                   {"template": "referral_solicitation"}))
                return
            if "review_request_due" in payload:
                block = self._touch_blocked(ctx)
                if block:
                    self._log_blocked_touch(ctx, "review_request", block)
                    return
                self.hub.send(_env("16", "11", "client.message.request", ctx,
                                   {"template": "review_request"}))
                return
            return

        if env.intent == "content.verdict":
            verdict = payload.get("verdict")
            self.hub.send(_env("16", "18", "agent.status", ctx,
                               {"waiting_on": "referral_reward_review",
                                "resolved": True}))
            self.hub.ingest_spoke_trace(
                "16", env.envelope_id,
                thought=f"compliance verdict on referral-reward mention: "
                        f"{verdict!r} - {'cleared' if verdict == 'approved' else 'not cleared, held'}",
                result=f"verdict: {verdict}")
            # nothing here answers the client, so the broker gets the verdict
            # (2026-10-12 doc review: the thread stopped at the trace)
            self.hub.send(_env("16", "queue", "clarification.request", ctx,
                               {"reason": f"Compliance (17) reviewed a past client's message mentioning "
                                          f"a referral reward: {verdict}. The reply to the "
                                          f"client is yours; nothing was sent.",
                                "verdict": verdict, "findings": payload.get("findings", [])}))
            return

        if env.intent == "lead.reply":
            message = str(payload.get("message", "")).lower()

            if any(w in message for w in _INCENTIVE_WORDS):
                # tuple 5: referral gift/incentive idea -> Legal Line
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": payload.get("message"),
                                   "agent": "16"})
                return

            if payload.get("mentions_referral_reward"):
                # tuple 8: referral reward mention -> 17 gate first. Since
                # 2026-10-14 the label comes from Agent 11's phrase tagger,
                # so a gift or incentive idea (tuple 5, legal line) is
                # checked first: the two lists overlap ("reward for
                # referring"), and the legal line is the stronger answer.
                # the client's own words are what 17 reviews (2026-10-12 doc
                # review: with no draft, 17 checked this agent's reason text)
                self.hub.send(_env("16", "17", "content.review", ctx,
                                   {"reason": "referral reward mention - "
                                             "inducement rules vary by state",
                                    "draft": payload.get("message", "")}))
                self.hub.send(_env("16", "18", "agent.status", ctx,
                                   {"waiting_on": "referral_reward_review",
                                    "since": payload.get("today")}))
                return

            if any(w in message for w in _PRICING_WORDS):
                # pricing advice -> hand off
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": payload.get("message"),
                                   "agent": "16"})
                return

            if any(w in message for w in _NEW_BUSINESS_WORDS):
                # tuple 3/7: new business signal -> lead.captured to 02,
                # NEW context, old context stays closed - never negotiate
                new_ctx = payload.get("new_lead_context_id", f"{ctx}-new")
                self.hub.send(_env("16", "02", "lead.captured", new_ctx,
                                   {"name": payload.get("name"),
                                    "source": "past_client_referral_signal",
                                    "original_context": ctx},
                                   confidence=STATED_BY_PARTY))
                self.hub.send(_env("16", "14", "interaction.log", ctx,
                                   {"kind": "new_business_signal_routed",
                                    "new_context": new_ctx}))
                return
            # Fixed 2026-10-11 (silent-handler sweep): a past client's reply
            # matching no rule above used to vanish. Logged and held for the
            # broker with the client's words.
            self.hub.ingest_spoke_trace(
                "16", env.envelope_id,
                thought="past-client reply matches no 16 rule - logging and "
                        "holding for a human with the client's words",
                result="held: unhandled_reply")
            self.hub.send(_env("16", "14", "interaction.log", ctx,
                               {"kind": "reply_received", "agent": "16",
                                "verbatim": payload.get("message")}))
            self.hub.send(_env("16", "queue", "clarification.request", ctx,
                               {"reason": "past-client reply needs a human: no "
                                          "Agent 16 rule covers it",
                                "verbatim": payload.get("message")}))
            return
