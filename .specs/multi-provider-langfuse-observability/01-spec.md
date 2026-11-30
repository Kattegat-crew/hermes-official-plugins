# Multi-Provider Langfuse Observability — Specification

**Status: Approved for Phase 3 implementation (human approval recorded 2026-11-29)**
**Phase:** SDD Phase 1 (WHAT and WHY only)
**As of:** 2026-11-29

## 1. Purpose

Make `langfuse-fleet` traces accurately describe Hermes LLM calls across the supported providers, including provider/model fallback and provider-specific usage semantics. Operators need to distinguish what Hermes requested from what actually served a call, and to distinguish a known zero from a value that was unavailable. The telemetry must remain privacy-bounded and must not change the agent turn's behavior.

This specification defines observable behavior, not implementation. Provider field mappings, Langfuse payload construction, component boundaries, and transport-specific representation belong in Phase 2 after approval.

## 2. Context and Baselines

### 2.1 Operational snapshot

The following environment snapshot was supplied and validated for this request as of 2026-11-29. It is context only, not an authorization to change either environment:

| Environment | Baseline |
|---|---|
| DEV | The Langfuse plugin is disabled. |
| PROD | Langfuse 2.95.11 is the existing legacy server. |
| Plugin SDK | `langfuse==4.15.2` is pinned by `langfuse-fleet/pyproject.toml`. |

No deployment, profile, gateway, credential, or server state is changed by this specification. The deployment snapshot is independent of Git branch ancestry and does not imply that this feature is enabled anywhere.

### 2.2 Source and branch snapshot

The requested worktree is `feat/langfuse-multiprovider-observability` at `f59887e36a94`, based on merge base `c2a95963c442`. At the time of drafting, `main...HEAD` reports 25 commits only on `main` and 13 only on this worktree. This divergence is recorded to identify the source snapshot; it is not a deployment baseline, a merge decision, or permission to rebase or synchronize.

### 2.3 Existing contracts to preserve

- The standalone `langfuse-fleet` plugin is separate from the official `langfuse` plugin and Hermes core.
- Existing specifications establish a bounded, asynchronous legacy REST transport and metadata allowlisting before spool persistence. Preserve fail-open turn behavior and existing privacy guarantees.
- The current legacy ingestion adapter exports input/output usage and does not export `costDetails`; its safe usage conversion does not currently establish a server-side contract for `usage_details` or cache breakdowns.
- **Do not assume Langfuse 2.95.11 accepts or interprets `usageDetails`.** No requirement in this specification depends on that claim. Phase 2 must distinguish source-side Hermes usage from any proven destination wire contract.

Relevant prior material: `.specs/langfuse-f1-recuperacion-y-diseno/01-spec.md`, `.specs/langfuse-f1-recuperacion-y-diseno/02-design.md`, `.specs/langfuse-f5-sdk-provisioning/01-spec.md`, `langfuse-fleet/legacy_ingestion.py`, and `langfuse-fleet/tests/test_legacy_sdk_contract.py`.

## 3. Scope

### In scope

- Correctly identifying the requested and effective provider/model for each LLM generation, including fallback or routing changes when both identities are available.
- Preserving provider-specific distinctions in input, output, cache-read, and cache-write usage.
- Preserving the distinction among a known zero, a known positive value, and unavailable/unknown/not-reported data.
- Handling estimated cost/credit values without changing their meaning or emitting invalid numeric values.
- Deterministic coverage of normalization, serialization, fallback, unknown/zero, cache direction, cost/credit, and privacy behavior.
- Compatibility with the existing plugin's supported transport choices, without changing a transport's selection implicitly.

### Out of scope

- Changes to Hermes core, the official `langfuse` plugin, or other repositories.
- Changing profiles or restarting services outside the explicitly authorized DEV and PROD Langfuse activation.
- Changing the Langfuse server/version, adding a service, or asserting unsupported server-side ingestion/readback behavior.
- Adding dependencies or binaries, changing the SDK pin, or changing the existing transport default.
- Capturing unredacted secrets or content from profiles/projects outside the explicitly authorized DEV and PROD Langfuse projects; exporting captured data to another service or performing training is outside this change.
- Promising that Langfuse's displayed cost equals Hermes' estimate or that the server calculates cost for every provider/model.
- Branch synchronization, commit, push, pull request, or merge.

## 4. User-Visible Requirements

1. **Requested versus effective identity:** A trace/generation must not conflate the configured/requested provider or model with the provider/model that actually served the request. If fallback or routing changes either value, both identities remain separately discoverable when supplied by Hermes. If one identity is unavailable, it remains unknown rather than being copied from the other.
2. **Provider-aware usage:** For each supported provider, the recorded usage must preserve the source's documented meanings for input, output, cache-read, and cache-write quantities. Cache-read and cache-write must never be swapped or collapsed into a single undifferentiated cache quantity.
3. **Unknown is not zero:** Missing, unsupported, malformed, or not-reported usage/cost/credit remains unavailable/unknown. It must not be fabricated as `0`. An explicitly reported zero remains a zero.
4. **Cost and credit fidelity:** Preserve the distinction between Hermes' estimated cost/credit and any value Langfuse calculates or reports. A Hermes `NaN`/non-finite credit sentinel means unavailable, not zero; it must not be serialized as a numeric cost. Do not assert a Langfuse 2.95.11 field or calculation behavior without a verified contract.
5. **Privacy and isolation:** Content capture is explicitly approved for conversations, system prompts, tool arguments, and tool results on the authorized DEV and PROD Langfuse projects. Capture must use `sanitized`, redact credential-like values and nested secret fields before spool persistence or export, preserve existing content bounds, and never log payloads. `metadata` remains content-free; `full` must not bypass redaction on legacy transport. Do not export to other services or claim training was performed. Provider/model labels remain subject to the existing safe-metadata policy.
6. **Non-interference:** Telemetry failures, unsupported provider fields, or Langfuse unavailability must not block, fail, or alter a Hermes turn. Existing bounded spool/delivery behavior and transport selection remain intact.

## 5. Acceptance Criteria

- **AC1 — Identity:** Given a call whose requested identity differs from its effective identity, when its generation is recorded, then both are distinguishable and accurately labeled. Given only one identity, the other is unknown and is not inferred.
- **AC2 — Fallback:** Given a provider/model fallback, when the trace is exported, then requested and effective provider and model identities remain separately represented. Test provider-only changes, model-only changes, and simultaneous changes, including equal labels across different provenance. A gateway/routing label is not silently substituted for an underlying provider identity (or vice versa); emit each only when its source explicitly supplies it, otherwise leave it unknown.
- **AC3 — Cache semantics:** Given supported provider fixtures for cache reads and writes, when usage is normalized, then each direction retains its provider-documented meaning and an absent field remains unknown. No cache value is silently reclassified as ordinary input or as the opposite cache direction.
- **AC4 — Unknown versus zero:** For each supported usage and cost/credit source, the deterministic value matrix is: finite positive → preserve the reported value; explicit finite zero → preserve zero; absent or unsupported → unavailable/omitted; malformed (including boolean, a negative value for a non-negative quantity, or nonnumeric input) → invalid and unavailable; non-finite (`NaN`, `+Inf`, `-Inf`) → invalid and unavailable. Missing/invalid values never become numeric zero, and zero never means missing. Apply the matrix independently to input, output, cache-read, cache-write, and any explicitly supplied cost/credit field.
- **AC5 — Cost/credit source fidelity:** Keep provider-reported cost, Hermes-estimated credit/cost, and Langfuse-calculated cost as distinct sources; the only cost value this feature may serialize is an explicitly supplied Hermes estimate, and only when the selected transport has a verified representation. Provider-reported and Langfuse-calculated cost are not copied into, substituted for, or serialized as this feature's estimate. For the Hermes estimate, positive finite values remain estimates, explicit finite zero remains a measured estimate of zero, and absent/unsupported/malformed/non-finite values remain unavailable (never `0`, `NaN`, or infinity). The Hermes non-finite credit sentinel is unavailable and distinguishable from zero. Never label the estimate as provider-reported or Langfuse-calculated cost.
- **AC6 — Destination contract:** Given the existing Langfuse 2.95.11 legacy REST destination, when an event is serialized, then only fields supported by a verified wire contract are sent. Tests must not encode an unsupported assumption that `usageDetails` is accepted or interpreted by Langfuse v2; unsupported details remain safely omitted or represented only through a separately verified contract.
- **AC7 — Transport coverage:** Given each supported transport mode, when representative multi-provider usage is emitted, then the mode preserves the accepted identity/usage semantics where its verified destination contract permits, without implicit mode switching or regression to existing transport guarantees.
- **AC8 — Provider/gateway test coverage:** Deterministic tests cover every declared supported source-provider and API/gateway mode, with provider and gateway/routing provenance tested separately where supplied. For each supported input/cache-read/cache-write usage field, test finite positive, explicit zero, absent/unsupported, negative, boolean, nonnumeric, other malformed, and non-finite values through each supported source shape. Verify cache-read versus cache-write semantics for the underlying provider and for gateway-mediated calls; do not infer that a gateway preserves, renames, or supplies a provider cache field without source evidence. A new provider or gateway mode is unsupported until its mapping and full value matrix are tested.
- **AC9 — Privacy:** Given credential-like values in plain text, nested structures, and JSON tool results, when sanitized events are built and spooled, then ordinary content is retained but credentials and secret-field values are redacted before persistence/export and never appear in logs. Metadata mode omits payloads. Full mode on legacy is constrained to sanitized behavior; tests reject any bypass.
- **AC10 — Regression and resilience:** Existing plugin, attribution, legacy-ingestion, and spool tests continue to pass; a failed or unavailable transport does not block the Hermes turn or cause unknown values to be reported as zero.
- **AC11 — Scoped operations:** The user explicitly authorized activation in DEV and PROD, changing only existing Langfuse capture configuration and restarting only affected Hermes services as necessary. No unrelated profiles/services, credentials, Langfuse server settings, external export, or synthetic test events are authorized.
- **AC12 — Bounded sanitized content:** Preserve existing bounds (default 12,000 characters per value, depth 4, up to 50 map/list entries, last 12 messages, and file/base64/data-URI reductions); disclose these limits and never claim an untruncated conversation archive.

## 6. Milestones and Approval Gates

| Milestone | Exit condition |
|---|---|
| M1 — Specification approval | Human approves this Phase 1 scope and semantics. No implementation is authorized by drafting or reviewing this document. |
| M2 — Design approval | Phase 2 documents provider source mappings, identity provenance, unknown/zero representation, verified destination fields, transport limitations, and privacy boundaries; human approval precedes task breakdown. |
| M3 — Implementation and deterministic verification | Phase 3 tasks implement only the approved design; provider/transport contract tests and privacy/regression checks meet the acceptance criteria. |
| M4 — Optional isolated canary | Only after separate explicit authorization for target, operation, and credentials/session; validate observed behavior without altering operational profiles or the production server. |

**Approval record:** On 2026-11-29, the user approved the identity/usage specification and design. On 2026-11-30, the user explicitly extended scope to sanitized conversation, system-prompt, and tool-data capture in DEV and PROD and authorized scoped activation/restarts; unredacted secrets, external export, and training execution remain out of scope. The prior approval covered local implementation; this later approval covers the operational target.

## 7. Applicable Project Skills

- No Hermes-data project skill is needed to author this Phase 1 requirements artifact. Phase 2/3 must resolve implementation skills from the project registry for the exact files and tests in scope; no implementation skill is preselected here.
- Documentation structure follows `/root/.agents/skills/cognitive-doc-design/SKILL.md`.

## 8. Open Questions for Phase 2

- Which Hermes hook fields are authoritative for requested identity and effective identity at each supported call path, including retries and provider fallback?
- Which exact provider adapters and usage schemas are supported in the first release, and what source documentation/tests prove each cache field's direction and meaning?
- Which destination fields are verifiably supported by the legacy Langfuse 2.95.11 REST contract? In particular, whether any cache/credit detail may be represented must remain open until verified; `usageDetails` support is not assumed.
- How should a non-finite Hermes credit sentinel appear in the approved telemetry contract if the destination has no safe numeric representation? The invariant is already fixed: never coerce it to zero or send it as a non-finite number.

## 9. Phase Boundary

This approved specification authorizes Phase 3 planning and local Phase 4 implementation strictly within its stated scope. The 2026-11-29 approval record above supersedes the original draft-only phase boundary; it does not expand the explicit production, canary, and repository boundaries.
