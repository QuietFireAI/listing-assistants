"""Agent 02 - Lead Qualification, built against the full spec.

Job Component #6 is binding: this agent APPLIES a human-supplied rubric
delivered via signed config.update. It never authors or drifts one.
DECISIONS.md tuple #2: no rubric = halt scoring, clarification, never score
from memory of a rubric. No rubric config exists anywhere in this identity
yet - so until one is signed and delivered, this agent fails closed on
scoring (it can still capture/hold leads; it just cannot tier them).
"""
from __future__ import annotations

from .core import Envelope
from .handoff_guard import guard, register as register_spoke
from .human_holds import hold_for_human, decision_of, register_resumer

SOURCE_VERIFIED = "source_verified"
STATED_BY_PARTY = "stated_by_party"
UNKNOWN = "unknown"

# Every key _score() actually reads off a rubric. A rubric missing any of
# these isn't covered by any DECISIONS.md tuple - per the doctrine's own
# root rule ("no suitable tuple covers the task: STOP"), a partial rubric
# gets rejected, not silently completed with hardcoded numbers. Job
# Component #6 is binding: this agent applies the rubric, it never
# authors or drifts it - backfilling a missing threshold with a baked-in
# default is authoring, however small.
from .lead_rubric import REQUIRED_RUBRIC_KEYS  # noqa: E402  (single definition, shared with the JEV fallback)

# the lead fields dispatcher/lead_rubric.py reads (both spellings)
RESCORE_INPUT_KEYS = ("budget", "stated_budget", "preapproval_doc", "preapproval_document",
                      "timeline_days", "stated_urgency", "financing_progress")


def _env(frm, to, intent, ctx, payload, confidence=UNKNOWN):
    return Envelope(from_agent=frm, to_agent=to, intent=intent,
                    client_context_id=ctx, payload=payload,
                    confidence=confidence,
                    provenance={"source": f"spoke-{frm}", "captured_at": "runtime",
                                "verbatim_available": True})


def engine_setting_problems(de) -> list[str]:
    """What is wrong with a signed decision_engine setting (empty = good).
    One function: Agent 02 applies the setting with it and the dispatcher
    keeps the signed allow_external with it (audit 37, 2026-11-03)."""
    problems = []
    if not isinstance(de, dict) or not de:
        problems.append("decision_engine must be a non-empty object")
    else:
        unknown = sorted(set(de) - {"allow_external", "confidence_floor"})
        if unknown:
            problems.append(f"unknown keys {unknown}")
        if "allow_external" in de and not isinstance(de["allow_external"], bool):
            problems.append("allow_external must be true or false")
        f = de.get("confidence_floor", 0.5)
        if isinstance(f, bool) or not isinstance(f, (int, float)) or not 0 <= f <= 1:
            problems.append("confidence_floor must be a number from 0 to 1")
    return problems


def lead_decision_record(ctx, res, floor):
    return {
        "agent": "02", "client_context_id": ctx, "engine": res.get("engine"),
        "coprocessor_status": res.get("coprocessor_status"),
        "is_fallback": res.get("is_fallback"), "status": res.get("status"),
        "tier": res.get("tier"), "score": res.get("score"),
        "confidence": res.get("confidence"), "floor": floor,
        "fallback_reason": res.get("fallback_reason"),
    }


class Spoke02LeadQualification:
    """Scores leads on readiness; assigns tier; routes hot/warm/dead.

    DECISIONS.md tuples implemented directly:
      1. score on a tier boundary -> lower tier assigned (not just noted),
         + flagged for human. Fixed 2026-07-16: the tier used to be
         computed via score>=threshold (the HIGHER tier), with a note
         appended claiming the lower tier was assigned - it wasn't. Now
         the lower tier is actually assigned before the note is written.
      2. rubric missing/unreadable -> halt, clarification. Fixed
         2026-07-16: previously only produced a silent interaction.log
         entry (tier=UNKNOWN); no clarification.request was ever sent, so
         nothing alerted a human that scoring was halted. A real
         clarification.request now fires for both this and tuple 12.
      3. lead demands a human -> hot path regardless of score
      4. stated urgency vs financing signals conflict -> financing wins,
         conflict logged
      5. tier oscillates a third time -> human review
      6. supplied rubric conflicts with a tuple -> tuple wins, conflict
         recorded verbatim, flagged - never silently picked. Fixed
         2026-07-17: tuple-governed behaviors (demands_human, agent_
         shopping) have no representation in the rubric schema - only
         REQUIRED_RUBRIC_KEYS are ever read, so an extra/unexpected key
         attempting to encode conflicting behavior was silently ignored
         before. Now flagged as a spec finding when it happens, not a
         silent no-op - the tuple still wins structurally either way.
      7. financing letter present but expired -> treated as no verification
      8. lead is an agent shopping for a client -> flagged, different track
      9. rubric update arrives unsigned -> N/A at this layer: the hub's own
         signature gate on config.update (an authority intent) means an
         unsigned rubric never reaches this handler at all; documented
         here as a defense-in-depth note, not re-implemented redundantly
      10. budget conflicts with pre-approval doc -> doc wins, logged
      11. re-score request on a context with an open escalation -> hold
      12. all rubric inputs unknown -> tier UNKNOWN, not COLD; now also
          sends clarification.request (see tuple 2)

    Not a tuple, but a real gap found and fixed 2026-07-16: a signed
    rubric missing any key _score() reads used to silently fall back to
    a hardcoded default (e.g. hot_threshold=70) - Job Component #6 says
    this agent applies the rubric, never authors or drifts it, and
    backfilling a threshold nobody actually specified is authoring. No
    tuple covers a partial rubric, so per the doctrine's own root rule
    it's now rejected outright (prior rubric stays active, or None),
    with a clarification.request naming exactly which keys are missing.
    """

    # TUNABLE (owner-ratified 2026-07-16): hot_lead_sla_seconds=300 (5 min).
    # See docs/TUNING_MANUAL.md to change.
    def __init__(self, hub, hot_lead_sla_seconds: int = 300):
        self.hub = guard(hub, "02")   # handoff rule (audit TU-2)
        self.rubric: dict | None = None          # None = fails closed
        self.rubric_version: str | None = None
        self.tier_history: dict[str, list[str]] = {}
        self.open_escalations: set[str] = set()
        # Draft default, industry-cited (speed-to-lead: 5 minutes) - a real
        # deployment overrides this via the same signed config.update path
        # once cadence_settings.json is ratified.
        self.hot_lead_sla_seconds = hot_lead_sla_seconds
        # Scoring engine (wired 2026-10-12): every score goes through the JEV
        # decision adapter. Default = its local engine, which IS this agent's
        # rubric (dispatcher/lead_rubric.py), so tiers are unchanged. Lead
        # data leaves the machine only after the broker signs
        # {"decision_engine": {"allow_external": true}} AND a JEV key is set.
        self.jev_allow_external = False
        self.jev_confidence_floor = 0.45
        self.held_for_calibration: dict[str, dict] = {}   # ctx -> lead payload
        register_spoke(hub, "02", self)
        register_resumer(hub, "02", self._resume)

    def _adapter(self):
        a = getattr(self.hub, "decision_adapter", None)
        if a is None:
            from .decision_adapter import JevDecisionAdapter
            a = JevDecisionAdapter()
        a.allow_external = self.jev_allow_external
        return a

    def _score(self, payload: dict, ctx: str = "", task=None) -> tuple[str, int | None, list[str]]:
        """Returns (tier, score_or_None, notes). Tier is UNKNOWN if the
        rubric is absent OR all scoring inputs are unknown - these are
        different reasons but the same tier, per tuple #12. Scoring goes
        through the JEV decision adapter (2026-10-12); its local engine is
        dispatcher/lead_rubric.py, this agent's rubric. A result below the
        confidence floor comes back as tier HELD_FOR_CALIBRATION."""
        if self.rubric is None:
            return "UNKNOWN", None, ["no rubric active - scoring halted"]
        adapter = self._adapter()
        res = adapter.evaluate_lead(ctx, payload, self.rubric,
                                    confidence_threshold=self.jev_confidence_floor)
        if not getattr(adapter, "records_lead_decisions", False):
            record = lead_decision_record(ctx, res, self.jev_confidence_floor)
            if task is not None:
                record.update(envelope_id=task.envelope_id, task_intent=task.intent)
            self.hub.audit.append("decision.lead", record)
        tier = res.get("tier")
        if tier not in ("HOT", "WARM", "COLD", "UNKNOWN", "HELD_FOR_CALIBRATION"):
            tier = "HELD_FOR_CALIBRATION"   # an engine answer this agent cannot act on holds
        return tier, res.get("score"), list(res.get("notes") or [])

    def _configure_engine(self, env: Envelope, de) -> None:
        """Signed {"decision_engine": {"allow_external": bool,
        "confidence_floor": 0..1}}. Rejected whole when anything is off."""
        problems = engine_setting_problems(de)
        if problems:
            self.hub.ingest_spoke_trace("02", env.envelope_id,
                                        thought=f"decision_engine setting rejected whole: {problems}",
                                        result="rejected: decision_engine")
            self.hub.send(_env("02", "queue", "clarification.request", env.client_context_id,
                               {"reason": "decision_engine setting rejected", "problems": problems}))
            return
        if "allow_external" in de:
            self.jev_allow_external = de["allow_external"]
        if "confidence_floor" in de:
            self.jev_confidence_floor = float(de["confidence_floor"])
        status = self._adapter().get_coprocessor_status()
        self.hub.audit.append("decision.engine", {
            "agent": "02", "allow_external": self.jev_allow_external,
            "confidence_floor": self.jev_confidence_floor, "engine": status.get("mode"),
            "tier": None, "confidence": None, "reason": status.get("reason")})
        self.hub.ingest_spoke_trace("02", env.envelope_id,
                                    thought=f"decision engine set by the broker's signature: "
                                            f"allow_external={self.jev_allow_external}, "
                                            f"floor={self.jev_confidence_floor}; mode now "
                                            f"{status.get('mode')}",
                                    result=f"decision_engine: {status.get('mode')}")

    def _resume(self, ws, decision_payload: dict):
        """The broker's signed decision on a lead held for calibration:
        continue = score it with this agent's own rubric and act on that
        tier; cancel = archive it, nothing sent."""
        ctx = ws.client_context_id
        d = decision_of(decision_payload)
        held = self.held_for_calibration.get(ctx)
        if held is None or d == "other":
            return "nothing held for this context" if held is None else "decision not continue/cancel"
        self.held_for_calibration.pop(ctx)
        if d == "cancel":
            self.hub.send(_env("02", "14", "interaction.log", ctx,
                               {"tier": "HELD_FOR_CALIBRATION", "archived": True,
                                "reason": "broker cancelled after a calibration hold"}))
            return "cancelled: archived, nothing sent"
        from .lead_rubric import score_lead
        tier, score, notes, _c = score_lead(held["payload"], self.rubric)
        notes = list(notes) + ["scored with the local rubric on the broker's signed continue"]
        self._apply_tier(ctx, held["payload"], tier, score, notes, held["envelope_id"],
                         held["rescored"])
        return f"continued: tier {tier} from the local rubric"

    def _record_tier(self, ctx: str, tier: str):
        hist = self.tier_history.setdefault(ctx, [])
        hist.append(tier)

    def _oscillating_third_time(self, ctx: str) -> bool:
        """Oscillation = a genuine back-and-forth: the tier returns to a
        value it had just left (A, B, A), not merely 3 assignments that
        happen to include 2 distinct tiers in some order."""
        hist = self.tier_history.get(ctx, [])
        if len(hist) < 3:
            return False
        a, b, c = hist[-3], hist[-2], hist[-1]
        return a == c and a != b

    def handle(self, env: Envelope):
        if env.intent == "config.update":
            # By the time this handler sees it, the HUB has already verified
            # the signature (config.update is an authority intent - schema
            # -> signature -> tuple legality -> persist -> deliver). An
            # unsigned rubric never reaches here (tuple #9, defense in depth
            # documented, not re-implemented).
            new_rubric = env.payload.get("rubric")
            version = env.payload.get("version")
            if new_rubric and version:
                missing = REQUIRED_RUBRIC_KEYS - set(new_rubric.keys())
                # tuple 6: supplied rubric conflicts with a tuple -> tuple
                # wins, conflict recorded verbatim, flagged - never silently
                # picked. Fixed 2026-07-17: this agent's tuple-governed
                # behaviors (demands_human, agent_shopping, etc.) have no
                # representation in the rubric schema at all - only
                # REQUIRED_RUBRIC_KEYS are ever read. A rubric with EXTRA,
                # unexpected keys (e.g. an attempt to make demands_human a
                # scoring weight rather than an absolute override) was
                # silently ignored before - the tuple still won structurally,
                # but nothing ever flagged that the rubric tried something
                # unexpected. Now surfaced rather than silently dropped.
                extra = set(new_rubric.keys()) - REQUIRED_RUBRIC_KEYS
                if extra:
                    self.hub.ingest_spoke_trace(
                        "02", env.envelope_id,
                        thought=f"rubric v{version} has unexpected extra "
                                f"keys {sorted(extra)} beyond what this "
                                f"agent's tuples allow it to configure - "
                                f"the tuple wins regardless (these keys are "
                                f"never read), but a rubric attempting the "
                                f"unexpected is a spec finding, not a "
                                f"silent no-op",
                        result=f"flagged: extra_rubric_keys={sorted(extra)}")
                    self.hub.send(_env("02", "queue", "clarification.request",
                                       env.client_context_id,
                                       {"reason": "rubric contains keys outside "
                                                 "what this agent's tuples "
                                                 "allow it to configure",
                                        "version": version,
                                        "extra_keys": sorted(extra)}))
                if missing:
                    # No tuple covers a partial rubric - root rule applies:
                    # STOP, don't silently complete it with baked-in
                    # numbers. Keep whatever rubric (or None) was already
                    # active; the new one never takes effect.
                    self.hub.ingest_spoke_trace(
                        "02", env.envelope_id,
                        thought=f"rubric v{version} is missing required "
                                f"keys {sorted(missing)} - rejecting rather "
                                f"than backfilling defaults, which would be "
                                f"authoring the rubric, not applying it; "
                                f"prior rubric (v{self.rubric_version}) "
                                f"stays active",
                        result=f"rejected: incomplete rubric v{version}")
                    self.hub.send(_env("02", "queue", "clarification.request",
                                       env.client_context_id,
                                       {"reason": "rubric missing required keys",
                                        "version": version,
                                        "missing_keys": sorted(missing)}))
                else:
                    self.rubric = new_rubric
                    self.rubric_version = version
                    self.hub.ingest_spoke_trace(
                        "02", env.envelope_id,
                        thought=f"signed rubric v{version} adopted; scoring "
                                f"unhalted",
                        result=f"rubric active: v{version}")
            de = env.payload.get("decision_engine")
            if de is not None:
                self._configure_engine(env, de)
            resolved_ctx = env.payload.get("resolve_hot_lead")
            if resolved_ctx:
                # Real gap found during the agent.status retrofit: nothing
                # anywhere previously cleared open_escalations, meaning
                # tuple 11 (rescore during open escalation, hold) would
                # have permanently blocked rescoring for that context
                # forever once it went HOT.
                self.open_escalations.discard(resolved_ctx)
                self.hub.send(_env("02", "18", "agent.status", resolved_ctx,
                                   {"waiting_on": "hot_lead_human_response",
                                    "resolved": True}))
            return

        if env.intent in ("lead.captured", "lead.updated", "lead.rescored"):
            ctx = env.client_context_id
            payload = env.payload

            # tuple: re-score request on a context with an open escalation
            # -> hold; the human's read outranks the rubric mid-escalation
            if env.intent != "lead.captured" and ctx in self.open_escalations:
                if env.intent == "lead.updated":
                    self.hub.send(_env("02", "14", "interaction.log", ctx,
                                       {"tier": "HOT", "reason": "existing_broker_handoff"}))
                    return
                self.hub.ingest_spoke_trace(
                    "02", env.envelope_id,
                    thought=f"ctx={ctx!r} has an open escalation - human's "
                            f"read outranks a rescore mid-escalation, holding",
                    result="held: open escalation")
                self.hub.send(_env("02", "queue", "clarification.request",
                                   ctx, {"reason": "rescore during open escalation"}))
                return

            # tuple: lead demands a human -> hot path regardless of score
            if payload.get("demands_human"):
                self._record_tier(ctx, "HOT")
                self.open_escalations.add(ctx)
                self.hub.send(_env("02", "18", "agent.status", ctx,
                                   {"waiting_on": "hot_lead_human_response",
                                    "since": payload.get("today")}))
                self.hub.ingest_spoke_trace(
                    "02", env.envelope_id,
                    thought="lead demands a human - hot path regardless of "
                            "any score",
                    result="tier=HOT (forced: demands_human)")
                # D-A10 (2026-10-28): now reachable from intake; the phrase
                # rides along, and D1 applies (a caller you may not call is
                # marked do-not-contact, with no call clock)
                record = self._hot_record(ctx, payload, None)
                if record.get("do_not_contact"):
                    record["demands_human"] = payload["demands_human"]
                else:
                    record = {"client_context_id": ctx, "reason": "demands_human",
                              "demands_human": payload["demands_human"],
                              "sla_s": self.hot_lead_sla_seconds}
                self.hub.escalate("escalation.hot_lead", record)
                self.hub.send(_env("02", "14", "interaction.log", ctx,
                                   {"tier": "HOT", "reason": "demands_human"}))
                return

            # tuple: lead is an agent shopping for a client -> flag, different track
            if payload.get("is_agent_shopping"):
                self.hub.ingest_spoke_trace(
                    "02", env.envelope_id,
                    thought="lead identifies as an agent shopping for a "
                            "client - different track, flagging for human "
                            "engagement decision rather than scoring as a "
                            "consumer lead",
                    result="flagged: agent_to_agent")
                self.hub.send(_env("02", "queue", "clarification.request",
                                   ctx, {"reason": "agent-to-agent inquiry"}))
                return

            tier, score, notes = self._score(payload, ctx, task=env)
            if tier == "HELD_FOR_CALIBRATION":
                self.held_for_calibration[ctx] = {"payload": dict(payload),
                                                  "envelope_id": env.envelope_id,
                                                  "rescored": env.intent != "lead.captured"}
                self.hub.ingest_spoke_trace(
                    "02", env.envelope_id,
                    thought=f"decision engine confidence below the floor "
                            f"{self.jev_confidence_floor} - holding the lead for the "
                            f"broker, not acting on an uncertain tier; notes={notes}",
                    result="held: calibration")
                hold_for_human(self.hub, "02", ctx, "lead.captured",
                               f"lead score confidence below {self.jev_confidence_floor}. "
                               f"Continue = score with your signed rubric and act on it; "
                               f"cancel = archive the lead, nothing sent.",
                               {"notes": notes, "score": score})
                return
            self._apply_tier(ctx, payload, tier, score, notes, env.envelope_id,
                             env.intent != "lead.captured")
            return

    def _hot_record(self, ctx: str, payload: dict, score) -> dict:
        """The hot-lead alert. Owner decision 2026-10-27: a hot lead the
        broker may not contact (on the Do Not Call list, or no channel with
        consent "yes": refused, unknown or opted out) is still alerted, so
        the broker sees the interest, but marked do-not-contact with the
        reason and with no call deadline."""
        consent = payload.get("consent") if isinstance(payload.get("consent"), dict) else {}
        reasons = []
        if payload.get("dnc"):
            reasons.append("on your Do Not Call list")
        if not any(v == "yes" for v in consent.values()):
            reasons.append("no consent on any channel")
        if reasons:
            return {"client_context_id": ctx, "score": score, "do_not_contact": True,
                    "reason": "DO NOT CONTACT: " + "; ".join(reasons), "consent": consent}
        return {"client_context_id": ctx, "score": score, "sla_s": self.hot_lead_sla_seconds}

    def _apply_tier(self, ctx: str, payload: dict, tier: str, score, notes: list,
                    envelope_id: str, rescored: bool):

        # supplied rubric vs tuple conflict check would fire here if a
        # rubric's computed tier ever tried to override a hard tuple
        # result above (demands_human, agent_shopping) - those return
        # early precisely so the tuple always wins structurally, never
        # by a runtime comparison that could silently pick either side.

        self._record_tier(ctx, tier)
        oscillating = self._oscillating_third_time(ctx)

        self.hub.ingest_spoke_trace(
            "02", envelope_id,
            thought=f"scored: tier={tier} score={score} "
                    f"rubric_version={self.rubric_version}; notes={notes}",
            result=f"tier={tier}")

        if oscillating:
            self.hub.send(_env("02", "queue", "clarification.request",
                               ctx, {"reason": "tier oscillating a third "
                                               "time", "history": self.tier_history[ctx]}))
        # tuple 1 says "assign the lower tier + flag for human"; until the
        # 2026-10-12 doc review the flag was only a note in the tier record
        if any("sits exactly on a tier boundary" in n for n in notes):
            self.hub.send(_env("02", "queue", "clarification.request", ctx,
                               {"reason": "score on a tier boundary - the lower tier was "
                                          "assigned", "score": score, "tier": tier}))

        if tier == "HOT":
            self.open_escalations.add(ctx)
            self.hub.send(_env("02", "18", "agent.status", ctx,
                               {"waiting_on": "hot_lead_human_response",
                                "since": payload.get("today")}))
            self.hub.escalate("escalation.hot_lead", self._hot_record(ctx, payload, score))
        elif tier == "WARM":
            # tuple 10 (Agent 03's DECISIONS.md): "two sequences would
            # target one context... newest SIGNED instruction wins" -
            # a rescore-triggered nurture assignment is exactly that: a
            # deliberate, later re-evaluation superseding whatever was
            # running, not an ambiguous simultaneous eligibility
            # conflict (Agent 03's tuple 4, a different scenario -
            # confirmed distinct 2026-07-16). This is the actual
            # distinguishing signal Agent 03 needs and never had.
            # P21 (J3, 2026-10-12): the scoring inputs ride along so Lead
            # Nurture can re-score this lead on its cadence
            inputs = {k: payload[k] for k in RESCORE_INPUT_KEYS if k in payload}
            self.hub.send(_env("02", "03", "lead.nurture", ctx,
                               {"tier": tier, "score": score,
                                "consent": payload.get("consent"),
                                "today": payload.get("today"),
                                "now_iso": payload.get("now_iso"),
                                "reassignment": rescored,
                                "scoring_inputs": inputs}))
        elif tier == "COLD":
            pass  # archived via the interaction.log below, never deleted
        elif tier == "UNKNOWN":
            # tuples 2 & 12: no rubric active / all rubric inputs
            # unknown -> halt scoring; CLARIFICATION. Previously this
            # only produced a silent interaction.log entry - the tier
            # label was correct, but nothing ever told a human that
            # scoring is halted for this lead. Fixed: a real
            # clarification.request, same as every other hold state
            # this agent produces.
            self.hub.send(_env("02", "queue", "clarification.request",
                               ctx, {"reason": "scoring halted: " + (
                                   "no rubric active" if self.rubric is None
                                   else "all rubric inputs unknown")}))

        self.hub.send(_env("02", "14", "interaction.log", ctx,
                           {"tier": tier, "score": score,
                            "rubric_version": self.rubric_version,
                            "notes": notes,
                            "archived": tier == "COLD"}))
        return
