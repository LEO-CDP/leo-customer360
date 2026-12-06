---
title: Customer profile page
page: "/profiles/:id"
---

# Customer profile page

> **Vietnamese version:** [`profile-detail-vi.md`](profile-detail-vi.md)

One unified customer (`cdp_master_profiles`): identity, timeline, AI persona (`cdp_customer_personas`), segment and IAB tags, linked raw records (`cdp_profile_links`), domain attributes (`cdp_domain_profiles`), value/risk scores. Open it from **Profiles** by selecting a row. All sections appear on one three-column screen.

## Actions
- **Edit**: **Edit profile** in the identity card opens **Edit Personal Information** (name, email, phone, birth date, gender, domain, source, tier, KYC, primary relationship, status `Active`/`Inactive`/`Deleted`, company, address, lifecycle stage, consent flags). Saving triggers an async Dagster persona recompute.
- **Recorded consent**: the form supports email, SMS, push, Zalo, WhatsApp, voice, Meta Ads, Google Ads, and TikTok consent flags via the PATCH API. Set a flag to true only with verified consent evidence; the profile stores the decision, not evidence. Missing or non-boolean consent is not granted. Meta/Google/TikTok consent is provider-specific, not inferred from email.
- **Add attribute**: **Add Attribute** in **Domain Attributes** (`PUT /api/v1/master-profiles/{id}/domain-attributes`); new JSONB keys auto-register in `cdp_profile_attributes` as segmentable.
- **Timeline range**: `24 hours`, `7 days`, `30 days`, or `Custom`, then **Apply** or **Reset**.
- **Identity link**: **View details** on an **Identity Graph Links** row shows the raw profile and its `match_method` / `match_score`.
- **Personalized content**: **Personalized Items** filter: `All`, `News`, `Videos`, `Products`, or `Articles`.

## Sections
**Left column**
- **Identity card**: `master_profile_id`, source, first/last seen, domain, tier, **Edit profile**.
- **Customer Persona**: AI persona, overall match score (/100), six component scores (`Behavior`, `Engagement`, `Financial`, `Loyalty`, `Relationship`, `Risk Factor`), confidence, **Next Best Action**, **Recent Transitions** (or `"No persona computed yet"`).
- **Activation Channels & detail cards**: Identity Details, Communication Preferences (literal-true consent vs the separate `eligibility_policy` readiness result), Working Details, Address Details, Other Attributes, **Identity Matching Data & Evidence** (`external_ids`, `device_ids`, `advertising_ids`, `cookie_ids`).

**Center column**
- **Profile Overview** and **Data source analytics**: tier, status, relationship, customer since, lifecycle, KYC; events per data source.
- **Attributes & Segments**: `segmentation_tags`, IAB `audience_tags`, and top interest categories.
- **Engagement Summary & Cross-Channel Activity**: engagement score, logins, transactions, total/average spend, app/web sessions, service contacts.
- **Domain Attributes** (`cdp_domain_profiles.domain_attributes`), **Identity Graph Links** (raw records in `cdp_raw_profiles_stage`), **Timeline** (newest-first, from the S3 event projection).

**Right column**
- **Scoring & Value**: lead score, churn risk, predictive and historical CLV, completeness, identity confidence.
- **Personalized Items**: recommended content and products.

## FAQ
- **Where to change lifecycle stage or tier?** **Edit profile** in the identity card.
- **Does tracking consent grant marketing consent?** No. `leoTrackingConsent` controls tracking only. Marketing opt-ins are separate channel/provider fields.
- **What does eligibility mean?** A deterministic per-channel check from recorded consent and active suppressions; not a legal-compliance determination. Senders re-check at dispatch.
- **Can I edit `eligibility_policy`?** No. Derived, read-only. Updating consent clears that snapshot; rerun the segment's eligibility workflow.
- **Why is there no persona?** `PersonaResolutionEngine` computes personas asynchronously; `"No persona computed yet"` means it has not run for this customer.
- **Where are recent activity and value scores?** **Timeline** (center) and **Scoring & Value** (right).
