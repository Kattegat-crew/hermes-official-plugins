# Multi-Provider Langfuse Observability — Technical Design

**Status: Approved for Phase 3 implementation and scoped DEV/PROD activation (authorization recorded 2026-11-30)**
**Phase:** SDD Phase 2 (HOW)
**Specification:** `01-spec.md` (identity/usage scope plus later sanitized-content authorization)
**As of:** 2026-11-30

## 1. Design Summary

Extend the existing standalone `langfuse-fleet` plugin at the hook-to-generation boundary. Keep provider normalization local to the plugin, preserve source-field presence separately from numeric values, and serialize only fields accepted by the selected transport. For explicitly authorized content capture, reuse the plugin's bounded sanitizer before legacy spool persistence; on legacy transport, `full` is capped at `sanitized` so credentials cannot bypass redaction. Do not change Hermes core, the sibling `langfuse/` plugin, plugin identity, SDK pin, transport default, or spool lifecycle.

The production compatibility constraint is Langfuse **2.95.11**: the historical rollout evidence records health `200` but OTLP ingestion `404`; the proven delivery path is the SDK 4.15.2 low-level legacy REST adapter at `/api/public/ingestion`. The plugin must continue to use the explicitly selected transport. It must not infer server capability or switch transport automatically.

```text
Hermes pre-request hook ── requested identity + dispatched request ─┐
                                                                  ├─> generation state
Hermes post-response hook ── effective identity + raw usage ───────┘
       │
       ▼
fleet-local identity/usage + bounded sanitized content projection
       │ metadata allowlist; content redaction before legacy spool
       ▼
existing observation API ── selected transport
       ├─ OTLP SDK path (contract-only tests; no v2.95.11 delivery claim)
       └─ legacy_ingestion.py ─> existing bounded spool ─> ACK/retry worker
                                      └─ v2 REST-supported usage + metadata
```

The deep-module seam is a small, pure projection from callback inputs into a typed telemetry record. Hook handlers retain lifecycle and trace correlation; the projection owns identity provenance and usage availability; each transport serializer owns its wire mapping. This avoids adding provider branches to hook lifecycle code or making the generic spool interpret telemetry.

## 2. Source of Truth and Identity

### 2.1 Current callback evidence

In `langfuse-fleet/__init__.py`, `on_pre_llm_request` receives `provider` and `model`, and may see the request body model; it currently replaces the `model` value with `request["body"]["model"]`. `on_post_llm_call` may receive `response_model` and currently replaces `model` with it. This retains one model value at a time, so the requested and effective values cannot both be recovered after a fallback or rewrite. The post hook accepts other fields through `**_`, but the current named interface does not establish an effective-provider field.

The sibling `langfuse/__init__.py` is materially different from `langfuse-fleet/__init__.py` (including SDK bootstrap, failure reporting, and state fields). It is not an implementation source or sync target for this feature. Keep changes and regression coverage in `langfuse-fleet/` only.

### 2.2 Provenance contract

Introduce an internal, content-free identity record attached to the matching generation state:

| Identity | Source | Missing value behavior |
|---|---|---|
| `provider_requested` | Provider supplied at request setup | Omit; never infer from the response provider |
| `model_requested` | Model supplied before request-body rewrites | Omit; never infer from the effective model |
| `provider_effective` | Explicit effective/response provider supplied by Hermes, if available | Omit when the callback does not identify it |
| `model_effective` | Dispatched request-body model, then explicit response model when available | Omit when neither source supplies it |

The pre-hook snapshots requested values before consulting `request.body.model`. It stores the dispatched model independently. The post-hook may update the effective model from an explicit `response_model`; it must not overwrite the requested value. Provider values follow the same rule only when their source is explicit. Keep provider identity distinct from gateway/router identity: a gateway name, route, or model alias is not evidence of the underlying provider unless the callback or documented Hermes source explicitly supplies that provider identity. Preserve separate provenance fields when both are explicitly known; otherwise omit the unknown identity. Equal values may be emitted in both roles when both callbacks supplied them; equality does not erase provenance. Do not copy a requested identity into an unknown effective field (or vice versa).

The generation's standard Langfuse `model` field uses the best explicit effective model (response model, then dispatched model). Requested/effective identities and their provenance use approved, flat string metadata keys (`hermes_provider_requested`, `hermes_provider_effective`, `hermes_model_requested`, `hermes_model_effective`). Existing generic `provider` / `model` metadata remains backward-compatible and denotes the effective value when known, otherwise the request-side value; the explicit keys are authoritative for comparison. If a value fails the existing identifier sanitizer, omit it rather than weakening validation.

## 3. Provider Usage, Availability, and Credit

### 3.1 Provider normalization boundary

Add a fleet-local pure normalization seam (proposed module: `langfuse-fleet/telemetry.py`) that receives provider, API mode, raw response usage or Hermes summary usage, requested/effective identities, and the Hermes estimate/credit result when supplied. It returns a record with:

- requested and effective identity values plus provenance;
- per-field usage as **reported value or unavailable**, preserving explicit integer zero;
- estimate status/source and a finite estimate only when one is explicitly available;
- no prompts, completions, reasoning text, tool arguments/results, credentials, or raw provider payload.

Use Hermes' existing `agent.usage_pricing.normalize_usage` and `CanonicalUsage` for provider semantic normalization and its cache direction; do not introduce a second pricing table or re-price requests in the plugin. The record separately carries field-presence evidence from the original `response.usage` or summary dictionary because today's plugin construction uses `dict.get(..., 0)` for the summary path and `CanonicalUsage` values alone cannot distinguish absent from reported zero. A narrowly scoped set of source-provider/API-mode presence adapters is required only for fields whose source shape is verified against the Hermes normalizer and deterministic fixtures. Treat a gateway or router as its own API/routing mode, not as proof that provider-specific cache fields have the same names or semantics. A gateway-mediated field is mapped only when its source shape and cache direction are documented or fixture-verified; otherwise that field is unavailable. New or unsupported shapes remain unavailable; they do not fall back to guessed aliases or zero.

The internal accounting dimensions are `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, and `reasoning_tokens`. The existing `_USAGE_FIELDS` mapping in `langfuse-fleet/__init__.py` maps cache reads to `cache_read_input_tokens` and cache writes to `cache_creation_input_tokens`; preserve this direction. Keep usage accounting separate from price/credit; do not derive a usage value from cost or the reverse.

### 3.2 Unknown versus zero

For each usage field, the projection has three states: `reported(value >= 0)`, `unavailable` (field absent/unsupported), and `invalid` (negative, boolean, nonnumeric, otherwise malformed, or non-finite input). Only `reported` values enter numeric usage. Reported `0` is serialized as zero. `unavailable` and `invalid` are omitted from numeric usage and represented, where needed for diagnostics, by allowlisted status metadata; they are never converted to zero. Tests exercise negative, boolean, and nonnumeric values as distinct malformed cases for every supported source shape.

`input`, `output`, and a derived `total` are emitted only where supported by the chosen wire contract. `total` is the sum of input and output only when both are reported; it is not a sum that fills unknown components with zero. Cache-read, cache-write, and reasoning usage stay distinct in the internal record. On legacy v2 REST they are emitted only as explicitly named, sanitized metadata strings with per-field availability markers; they are **not** sent as an assumed `usageDetails` structure. If the destination metadata contract cannot be verified, omit these detail keys while retaining the source distinction in local tests and documentation.

### 3.3 Hermes estimate/credit semantics

The plugin does not recalculate Hermes billing. Provider-reported cost, Hermes-estimated cost/credit, and Langfuse-calculated cost are separate sources and must not be conflated. This design only accepts an explicitly supplied Hermes estimate/credit; it does not infer a cost from token counts, provider identity, gateway identity, or a price table. Preserve source/provenance only when explicitly available.

| Hermes estimate input | Internal state | Numeric wire value |
|---|---|---|
| Positive finite number | reported estimate | May be emitted only as a bounded decimal string under verified Hermes-estimate metadata |
| Explicit finite zero | reported estimate, zero | May be emitted as decimal `0` under the same verified representation; remains distinct from unavailable |
| Missing or unsupported source | unavailable | Omitted; never default to zero |
| Malformed (negative, nonnumeric, boolean, or otherwise invalid) | invalid/unavailable | Omitted; never coerce |
| Non-finite (`NaN`, `+Inf`, `-Inf`, including Hermes' sentinel) | unavailable | Omitted; never serialize non-finite JSON or numeric zero |

The table applies independently to every supported estimate source shape. Unknown stays unknown and zero stays zero. The only cost value in scope for serialization is an explicitly supplied finite Hermes estimate; provider-reported cost and Langfuse-calculated cost are neither copied into estimate metadata nor serialized by this feature. A finite, explicitly supplied Hermes estimate remains labeled as a Hermes estimate, with source/status where supplied; it is never represented as provider-reported or Langfuse-calculated/billed cost. An explicit finite zero remains distinguishable from the sentinel.

The legacy adapter currently drops `cost_details`; this design does not route estimates through that unsupported channel or rely on `costDetails` / `usageDetails` v2 interpretation. If the v2-compatible metadata field can be verified, export only a bounded decimal string and status under reserved `hermes_estimated_*` metadata keys. Otherwise omit the estimate from the wire, preserving the typed internal result and documenting the destination limitation. In either case, do not change server-calculated cost semantics or claim that dashboard cost equals Hermes credit.

## 4. Serialization, Privacy, and Transport

### 4.1 Allowlisted metadata only

The existing legacy adapter's `_METADATA_KEYS`, `_identifier`, `_safe_metadata`, and `_safe_usage` are the egress boundary. Extend this boundary only with enumerated provider/usage status and estimated-credit keys. Values must be bounded, scalar strings matching constrained identifier/numeric formats; reject nested objects, arbitrary metadata, secret-like substrings, URL credentials, and malformed numeric text. Apply filtering before the event enters the spool. Do not add fallback paths that persist raw hook dictionaries.

Provider identity and numeric accounting remain subject to the dedicated metadata allowlist in every mode. Content payloads remain governed by `HERMES_LANGFUSE_CAPTURE`: `metadata` omits payloads; `sanitized` keeps ordinary conversation/system/tool content while redacting credentials and nested secret fields; legacy `full` is constrained to sanitized behavior. Preserve the sanitizer bounds (12,000 chars/value by default, depth 4, at most 50 map/list entries, last 12 messages, and tool-result normalization). The legacy adapter must accept only sanitized content before spool insertion; sanitizer failure drops content rather than passing raw content. Telemetry errors remain fail-open and logs remain content-free.

### 4.2 Legacy v2 REST schema

Keep `LegacyIngestionClient` and its low-level SDK 4.15.2 `LangfuseAPI` client. Its wire contract test currently asserts the endpoint, envelope, and exact per-event body fields. The v2-supported generation usage projection is the existing `usage` object with input/output and optional total; metadata is the only planned extensible destination for explicitly verified custom telemetry. `cost_details` is not currently serialized by `LegacyObservation.update`. Add no unverified body keys and no `usageDetails`/`costDetails` assertions. Update the wire-contract test to assert the new allowed metadata keys and to continue rejecting all other body fields.

The trace `name` field is verified against the Langfuse **v2.95.11** source schema: the tagged [`TraceBody` definition](https://github.com/langfuse/langfuse/blob/v2.95.11/packages/shared/src/server/ingestion/types.ts#L1131-L1141) declares `name: z.string().nullish()`. The legacy `trace-create` event may therefore include `name`; this does not authorize arbitrary text in trace or observation names.

Before enqueue/spool persistence, legacy trace and observation names come only from fixed literals or the canonical ASCII ordinals `LLM call 1` through `LLM call 999` (no leading zeros). Retain the fixed defaults (`Hermes turn`, `Hermes generation`, `Hermes tool`, `Hermes subagent`, and `Hermes observation`), the existing `Hermes turn [ragnar]` and `Hermes turn [unknown]` labels, and the exact tool labels `Tool: terminal`, `Tool: skill_view`, and `Tool: skill_route`. Canonicalize `Subagent: …` and `MoA advisor: …` to `Hermes subagent` and `MoA advisor`, respectively, without copying their suffixes. Names over 80 characters and all other names use the fixed type default; the event is still recorded. Rejected names are not logged.

Custom profiles and other tools are no longer distinguishable by name; their existing identity metadata and tags are unchanged, and remain governed by their own filters. This rule protects only the `name` field in newly enqueued legacy events. It does not establish anonymization of the entire event, affect OTLP, or rewrite previously persisted spool rows.

### 4.3 Transport and delivery invariants

- Preserve `_transport_mode()` and its current default/selection behavior. No endpoint probing or implicit OTLP-to-REST fallback.
- Treat historical v2.95.11 OTLP `404` as the operational reason for an explicit legacy configuration, not evidence to mutate transport selection in code.
- Keep the generic spool event envelope and queue policy unchanged. The feature changes body projection, not spool schema or queue ownership.
- Keep stable event IDs, at-least-once delivery, per-event ACK handling, retryable status handling, bounded attempts/timeouts, and fail-open turn behavior. Exactly-once delivery is not promised.
- An ACK marks only accepted events complete. Rejected/retryable records remain pending under existing rules; process restart recovery remains owned by existing spool logic.

## 5. Concrete Implementation and Test Surfaces

The eventual Phase 3 task breakdown should scope implementation to these files; no file is changed by this draft:

| Surface | Planned responsibility |
|---|---|
| `langfuse-fleet/telemetry.py` (new) | Typed presence-aware projection, identity provenance, finite-number and cache-direction normalization |
| `langfuse-fleet/__init__.py` | Snapshot request-side identity before model rewrite, carry generation context, resolve only explicit effective response fields, pass projected telemetry to observation updates |
| `langfuse-fleet/legacy_ingestion.py` | Narrow metadata allowlist and enforce safe, bounded content before any legacy event enters the spool |
| `langfuse-fleet/tests/test_multi_provider_telemetry.py` (new) | Provider/API-mode fixtures and pure normalization tests for request/effective identities, cache direction, presence, zero, malformed and NaN credit |
| `langfuse-fleet/tests/test_langfuse_plugin.py` | Hook correlation, fallback/retry, model provenance, and fail-open behavior at the existing hook seam |
| `langfuse-fleet/tests/test_legacy_ingestion.py` | Allowlist, string/number formatting, nested credential redaction, bounds, and pre-spool privacy behavior |
| `langfuse-fleet/tests/test_legacy_sdk_contract.py` | Wire allowlist, v2-supported usage only, metadata field preservation, no `usageDetails` / `costDetails`, no content leakage |
| `.specs/multi-provider-langfuse-observability/03-tasks.md` | Phase 3 tasks and skill attribution, after this design is approved |

Do not edit `langfuse/__init__.py`, `langfuse/legacy_ingestion.py`, Hermes core, or unrelated profiles/services. The separately authorized rollout may change only existing DEV/PROD Langfuse capture environment settings and restart the affected Hermes services with rollback snapshots.

### Required deterministic cases

1. Each source-provider/API-mode fixture supported by Hermes normalization: input, output, cache-read, and cache-write each cover finite positive, explicit zero, absent/unsupported, malformed, and non-finite inputs on both response-object and summary-dictionary paths where applicable. Gateway-mediated calls are separately identified as gateway/API mode; provider-specific cache mappings are not assumed to survive gateway routing without source evidence.
2. Cache-read and cache-write remain distinct in normalized values, output labels, and pricing provenance; absent cache data is unavailable, never ordinary input or the opposite cache dimension.
3. Requested provider/model survive request-body rewrite and response-model override. Effective identity is emitted only with explicit evidence; provider-only fallback, model-only fallback, equal identities, absent values, retries, and MoA references are separate assertions.
4. Cost/credit: separately fixture provider-reported cost, Hermes estimate/credit, and Langfuse-calculated cost provenance; only an explicitly supplied Hermes estimate is in scope for projection or serialization. For each supported estimate source shape test positive finite, explicit zero, absent, unsupported, negative, boolean, nonnumeric, otherwise malformed, `NaN`, positive infinity, and negative infinity. Only finite supplied Hermes estimates can produce the verified Hermes-estimate representation; provider-reported and Langfuse-calculated cost are not serialized or used as substitutes, and no case overwrites or claims the Langfuse-calculated cost field.
5. Legacy serializer: emitted body keys remain within the current v2 event schema; status/identity metadata passes the allowlist; credentials and nested secret-field values are absent from serialized requests and spool records; ordinary content remains only under sanitized mode and within configured bounds. Arbitrary metadata, raw provider dictionaries, and unsupported cost/usage-details fields remain absent.
6. Regression: bounded spool, stable event IDs, ACK/retry/expiry/recovery, timeout and blocked-transport tests retain their existing assertions; a failed telemetry conversion does not raise through a Hermes hook.
7. OTLP mode: deterministic SDK-call tests verify selected-mode behavior and field projection only. No live or synthetic request is used to claim Langfuse 2.95.11 OTLP compatibility.

## 6. Implementation Phases, Migration, and Validation

1. **Phase 2 approval (complete):** the identity/usage design was approved on 2026-11-29. On 2026-11-30 the user explicitly approved bounded sanitized content capture and activation in DEV and PROD; this later authorization expands the operational scope listed in `01-spec.md`.
2. **Phase 3 task plan:** create `03-tasks.md` with one task per normalization/provenance seam, hook integration, legacy allowlist/wire contract, and verification package. Resolve and attribute the applicable skills before implementation. Keep each task test-first where a deterministic RED exists.
3. **Phase 4 local implementation:** implement only in the listed `langfuse-fleet/` surfaces. Run focused tests after each task, then the full `langfuse-fleet` suite and standalone SDK wire contract with Hermes core on `PYTHONPATH`, pinned SDK 4.15.2, cache/bytecode disabled, and network isolation. Verify the complete supported transport set: legacy REST event serialization and OTLP SDK-call projection; do not infer v2.95.11 OTLP compatibility. Assert private content/name markers are absent from event bodies, spool records, and captured logs. Record exact commands and skip reasons.
4. **Local candidate validation:** inspect final diff, verify allowlisted payloads and test evidence, confirm `git status` has no secrets/config/spool artifacts, and compare the resulting event schema with the existing v2 contract test. Do not run a remote canary as part of local validation.
5. **Authorized rollout:** snapshot current config, stage the verified plugin, set only the existing `HERMES_LANGFUSE_CAPTURE=sanitized` setting, restart only affected services, verify natural activity using metadata/boolean/length-only readback, and restore the snapshot on any regression. Do not create synthetic events or change server-side settings.

### Migration compatibility

This is an additive event-body change. No spool database schema migration is planned: queued records remain generic immutable event envelopes, and old queued bodies continue through the same serializer/delivery mechanism. Existing metadata fields and the standard v2 usage fields remain backward-compatible. New clients omit unavailable fields rather than filling defaults. Deployment/cutover order, if later authorized, is plugin files first in an isolated canary home, explicit transport setting and credentials second, and readback only after an acknowledged event; no operational profile is included in that sequence.

## 7. Rollback and Failure Handling

- Code rollback restores only the verified `langfuse-fleet/` implementation; operational rollback restores only pre-change capture environment settings and prior plugin files from protected snapshots. Do not revert or overwrite unrelated worktree changes.
- No server-side schema, credential, gateway, or spool-schema change is planned. Preserve spool databases and pending records during rollback; do not delete spool files or assume pending count is zero.
- For an authorized future canary, disable/remove only the isolated canary plugin/configuration using the separately approved runbook. Preserve its spool database and any pending records; do not delete spool files or assume pending count is zero. If restoring the prior plugin version, retain the same existing event ACK/retry ownership and inspect spool state before any migration.
- On validation failure, stop the canary, keep the last known plugin/configuration snapshot, preserve pending spool data, and report whether each event was accepted, pending, retryable, or unknown. Never retry by changing event identity or claiming exactly-once semantics.
- Any production rollback requires its own explicit authorization and target-specific procedure. No PROD action is authorized by this design draft.

## 8. Decisions and Open Constraints

| Decision | Rationale / constraint |
|---|---|
| Use a presence-aware projection at the plugin boundary | Prevents current summary-path `dict.get(..., 0)` behavior from erasing unknown-vs-zero semantics without changing Hermes core |
| Keep Hermes normalization/pricing authoritative | Avoids divergent provider usage and price tables; plugin-side adapters preserve only field presence/provenance |
| Preserve explicit requested/effective identities | Current hook code overwrites the model variable; separate snapshots are required to expose fallback truthfully |
| Put cache/estimate details only in verified custom metadata on v2 REST | The existing adapter serializes input/output usage only and drops cost details; v2 details support is not assumed |
| Leave transport default and spool policy unchanged | Maintains operator choice and existing delivery resilience; v2.95.11 OTLP incompatibility is not solved by hidden fallback |
| Keep changes in `langfuse-fleet/` | Its runtime initializer differs from the sibling `langfuse/` package and its SDK/store contract is distinct |

The exact provider/API-mode matrix and availability of an explicit effective-provider callback value must be confirmed from the Hermes hook/usage contracts while preparing Phase 3 tasks. If that evidence is unavailable, the safe behavior remains omission/unknown; do not broaden to guessed aliases or modify Hermes core under this feature.

## 9. Applicable Skill Compliance

- `/root/.agents/skills/codebase-design/SKILL.md`: keeps lifecycle orchestration, telemetry projection, serializer, and generic spool responsibilities behind narrow seams; the projection is testable without transport or service state.
- `/root/.agents/skills/cognitive-doc-design/SKILL.md`: states decisions first, distinguishes source facts from destination limits, and groups design, validation, migration, and rollback by operator concern.
- No new dependency or binary is proposed. Standard library types and existing Hermes/Langfuse APIs only.

---

**Approval record:** Human approval for this design and DEV implementation was recorded on 2026-11-29 (user reply: “si dale”). This supersedes the original pending-approval draft state and authorizes only the local scope above; no canary or production changes are authorized.
