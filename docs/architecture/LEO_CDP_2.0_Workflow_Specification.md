# LEO Context Data Platform 2.0
## Data Pipeline & JSON Schema Contract Specification

**Version:** 2.0.1 (contract design baseline)  
**Status:** Proposed reference implementation  
**Schema dialect:** JSON Schema Draft 2020-12  
**Event envelope:** CloudEvents-compatible JSON envelope  
**Core loop:** Experience → Learned Model → Kernel / Lens → Perception → Interpretation → Action → New Experience

> This specification is a proposed engineering contract derived from the LEO CDP 2.0 workflow. The schemas and example payloads are implementation-ready starting points, not evidence that the corresponding services already exist. Replace example namespaces, topic names, enum values, and business policies with the deployed environment's actual conventions before production rollout.

---

## 1. Architecture: workflow becomes a data contract graph

LEO CDP 2.0 should not implement the seven stages as seven tightly coupled services that pass arbitrary JSON to one another. Each stage should publish a versioned contract. Producers validate before publish; consumers validate on ingress; transformations preserve lineage, tenant scope, correlation, and evidence.

```text
                         ┌──────────────────────────────┐
Sources / SDK / API ---> │ 1. EXPERIENCE EVENT         │
                         │ Canonical event + identity   │
                         └──────────────┬───────────────┘
                                        │
                        ┌───────────────┴───────────────┐
                        │                               │
                        v                               v
             ┌────────────────────┐          ┌────────────────────┐
             │ 2. LEARNED SIGNAL  │          │ 4. PERCEPTION      │
             │ Features / scores  │          │ Context snapshot   │
             │ segments / models  │          └─────────┬──────────┘
             └─────────┬──────────┘                    │
                       v                               │
             ┌────────────────────┐                    │
             │ 3. PERSONA STATE   │--------------------┘
             │ Dynamic Persona    │
             └────────────────────┘
                                                       v
                                            ┌────────────────────┐
                                            │ 5. DECISION RECORD │
                                            │ NBA + explanation  │
                                            │ policy evaluation  │
                                            └─────────┬──────────┘
                                                      v
                                            ┌────────────────────┐
                                            │ 6. ACTION COMMAND  │
                                            │ 6. ACTION RESULT   │
                                            └─────────┬──────────┘
                                                      v
                                            ┌────────────────────┐
                                            │ 7. OUTCOME EVENT   │
                                            │ response / business│
                                            │ result / feedback  │
                                            └─────────┬──────────┘
                                                      │
                         ┌────────────────────────────┴──────────────────┐
                         v                                               v
                 Experience event                                  Model learning /
                 and event history                                  Persona refresh
```

**Important graph detail:** Real-time Perception can consume Experience events directly; it does not need to wait for batch Learned Model or a full Persona rebuild. Learned signals enrich Persona and Interpretation asynchronously. The workflow therefore has both a low-latency path and an accumulated-learning path.

### 1.1 Two execution planes

| Plane | Purpose | Typical processing | Latency target |
|---|---|---|---|
| Real-time decision plane | Respond to a current customer interaction | Event stream → signal lookup → persona lookup → context → decision → activation | Defined per use case; typically sub-second to a few seconds |
| Learning and analytics plane | Build durable knowledge from accumulated evidence | Lakehouse / warehouse → features → models → segments → persona refresh | Minutes, hours, or scheduled model cycles |

Do not force every source event through a model-training workflow before responding to a real-time interaction. Conversely, do not use a single transient event as sufficient evidence to retrain a model.

---

## 2. Contract envelope and naming conventions

All phase messages use a CloudEvents-compatible JSON envelope. Each stage's schema validates the entire envelope and its `data` object.

### 2.1 Common envelope

```json
{
  "specversion": "1.0",
  "id": "globally-unique-message-id",
  "source": "urn:leocdp:service:producer-name",
  "type": "com.leocdp.experience.event.v2",
  "subject": "customer:CUSTOMER-123",
  "time": "2026-12-03T08:30:15Z",
  "datacontenttype": "application/json",
  "dataschema": "urn:leocdp:schema:v2:experience-event",
  "tenantid": "tenant-a",
  "correlationid": "journey-or-request-id",
  "causationid": "upstream-message-id",
  "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
  "producer": "ingestion-api",
  "data": {}
}
```

| Attribute | Required | Meaning / rule |
|---|---:|---|
| `specversion` | Yes | CloudEvents envelope version; currently `1.0` in this contract set |
| `id` | Yes | Unique message ID; use UUID/ULID or another collision-resistant ID |
| `source` | Yes | Stable producer identity, represented as a URI-reference |
| `type` | Yes | Contract event type, e.g. `com.leocdp.decision.record.v2` |
| `subject` | Recommended | Stable subject reference such as `customer:C123`; never put raw email/phone here |
| `time` | Yes | Business occurrence time, not ingestion time |
| `datacontenttype` | Yes | `application/json` |
| `dataschema` | Yes | Contract `$id` / schema identifier |
| `tenantid` | Yes | Tenant boundary; validate against authenticated producer identity |
| `correlationid` | Recommended | Groups the journey/request across services |
| `causationid` | Recommended | ID of the direct upstream message that caused this one |
| `traceparent` | Optional | W3C trace context for distributed tracing |
| `producer` | Recommended | Service name and, operationally, deploy/version metadata |
| `data` | Yes | Phase-specific contract payload |

**Transport rule:** when serializing the complete CloudEvents JSON event, use the CloudEvents JSON media type `application/cloudevents+json` at the transport layer; `datacontenttype=application/json` describes the inner `data` payload.

**Timestamp rule:** `time` represents when the business event or state transition occurred. Each data payload can also carry `ingested_at`, `generated_at`, `decisioned_at`, `executed_at`, or `observed_at`. Do not overwrite event time with processing time.

**Identifier rule:** IDs are opaque strings. Consumers must not parse business meaning from a UUID/ULID. Keep `tenantid` separate from `subject_id`; never infer tenant from a customer ID.

### 2.2 Contract inventory

| Phase | Contract | Event type | Example topic / stream |
|---|---|---|---|
| 1. Experience | `experience-event` | `com.leocdp.experience.event.v2` | `leocdp.v2.experience.events` |
| 2. Learned Model | `learned-signal` | `com.leocdp.learned.signal.v2` | `leocdp.v2.learned.signals` |
| 3. Kernel / Lens | `persona-state` | `com.leocdp.persona.state.v2` | `leocdp.v2.persona.states` |
| 4. Perception | `context-snapshot` | `com.leocdp.context.snapshot.v2` | `leocdp.v2.context.snapshots` |
| 5. Interpretation | `decision-record` | `com.leocdp.decision.record.v2` | `leocdp.v2.decision.records` |
| 6. Action | `action-command`, `action-result` | `com.leocdp.action.command.v2`, `com.leocdp.action.result.v2` | `leocdp.v2.action.commands`, `leocdp.v2.action.results` |
| 7. New Experience | `experience-outcome` | `com.leocdp.experience.outcome.v2` | `leocdp.v2.experience.outcomes` |

The topic names are recommendations. For a smaller deployment, some contracts can share a physical topic and be routed by `type`; retain separate logical contracts regardless.

---

## 3. Phase 1 — EXPERIENCE: canonical event ingestion

### 3.1 Responsibility

Receive events from web/mobile SDKs, POS, eCommerce, CRM, contact center, marketing systems, social platforms, partner APIs, and batch imports. Normalize source-specific formats into a stable canonical event while retaining the original source reference.

### 3.2 Contract

**Schema:** `schemas/01-experience-event.schema.json`  
**Example:** `examples/01-experience-event.example.json`

Core payload fields:

- `event_type`: normalized business event name, e.g. `product.view`, `order.completed`, `service.center.search`.
- `event_category`: controlled category used for routing and analytics.
- `subject`: known customer, lead, account, or anonymous visitor reference.
- `identifiers`: identity evidence; values are sensitive and should be tokenized or protected at rest.
- `channel` and `source_system`: origin and acquisition mode.
- `event_properties`: event-specific attributes, namespaced by domain where possible.
- `commerce` and `context`: optional typed extensions for common high-value fields.
- `consent`: snapshot/reference of applicable permission at collection time.
- `processing`: ingestion time, schema status, identity-resolution status, and quality flags.

### 3.3 Pipeline steps

1. **Source adapter:** receive SDK/API/webhook/CDC/file payload and authenticate the source.
2. **Tenant resolution:** derive tenant from credentials/configuration, not from untrusted payload alone.
3. **Raw landing:** store immutable source payload with source URI, checksum, and received time.
4. **Normalization:** map source names and fields to canonical `event_type`, `channel`, `source_system`, and typed properties.
5. **Identity resolution:** attach `subject` only when deterministic or approved probabilistic evidence meets threshold; otherwise preserve anonymous identity.
6. **Consent and purpose tagging:** attach permission evidence for collection and intended processing.
7. **Validation:** validate JSON Schema and semantic rules; route invalid events to quarantine/DLQ with a machine-readable error.
8. **Deduplication:** use source event ID or a deterministic idempotency key; retain dedupe decision.
9. **Publish:** write canonical event to stream and durable lake storage.

### 3.4 Semantic validation beyond JSON Schema

- `time` must not be implausibly far in the future; late-arriving events are accepted under a defined lateness policy.
- `tenantid` must match authenticated source configuration.
- `subject.subject_type=anonymous_visitor` should not require a `profile_id`.
- A `commerce.value` must be accompanied by a valid currency where monetary values are present.
- `identity_confidence` is meaningful only when identity resolution was attempted.
- A consent status of `denied`, `withdrawn`, or `unknown` must restrict downstream purposes according to the organization's policy.
- `event_properties` is flexible by design, but source-specific schemas should validate it before canonical mapping.

### 3.5 Storage and routing

- Raw: immutable source payload, partitioned by ingestion date and tenant.
- Canonical event stream: low-latency consumers for Perception and event-driven workflows.
- Curated event store: normalized records for historical analytics and feature computation.
- Suggested partition key: `tenantid + subject.subject_id` where per-subject ordering is required. Avoid partitioning only by tenant if a tenant is very large, and monitor hot keys.

---

## 4. Phase 2 — LEARNED MODEL: feature and model signal production

### 4.1 Responsibility

Convert event history into reusable metrics, features, predictions, segments, affinities, behavioral patterns, and forecasts. This is the accumulated-learning path, not the real-time context assembler.

### 4.2 Contract

**Schema:** `schemas/02-learned-signal.schema.json`  
**Example:** `examples/02-learned-signal.example.json`

A signal contains:

- `signal_type` and `signal_name`: what is being published.
- `value`: output value; scalar or structured value depending on signal type.
- `score` and `score_semantics`: optional numeric score with explicit interpretation.
- `confidence`: confidence in the signal, not necessarily a calibrated probability.
- `model`: model ID/version and feature-set version when a model is involved.
- `observation_window`: the data window used to calculate the signal.
- `evidence`: references to input events, records, or other signals.
- `valid_until`: optional expiry for time-sensitive predictions.

### 4.3 Signal examples

| Signal type | `signal_name` example | Value example | Producer |
|---|---|---|---|
| Metric | `rfm.recency_days` | `12` | Feature pipeline |
| Feature | `purchase_frequency_90d` | `4` | Feature pipeline |
| Prediction | `churn_probability_30d` | `0.74` | Churn model |
| Segment membership | `segment.lifecycle` | `active_high_value` | Segmentation engine |
| Behavior pattern | `journey.pattern` | `{ "steps": [...] }` | Pattern discovery |
| Forecast | `clv.predicted_12m` | `12500000` | CLV model |

### 4.4 Pipeline steps

1. Read canonical experience events and trusted reference data.
2. Apply event-time windows and late-event handling.
3. Build feature vectors at a documented grain and as-of time.
4. Calculate descriptive features and business metrics.
5. Execute model inference and segmentation jobs.
6. Emit one signal record per subject/signal/version or a documented batch artifact reference for large outputs.
7. Include model/feature-set version, observation window, confidence, and evidence references.
8. Monitor model quality, feature freshness, drift, and output distributions.
9. Publish updates to the signal stream and feature store; write reproducible outputs to the analytical store.

### 4.5 Semantic controls

- A probability must be in `[0,1]` and labelled with `score_semantics=probability`.
- A raw or normalized score must not be presented as a probability.
- The `observation_window.start` must be earlier than or equal to `end`.
- The model version and feature-set version must be resolvable in a model registry.
- Prediction timestamps and expiry must be explicit for decisions that depend on freshness.
- Evidence references must be reproducible; do not embed huge source event arrays in the signal.

---

## 5. Phase 3 — KERNEL / LENS: Dynamic Persona state management

### 5.1 Responsibility

Maintain a versioned customer state built from verified profile facts, declared preferences, observed behavior, and model inferences. Dynamic Persona is an evidence-backed representation, not a free-form LLM-generated biography.

### 5.2 Contract

**Schema:** `schemas/03-persona-state.schema.json`  
**Example:** `examples/03-persona-state.example.json`

Each attribute must carry:

- `dimension`: interests, intent, values, needs, state, preferences, affinity, risk, lifecycle, or other.
- `key` and `value`: a typed attribute.
- `epistemic_status`: `observed`, `declared`, `inferred`, or `predicted`.
- `confidence`: numeric confidence from 0 to 1.
- `evidence`: one or more references supporting the attribute.
- `updated_at`, optional validity dates, and optional decay half-life.
- `sensitivity`: classification used by access control and purpose policy.

### 5.3 Update algorithm

1. Consume relevant new events and learned signals.
2. Resolve the affected customer subject and load the latest persona version.
3. Map each evidence item to one or more persona dimensions.
4. Determine epistemic status: explicit customer declaration, direct observation, inference, or prediction.
5. Calculate confidence with documented source reliability and temporal decay rules.
6. Reconcile contradictory evidence using precedence rules; do not silently erase conflict.
7. Expire or downgrade stale hypotheses.
8. Emit a new immutable persona version with `previous_persona_version` and `change_reason`.
9. Update the current persona projection using compare-and-swap or optimistic concurrency.

### 5.4 Recommended evidence precedence

A possible default precedence, configurable by attribute type:

1. Verified customer declaration or verified operational fact.
2. High-confidence deterministic observation.
3. Repeated consistent behavior.
4. Validated predictive model output.
5. Single-event inference.

This is not a universal ranking. For example, a customer's current explicit preference may override an old transaction-derived preference. Store the policy version used to reconcile attributes.

### 5.5 Important rule

A predicted intent must never be serialized as an observed fact. If a customer searched for service, the platform may infer service intent; it must not claim that the customer has decided to book a service.

---

## 6. Phase 4 — PERCEPTION: Context 360 assembly

### 6.1 Responsibility

Build a time-bounded context snapshot for a particular trigger, interaction, or decision. Pull together the latest persona state, fresh events, learned signals, channel details, current journey situation, environment, and restrictions.

### 6.2 Contract

**Schema:** `schemas/04-context-snapshot.schema.json`  
**Example:** `examples/04-context-snapshot.example.json`

The snapshot includes:

- `context_as_of`: the exact point in time represented.
- `trigger`: event/API/agent/scheduled trigger causing assembly.
- `channel`: current touchpoint and session.
- `persona_ref`: exact persona version used.
- `signals`: selected real-time and learned signals with freshness metadata.
- `situation`: journey stage and current operational situation.
- `environment`: optional permitted device, time, and coarse-location attributes.
- `needs`: explicit or inferred in-the-moment needs with confidence and evidence.
- `restrictions`: consent, allowed channels, suppressions, and policy tags.
- `expires_at`: time after which the snapshot must not be used for a new decision.

### 6.3 Context assembly workflow

1. Accept a trigger with tenant and subject context.
2. Fetch current subject profile and latest valid persona version.
3. Read the recent event window from the real-time store/stream state.
4. Fetch relevant learned signals from the feature store or signal cache.
5. Resolve current channel, session, journey stage, and open service/sales state.
6. Add optional environment data only if purpose and consent permit it.
7. Compute immediate needs as explicit/inferred/predicted hypotheses.
8. Apply source freshness and precedence rules.
9. Attach evidence references and data-quality warnings.
10. Set a short context TTL and publish the immutable snapshot.

### 6.4 Context freshness policy

Each signal should have a source-specific freshness SLA. A recent click may expire from the active context in minutes; CLV may remain useful longer; consent must be re-checked at execution time. `expires_at` is a safety limit, not a guarantee that every embedded signal remains fresh until then.

### 6.5 Real-time vs historical context

Perception should not copy the full customer history into every context document. It should include only the relevant window and stable references. Historical evidence can be retrieved by reference when an agent or decision explanation needs it.

---

## 7. Phase 5 — INTERPRETATION: Decision Intelligence and Next Best Action

### 7.1 Responsibility

Evaluate one decision request against a specific Context 360 version, business objectives, candidate actions, and mandatory policies. Produce an explainable decision record. This phase recommends; it does not itself send messages or call external systems.

### 7.2 Contract

**Schema:** `schemas/05-decision-record.schema.json`  
**Example:** `examples/05-decision-record.example.json`

### 7.3 Decision sequence

1. Validate tenant, caller permissions, and request type.
2. Load the referenced context snapshot and verify it has not expired.
3. Resolve the applicable objective hierarchy and business KPI.
4. Generate candidate actions using rules, models, recommendation services, or bounded LLM reasoning.
5. Score candidate relevance, expected value, customer impact, risk, confidence, and cost.
6. Evaluate hard guardrails: consent, legal purpose, suppression, channel eligibility, frequency cap, inventory/offer validity, brand safety, and user permissions.
7. Remove ineligible candidates before selecting the best candidate.
8. Select one action, choose `no_action`, or route to `human_review` if confidence/risk thresholds require it.
9. Generate an explanation using evidence references and reason codes.
10. Persist the decision record with the context ID/version, model versions, rule-set version, and expiry.

### 7.4 Decision invariants

- `decision_status=selected` requires a non-null `selected_action` and a policy result of `passed`.
- `decision_status=no_action` requires `selected_action=null` and a reason in the explanation.
- `decision_status=human_review` requires a human approval workflow before an action command is accepted.
- Any hard policy failure blocks execution regardless of model score or LLM output.
- The selected action must exist among eligible candidates.
- A decision must reference an immutable context snapshot, not a mutable “latest context” pointer.

These are semantic invariants and should be enforced in application/business validation in addition to JSON Schema.

---

## 8. Phase 6 — ACTION: command, orchestration, and result

### 8.1 Responsibility

Turn an approved decision into a command, execute it through an authorized channel adapter or workflow, and publish an action result. Keep command and result separate so command acceptance is not confused with delivery or business success.

### 8.2 Contracts

**Command schema:** `schemas/06a-action-command.schema.json`  
**Command example:** `examples/06a-action-command.example.json`  
**Result schema:** `schemas/06b-action-result.schema.json`  
**Result example:** `examples/06b-action-result.example.json`

### 8.3 Command workflow

1. Consume a decision record with `decision_status=selected`.
2. Verify the selected action and decision/context references.
3. Verify caller, service, tenant, and agent permissions.
4. Re-check current consent, frequency caps, suppressions, expiry, and channel availability immediately before execution.
5. Require approval when the decision or policy requires it.
6. Generate an idempotency key; persist command state before calling the external provider.
7. Execute through channel adapter, CRM connector, workflow engine, or agent tool.
8. Retry only retryable failures; use bounded attempts and backoff.
9. Publish action result for accepted, queued, executing, delivered, failed, rejected, cancelled, or expired transitions.
10. Emit telemetry and correlate later customer responses with `action_id` and `decision_id`.

### 8.4 Idempotency and state machine

Suggested lifecycle:

```text
CREATED -> VALIDATED -> APPROVED -> QUEUED -> EXECUTING
                                          |       |
                                          |       +--> EXECUTED -> DELIVERED
                                          |       +--> FAILED (retryable / terminal)
                                          +----------> REJECTED / CANCELLED / EXPIRED
```

- Same `idempotency_key` must not create duplicate side effects.
- A timeout after provider acceptance must be reconciled by provider ID/status query before retrying.
- `executed` means the adapter completed the operation; `delivered` means the channel/provider confirmed delivery where supported. Neither means the customer converted.
- Keep raw provider response outside broadly accessible event payloads; publish a sanitized status and reference.

### 8.5 AI Agent execution boundaries

AI agents should receive scoped tools and minimal context. Tool execution must be mediated by the same action-command and policy pipeline. The agent's textual statement “done” is not proof of execution; only an action result from the trusted adapter is authoritative.

---

## 9. Phase 7 — NEW EXPERIENCE: outcome capture and feedback

### 9.1 Responsibility

Capture customer response and business outcomes, correlate them to the decision and action, then feed normalized evidence back to Experience and the learning plane.

### 9.2 Contract

**Schema:** `schemas/07-experience-outcome.schema.json`  
**Example:** `examples/07-experience-outcome.example.json`

### 9.3 Outcome workflow

1. Capture impression, view, click, reply, purchase, booking, service completion, review, CSAT/NPS, repeat purchase, retention, churn, unsubscribe, or complaint.
2. Normalize event time, source, channel, and subject.
3. Correlate to `decision_id`, `action_id`, campaign, journey, and experiment where possible.
4. Record whether the outcome is directly observed, estimated, or attributed.
5. Record attribution method and window; do not imply incrementality from last-touch attribution.
6. Publish outcome as a new experience event and preserve the outcome contract for downstream analytics.
7. Update features, model evaluation datasets, persona evidence, and decision-performance metrics according to the appropriate freshness schedule.

### 9.4 Attribution vs causal impact

An outcome can be correlated with an action without being caused by it. `attribution.method` describes the attribution logic; `is_incremental=true` should only be used when supported by a valid experiment or causal measurement design.

---

## 10. Pipeline integration reference

### 10.1 Suggested logical topics and consumers

| Topic | Producer | Primary consumers | Storage projection |
|---|---|---|---|
| `leocdp.v2.experience.events` | Ingestion / source adapters | Stream processor, Perception, lake writer | Raw + canonical event lake, event store |
| `leocdp.v2.learned.signals` | Feature / model platform | Persona service, Context service, Decision service | Feature store, signal history |
| `leocdp.v2.persona.states` | Persona service | Context service, Decision Interface, agents | Current-state KV + immutable history |
| `leocdp.v2.context.snapshots` | Context service | Decision service, audit, agents | Short TTL cache + durable decision snapshot archive |
| `leocdp.v2.decision.records` | Decision service | Activation orchestrator, audit, UI | Immutable decision log |
| `leocdp.v2.action.commands` | Activation orchestrator | Channel adapters, CRM, workflow/agent tool | Command state store |
| `leocdp.v2.action.results` | Channel adapters | Outcome correlation, monitoring, UI | Action ledger |
| `leocdp.v2.experience.outcomes` | Outcome capture | Event ingestion, feature pipeline, analytics | Outcome fact table + event lake |

### 10.2 Partitioning and ordering

- Use tenant-aware partition keys. For per-customer ordering, a key such as `tenantid:subject_id` is a reasonable starting point.
- Do not assume global ordering across partitions or topics.
- Preserve `time` (event time), processing time, and sequence/version metadata separately.
- Design consumers to handle duplicates, late events, and out-of-order delivery.
- Use the message `id` for event deduplication and `idempotency_key` for side-effect deduplication.

### 10.3 Delivery semantics

Recommended baseline is at-least-once delivery with idempotent consumers. “Exactly once” across an event broker, database, and third-party channel provider is not generally achieved by a broker setting alone. Use transactional outbox/inbox patterns, idempotency keys, and reconciliation jobs around side effects.

### 10.4 Stream processing and lakehouse zones

```text
SDK / API / POS / CRM / Ads / App / Partner
                    |
                    v
             API Gateway / Ingestion
                    |
             Raw immutable landing
                    |
                    v
              Event broker
                    |
       +------------+-------------+
       |                          |
       v                          v
 Real-time context path      Lakehouse / object store
       |                          |
       v                          v
 Perception / Decision       Bronze -> Silver -> Gold
       |                          |
       v                          v
 Activation                  Feature engineering
       |                          |
       +----> Outcome              v
               |              Model training / batch inference
               +------------------+
                                  |
                                  v
                           Learned signals
                                  |
                                  v
                           Persona refresh
```

Suggested storage mapping:

- **Bronze:** immutable source payload and original metadata.
- **Silver:** validated canonical events and conformed dimensions.
- **Gold:** customer-level features, segments, metrics, outcome marts, and analytical aggregates.
- **Operational stores:** latest persona, latest eligible signals, context cache, decision ledger, action ledger.

Do not use the analytical warehouse as the only low-latency online context store. Maintain an operational projection for real-time retrieval.

---

## 11. Schema validation, evolution, and CI/CD

### 11.1 Validation layers

| Layer | Example checks | Failure handling |
|---|---|---|
| JSON parsing | Valid UTF-8 JSON object | Reject/quarantine |
| JSON Schema | Required fields, types, enums, ranges, shape | Quarantine + validation error |
| Semantic validation | Time order, decision invariants, valid references | Reject command or route for review |
| Policy validation | Tenant, consent, purpose, permissions, suppression | Block action; record policy result |
| Referential validation | Persona/context/decision/action IDs exist and match tenant | Retry on temporary dependency; DLQ on permanent mismatch |
| Business validation | Currency, inventory, offer validity, campaign rules | No action or human review |

JSON Schema `format` is an annotation in the base 2020-12 dialect unless the validator enables format assertions. Configure an explicit format checker for `date-time`, `uuid`, and URI formats, or enforce these semantics in application code as well.

### 11.2 Compatibility rules

- **Backward-compatible additive change:** add an optional field; old consumers should ignore unknown fields only where the contract explicitly permits it.
- **Breaking change:** rename/remove a field, change type, change meaning, tighten an enum, or make an optional field required. Publish a new major contract version (`v3`) or a new event type.
- Never silently repurpose an existing field.
- Pin consumers to supported schema versions and track deprecation dates.
- Add schema and example validation to CI before merge.
- Keep schemas immutable once published to production; issue a new version for a breaking semantic change.

The examples in this package are validated against the included schemas using JSON Schema Draft 2020-12 and format checking. The validator also applies cross-field semantic checks that a JSON Schema alone cannot fully guarantee, such as timestamp ordering, selected-candidate eligibility, and action-result consistency.

### 11.3 Suggested CI checks

1. Parse every schema as JSON.
2. Validate every schema against the Draft 2020-12 meta-schema.
3. Validate every example payload against its corresponding schema with format checking enabled.
4. Run semantic assertions for cross-field rules that JSON Schema cannot express conveniently.
5. Compare schema changes against the previous released version for compatibility.
6. Publish schema artifacts with immutable version and checksum.

A minimal Python validator:

```python
import json
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker

for schema_path in Path("schemas").glob("*.schema.json"):
    schema = json.loads(schema_path.read_text())
    Draft202012Validator.check_schema(schema)

for example_path in Path("examples").glob("*.example.json"):
    stem = example_path.name.replace(".example.json", "")
    if stem.startswith("06a-"):
        schema_name = "06a-action-command.schema.json"
    elif stem.startswith("06b-"):
        schema_name = "06b-action-result.schema.json"
    else:
        schema_name = stem + ".schema.json"
    schema = json.loads((Path("schemas") / schema_name).read_text())
    payload = json.loads(example_path.read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(payload)

print("All schemas and examples are valid")
```

---

## 12. Failure handling and replay

### 12.1 Error taxonomy

- `SCHEMA_INVALID`: malformed or structurally invalid payload.
- `TENANT_MISMATCH`: tenant context does not match authenticated producer/consumer.
- `IDENTITY_AMBIGUOUS`: identity resolution cannot safely select a profile.
- `REFERENCE_NOT_FOUND`: referenced persona/context/decision/action is unavailable.
- `REFERENCE_VERSION_MISMATCH`: reference exists but version differs from requested version.
- `POLICY_BLOCKED`: consent, purpose, access, frequency, or other policy blocks processing.
- `STALE_CONTEXT`: decision request references an expired or superseded context.
- `ACTION_DUPLICATE`: action idempotency key has already produced a side effect.
- `PROVIDER_RETRYABLE`: temporary channel or network failure.
- `PROVIDER_TERMINAL`: provider rejection that should not be retried automatically.

### 12.2 Retry policy

- Retry transient network, timeout, rate-limit, and temporary dependency failures with exponential backoff and jitter.
- Do not retry permanent schema or policy failures without a corrected payload or new authorization.
- Route poison messages to a DLQ with original payload reference, error code, validator version, and trace IDs.
- Support replay by event/message ID, bounded by tenant authorization and replay policy.
- Replayed messages must retain original event time and add replay metadata in transport headers or a separate operational record; do not rewrite the business event timestamp.

---

## 13. Security, privacy, and multi-tenancy

- Resolve tenant from authenticated producer credentials and validate the envelope `tenantid` against it.
- Use tenant-aware authorization on every read, write, stream subscription, feature retrieval, and agent tool call.
- Prefer tokenized identifiers in streams; store direct identifiers in a protected identity vault or approved profile store.
- Avoid direct phone/email/address values in `subject`, `correlationid`, logs, prompts, and action telemetry.
- Attach consent and purpose references where needed; re-check consent immediately before activation.
- Apply data minimization to Context 360 and agent context: include only the attributes required for the current task.
- Classify persona attributes and control access based on sensitivity and processing purpose.
- Encrypt data in transit and at rest; maintain audit logs for access to restricted attributes.
- Apply retention and deletion policies to raw, canonical, derived, cache, and replay copies consistently.

---

## 14. Operational observability

Every stage should emit metrics, logs, and traces with `tenantid`, message ID, correlation ID, causation ID, producer, contract type/version, and trace ID. Do not use raw PII as metric labels.

| Stage | Pipeline metrics | Quality / business metrics |
|---|---|---|
| Experience | ingest rate, lag, parse failures, DLQ rate, duplicate rate | schema-valid %, identity resolution %, consent coverage |
| Learned Model | feature compute latency, inference latency, freshness lag | prediction quality, drift, feature coverage |
| Persona | update latency, version conflicts, expired attributes | evidence coverage, attribute freshness, correction rate |
| Perception | context assembly latency, cache hit rate, stale snapshot rate | completeness, freshness, warning rate |
| Interpretation | decision latency, policy evaluation latency, no-action rate | decision acceptance, explanation coverage, policy-block rate |
| Action | queue depth, provider latency, retry rate, terminal failures | accepted/executed/delivered rates, duplicate side effects |
| New Experience | outcome capture lag, unmatched outcomes, correlation coverage | conversion, retention, satisfaction, experiment lift |

Recommended SLOs should be established per use case. A web personalization request, a nightly churn score, and a post-purchase survey do not have the same latency requirement.

---

## 15. Reference end-to-end sequence

```text
1. Mobile SDK       -> experience event (service.center.search)
2. Ingestion        -> validate, normalize, persist, publish
3. Feature service  -> learned signal (service_intent_score=0.87)
4. Persona service  -> persona version 18 (intent=inferred)
5. Context service  -> Context 360 snapshot version 1
6. Decision service-> decision record (recommend_service)
7. Policy engine    -> consent + frequency + channel checks pass
8. Activation      -> action command (show_recommendation)
9. App adapter      -> action result (delivered)
10. Customer        -> clicks service recommendation
11. Outcome service -> experience outcome (click; decision/action IDs linked)
12. Learning plane  -> refresh features and evaluate model/decision outcome
13. Persona service -> update persona only if evidence changes customer state
```

The example JSON records in `examples/` represent this sequence using synthetic data. The timestamps and identifiers are illustrative and should be replaced with production-generated values.

---

## 16. Implementation checklist

### Contract foundation
- [ ] Agree canonical event taxonomy and naming convention.
- [ ] Agree tenant and subject identifier model.
- [ ] Register schemas and schema ownership.
- [ ] Decide whether the broker uses one topic per contract or routes by CloudEvents `type`.
- [ ] Establish format-checking and semantic-validation libraries.

### Experience
- [ ] Build source adapters and raw landing.
- [ ] Implement canonical mapping, identity evidence, consent tagging, and deduplication.
- [ ] Configure quarantine/DLQ and replay.

### Learned Model and Persona
- [ ] Define feature catalog and feature-set versioning.
- [ ] Register model versions and score semantics.
- [ ] Define Persona attribute taxonomy, evidence precedence, confidence, and decay.
- [ ] Implement immutable persona version history.

### Perception and Interpretation
- [ ] Define context freshness SLAs and TTLs per signal.
- [ ] Implement context snapshots with immutable persona/context references.
- [ ] Define objectives, candidate actions, hard guardrails, and no-action behavior.
- [ ] Implement decision explanation and audit record.

### Action and Outcome
- [ ] Implement command/result state machine and idempotency.
- [ ] Re-check consent and policies before side effects.
- [ ] Implement provider reconciliation, retries, and action ledger.
- [ ] Capture outcome events with decision/action correlation.

### Production readiness
- [ ] Add schema/example checks to CI.
- [ ] Add tenant-isolation and authorization tests.
- [ ] Add contract compatibility checks.
- [ ] Add observability, SLOs, alerting, replay, retention, and deletion workflows.
- [ ] Run end-to-end tests across all seven phases.

---

## 17. Final design statement

**LEO CDP 2.0 is an evidence-driven Context Intelligence & Decision Platform.** Its pipeline is a governed graph of versioned data contracts, not simply a sequence of ETL jobs. Experience captures evidence; Learned Model derives knowledge; Kernel / Lens maintains an evolving customer representation; Perception assembles the current situation; Interpretation produces an explainable and policy-bounded decision; Action executes an authorized command; New Experience measures the response and feeds the next learning cycle.

The non-negotiable integration keys are **tenant, subject, event/message ID, correlation ID, causation ID, schema version, event time, evidence references, and model/policy versions**. These allow each pipeline stage to remain independently deployable while preserving end-to-end traceability and governance.


---

## 18. Standards references

- [JSON Schema specification](https://json-schema.org/specification) — Draft 2020-12 is used for this contract set.
- [JSON Schema Draft 2020-12](https://json-schema.org/draft/2020-12/) — validation vocabulary and schema dialect.
- [CloudEvents JSON format](https://github.com/cloudevents/spec/blob/main/cloudevents/formats/json-format.md) — event envelope and JSON serialization model.
