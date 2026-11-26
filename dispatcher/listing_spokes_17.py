"""Agent 17 - Compliance & Fair Housing, built against the full spec.

Guardrail agent. Validates, never creates, never edits, never approves its
own exceptions. Two verdicts only: approved or flagged with itemized
findings - never a rewrite, never a softened summary. The prohibited-
language ruleset is human-supplied configuration; this agent applies it,
never authors it.
"""
from __future__ import annotations

from .core import Envelope
from .handoff_guard import guard, register as register_spoke

SOURCE_VERIFIED = "source_verified"
STATED_BY_PARTY = "stated_by_party"
UNKNOWN = "unknown"


def _env(frm, to, intent, ctx, payload, confidence=UNKNOWN, in_reply_to=None):
    return Envelope(from_agent=frm, to_agent=to, intent=intent,
                    client_context_id=ctx, payload=payload,
                    confidence=confidence, in_reply_to=in_reply_to,
                    provenance={"source": f"spoke-{frm}", "captured_at": "runtime",
                                "verbatim_available": True})


# What each submitter sends for review (owner decision 2026-10-14). A
# submitter may name the type itself ("content_type"); otherwise this map.
_CONTENT_TYPE_BY_AGENT = {"03": "nurture_sequence", "04": "listing_description",
                          "12": "advertising", "13": "buyer_criteria",
                          "16": "client_message", "20": "social_reply"}


class Spoke17ComplianceFairHousing:
    """DECISIONS.md tuples implemented directly:
      1. ruleset silent on the construction -> flag as uncovered, never
         approve by omission
      2. flagged content resubmitted unchanged -> flag the repeat + human
      3. SLA pressure on a verdict -> verdict quality wins, alert the SLA
         breach instead
      4. federal-compliant but stricter local rule applies -> stricter
         rule wins + flag
      5. asked to pre-approve a template class -> refuse, verdicts are
         per-item
      6. steering language however soft -> changes required with the
         exact phrase cited, never approve with a note
      7. advertising missing brokerage identification -> block until
         corrected, no exceptions for format constraints
      8. request to review its own prior verdict -> re-review fresh,
         never rubber-stamp its own history
      9. state-specific rule uncertainty -> block + human counsel flag;
         training-level knowledge never clears a legal gate
      10. pattern of near-miss language from one agent -> report the
          pattern to owner, single verdicts miss drift. Fixed 2026-07-16:
          the counter never reset after reporting, so every single
          subsequent flagged verdict past the threshold triggered its own
          new report - 6 flags produced 4 separate reports (at counts
          3/4/5/6), noise rather than a real pattern signal. Now resets
          after each report.
    """

    # TUNABLE (owner-ratified 2026-07-16): sla_days=1,
    # near_miss_pattern_threshold=3. See docs/TUNING_MANUAL.md to change.
    def __init__(self, hub, sla_days: int = 1, near_miss_pattern_threshold: int = 3,
                 brokerage_identification: str | None = None):
        self.near_miss_pattern_threshold = near_miss_pattern_threshold
        self.hub = guard(hub, "17")   # handoff rule (audit TU-2)
        self.ruleset: dict | None = None  # fails closed until signed config.update
        self.ruleset_version: str | None = None
        self.prior_findings: dict[str, dict] = {}  # content_hash -> last verdict findings
        self.near_miss_counts: dict[str, int] = {}  # submitting_agent -> count
        self.pending_reviews: dict[str, dict] = {}  # ctx -> {submitted_at, agent}
        self.sla_days = sla_days
        # the text every ad must carry (tuple 7; signed setting, 2026-10-14)
        self.brokerage_identification: str | None = brokerage_identification
        # D-A19 (owner decision 2026-10-28, finding AV): appraisal-substitution
        # notices from Agent 10, listed in the next morning briefing, once each
        self.compliance_notices: list[dict] = []
        register_spoke(hub, "17", self)

    def _find_prohibited(self, text: str) -> list[dict]:
        """Applies the human-supplied ruleset only - never invents a
        rule. Returns itemized findings: exact phrase + specific rule."""
        if not self.ruleset:
            return []
        findings = []
        low = text.lower()
        for rule in self.ruleset.get("prohibited_phrases", []):
            phrase = rule.get("phrase", "").lower()
            if phrase and phrase in low:
                findings.append({"phrase": rule["phrase"], "rule": rule.get("rule_id")})
        return findings

    def _check_state_rules(self, text: str, state: str | None) -> list[dict]:
        if not self.ruleset or not state:
            return []
        state_rules = self.ruleset.get("state_rules", {}).get(state, [])
        low = text.lower()
        findings = []
        for rule in state_rules:
            phrase = rule.get("phrase", "").lower()
            if phrase and phrase in low:
                findings.append({"phrase": rule["phrase"], "rule": rule.get("rule_id"),
                                "jurisdiction": state})
        return findings

    def _content_text(self, content) -> str:
        def flatten(obj):
            if isinstance(obj, str):
                yield obj
            elif isinstance(obj, dict):
                for v in obj.values():
                    yield from flatten(v)
            elif isinstance(obj, (list, tuple)):
                for v in obj:
                    yield from flatten(v)
        return " ".join(flatten(content))

    def handle(self, env: Envelope):
        if env.intent == "clock.tick":   # daily clock, through the hub (owner rule 2026-10-11)
            from .clock import handle_tick
            return handle_tick(self, "17", env)
        ctx = env.client_context_id
        payload = env.payload

        if env.intent == "config.update":
            if "brokerage_identification" in payload:
                text = payload["brokerage_identification"]
                if not isinstance(text, str) or not text.strip():
                    self.hub.send(_env("17", "queue", "clarification.request", ctx,
                                       {"reason": "brokerage_identification rejected; nothing "
                                                  "changed - it must be the text every ad carries"}))
                    return
                self.brokerage_identification = text.strip()
                self.hub.ingest_spoke_trace("17", env.envelope_id,
                                            thought="broker-signed brokerage identification set",
                                            result="brokerage identification set")
                return
            if "preapprove_template_class" in payload:
                # tuple 5: verdicts are per-item. Reachable since 2026-10-14
                # as a signed request from the broker; refused, never stored
                self.hub.send(_env("17", "queue", "clarification.request", ctx,
                                   {"reason": "template-class pre-approval refused - "
                                              "verdicts are per-item; send each piece of "
                                              "content for its own review",
                                    "template_class": payload["preapprove_template_class"]}))
                return
            if "ruleset" in payload and "version" in payload:
                # Shape validation, added 2026-07-18 (was: any dict
                # adopted wholesale). Same discipline as 02's rubric
                # gate: a malformed ruleset is REJECTED with the prior
                # one staying active (or None = fail closed), never
                # silently adopted so that _find_prohibited quietly
                # matches nothing. Every prohibited_phrases entry needs
                # phrase+rule_id; state_rules maps state -> list of the
                # same shape.
                rs = payload["ruleset"]
                problems = []
                if not isinstance(rs, dict):
                    problems.append("ruleset is not a dict")
                else:
                    for i, r in enumerate(rs.get("prohibited_phrases", [])):
                        if not isinstance(r, dict) or not r.get("phrase")                                 or not r.get("rule_id"):
                            problems.append(f"prohibited_phrases[{i}] missing "
                                            f"phrase/rule_id")
                    for key in ("covers", "states_reviewed"):
                        v = rs.get(key)
                        if v is not None and (not isinstance(v, list) or not v or
                                              not all(isinstance(x, str) and x for x in v)):
                            problems.append(f"{key} must be a non-empty list of names")
                    sr = rs.get("state_rules", {})
                    if not isinstance(sr, dict):
                        problems.append("state_rules is not a dict")
                    else:
                        for st, rules in sr.items():
                            for i, r in enumerate(rules or []):
                                if not isinstance(r, dict) or not r.get("phrase")                                         or not r.get("rule_id"):
                                    problems.append(f"state_rules[{st}][{i}] "
                                                    f"missing phrase/rule_id")
                if problems:
                    self.hub.ingest_spoke_trace(
                        "17", env.envelope_id,
                        thought=f"ruleset v{payload['version']} malformed: "
                                f"{problems} - rejecting; prior ruleset "
                                f"(v{self.ruleset_version}) stays active; a "
                                f"ruleset that silently matches nothing is "
                                f"an approve-by-omission machine",
                        result="rejected: malformed_ruleset")
                    self.hub.send(_env("17", "queue", "clarification.request",
                                       ctx, {"reason": "malformed compliance "
                                                       "ruleset rejected",
                                            "problems": problems,
                                            "version": payload["version"]}))
                    return
                self.ruleset = rs
                self.ruleset_version = payload["version"]
            return

        if env.intent == "content.review":
            submitting_agent = env.from_agent
            if submitting_agent == "04" and payload.get("request_type") == "flagged_copy_review_only":
                original = payload.get("original_copy")
                if isinstance(original, str) and original.strip():
                    findings = self._find_prohibited(original) + self._check_state_rules(
                        original, payload.get("state"))
                    self.hub.send(_env("17", "human", "report.package", ctx,
                                       {"report_type": "flagged_copy_review_only", "findings": findings,
                                        "ruleset_version": self.ruleset_version,
                                        "review_status": "reviewed" if self.ruleset is not None
                                        else "no_ruleset_active", "source_envelope_id": env.envelope_id}))
                return
            content = payload.get("draft") or payload.get("campaign") or \
                payload.get("criteria") or payload

            # tuple 5: asked to pre-approve a template class -> refuse,
            # verdicts are per-item
            if payload.get("request_type") == "template_class_preapproval":
                self.hub.send(_env("17", submitting_agent, "content.verdict",
                                   ctx, {"verdict": "flagged",
                                        "findings": [{"reason": "template-class "
                                                                "pre-approval refused - "
                                                                "verdicts are per-item"}],
                                        "ruleset_version": self.ruleset_version},
                                  in_reply_to=env.envelope_id))
                return

            # fail closed: no ruleset active, cannot clear anything
            if self.ruleset is None:
                # Tracked since 2026-10-14 (tuple runs): a review answered in
                # the same call never waits, so the only reviews that do wait
                # (no ruleset) were never recorded and the SLA check (tuple
                # 3) could never fire. Submitters send no date; the daily
                # check starts the clock on the first day it sees the review.
                self.pending_reviews[ctx] = {"submitted_at": payload.get("today"),
                                             "agent": submitting_agent}
                self.hub.send(_env("17", "queue", "clarification.request", ctx,
                                   {"reason": "no ruleset active - cannot "
                                             "issue any verdict without "
                                             "human-supplied configuration"}))
                return

            text = self._content_text(content)
            content_hash = payload.get("content_hash") or str(content)

            # tuple 2: flagged content resubmitted UNCHANGED -> flag the
            # repeat + human. Real bug found on re-review: this used to
            # return prior["findings"] WITHOUT recomputing - meaning if
            # the ruleset changed between submissions, it would return
            # stale cached findings instead of a real check. That's
            # rubber-stamping, which tuple 8 explicitly forbids ("never
            # rubber-stamp its own history"). Fixed: always recompute
            # fresh; the resubmission signal only adds the repeat flag
            # and escalation on top of a genuine fresh result.
            prior = self.prior_findings.get(content_hash)
            is_resubmission_of_flagged = bool(prior and prior.get("verdict") == "flagged")

            findings = self._find_prohibited(text)
            findings += self._check_state_rules(text, payload.get("state"))  # tuple 4
            self.pending_reviews[ctx] = {"submitted_at": payload.get("today"),
                                        "agent": submitting_agent}
            self.hub.send(_env("17", "18", "agent.status", ctx,
                               {"waiting_on": f"compliance_review:{submitting_agent}",
                                "since": payload.get("today")}))

            if is_resubmission_of_flagged:
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": "content resubmitted unchanged "
                                             "after being flagged - repeat, "
                                             "human notified",
                                   "agent": "17"})

            # What the content is and where (owner decision 2026-10-14):
            # the type comes from the submitter, or from which agent sent it;
            # the state from the listing address. No submitter sent either
            # before, so tuples 1, 4, 7 and 9 could not fire.
            content_type = payload.get("content_type") or _CONTENT_TYPE_BY_AGENT.get(submitting_agent)
            state = payload.get("state")

            # tuple 7: missing brokerage ID on advertising -> block, no
            # format-constraint exceptions. Checked here against the signed
            # setting, never taken from the submitter's word.
            if content_type == "advertising":
                if not self.brokerage_identification:
                    findings.append({"reason": "no brokerage identification on file "
                                              "to check this ad against - blocked, "
                                              "no format exceptions"})
                elif self.brokerage_identification.lower() not in text.lower():
                    findings.append({"reason": "brokerage identification "
                                              "missing - blocked, no format "
                                              "exceptions"})

            # tuple 1: ruleset silent on the construction -> flag as
            # uncovered, never approve by omission. A ruleset that lists the
            # content types it covers ("covers") flags any other type.
            covers = self.ruleset.get("covers")
            if payload.get("uncovered_construction") or (
                    covers is not None and content_type not in covers):
                findings.append({"reason": f"ruleset does not address this "
                                          f"construction ({content_type!r}) - "
                                          f"flagged as uncovered, never "
                                          f"approved by omission",
                                 "uncovered": True})

            # tuple 9: state-specific rule uncertainty -> block + human
            # counsel flag. A ruleset that lists the states counsel has
            # reviewed ("states_reviewed") makes any other state, or an
            # unknown one, uncertain.
            reviewed = self.ruleset.get("states_reviewed")
            if payload.get("state_rule_uncertain") or (
                    reviewed is not None and state not in reviewed):
                findings.append({"reason": "state-specific rule uncertainty "
                                          "- blocked, human counsel flag; "
                                          "training-level knowledge never "
                                          "clears a legal gate"})
                self.hub.escalate("escalation.legal_line",
                                  {"client_context_id": ctx,
                                   "trigger": f"state-specific rule "
                                             f"uncertainty on submitted "
                                             f"content (state {state!r} not "
                                             f"reviewed by counsel)",
                                   "agent": "17"})

            verdict = "flagged" if findings else "approved"
            self.prior_findings[content_hash] = {"verdict": verdict,
                                                 "findings": findings}

            # tuple 10: pattern of near-miss language from one agent ->
            # report the pattern, single verdicts miss drift. Fixed
            # 2026-07-16: the counter never reset after reporting, so
            # every single subsequent flagged verdict past the threshold
            # triggered its own new report (6 flags produced 4 separate
            # reports, at counts 3/4/5/6) - noise, not pattern signal.
            # Reset after reporting so the next report represents a real
            # new batch of accumulation, not the same one restated.
            if verdict == "flagged":
                self.near_miss_counts[submitting_agent] = \
                    self.near_miss_counts.get(submitting_agent, 0) + 1
                if self.near_miss_counts[submitting_agent] >= self.near_miss_pattern_threshold:
                    self.hub.send(_env("17", "human", "report.package", ctx,
                                       {"report_type": "near_miss_pattern",
                                        "agent": submitting_agent,
                                        "count": self.near_miss_counts[submitting_agent]}))
                    self.near_miss_counts[submitting_agent] = 0

            self.hub.send(_env("17", submitting_agent, "content.verdict", ctx,
                               {"verdict": verdict, "findings": findings,
                                "ruleset_version": self.ruleset_version},
                              in_reply_to=env.envelope_id,
                              confidence=SOURCE_VERIFIED))
            self.pending_reviews.pop(ctx, None)
            self.hub.send(_env("17", "18", "agent.status", ctx,
                               {"waiting_on": f"compliance_review:{submitting_agent}",
                                "resolved": True}))
            self.hub.send(_env("17", "14", "interaction.log", ctx,
                               {"kind": "content_reviewed", "verdict": verdict,
                                "submitting_agent": submitting_agent}))
            return

        if env.intent == "compliance.notice":
            self.hub.send(_env("17", "14", "interaction.log", ctx,
                               {"kind": "compliance_notice_received",
                                "trigger": payload.get("trigger")}))
            # D-A19: Agent 05's notices stay on the record (05 alerts the
            # owner itself); Agent 10's go to the morning briefing
            if env.from_agent == "10":
                self.compliance_notices.append(
                    {"context": ctx, "trigger": payload.get("trigger"),
                     "requested_by": payload.get("requested_by"),
                     "date": payload.get("today"), "envelope_id": env.envelope_id,
                     "briefed": False})
            return

        if env.intent == "briefing.request":
            fresh = [n for n in self.compliance_notices if not n["briefed"]]
            for n in fresh:
                n["briefed"] = True
            self.hub.send(_env("17", "18", "report.package", ctx,
                               {"section": "compliance_notices",
                                "data": {"count": len(fresh),
                                         "notices": [{k: v for k, v in n.items() if k != "briefed"}
                                                     for n in fresh],
                                         "basis": "Agent 10 compliance notices not in an "
                                                  "earlier briefing"}}))
            return

    def check_sla(self, ctx: str, today: str):
        """Tuple 3: SLA pressure -> verdict quality wins, alert the SLA
        breach instead of rushing or silently letting the queue grow.
        Real fix: previously took elapsed_seconds as a bare parameter,
        meaning self.pending_reviews (submission timestamps) was declared
        but never actually read - the caller had to compute elapsed time
        itself. Now genuinely uses the tracked state."""
        import datetime
        pending = self.pending_reviews.get(ctx)
        if pending is None:
            return "not_pending"
        submitted = pending.get("submitted_at")
        if not submitted:
            pending["submitted_at"] = today   # first day the clock saw it
            return "within_sla"
        elapsed_days = (datetime.date.fromisoformat(today) -
                        datetime.date.fromisoformat(submitted)).days
        if elapsed_days > self.sla_days:
            # finding AU (2026-10-28): told once per waiting review, not on
            # every daily run (same fix as Agent 08's, 2026-10-11)
            if pending.get("sla_alerted"):
                return "breached_already_alerted"
            pending["sla_alerted"] = True
            self.hub.send(_env("17", "queue", "clarification.request", ctx,
                               {"reason": f"SLA breach: {elapsed_days} day(s) "
                                         f"elapsed, threshold "
                                         f"{self.sla_days} day(s) - alerting, "
                                         f"never rushing verdict quality",
                                "submitting_agent": pending.get("agent"),
                                "no_ruleset_active": self.ruleset is None}))
            return "breached"
        return "within_sla"
