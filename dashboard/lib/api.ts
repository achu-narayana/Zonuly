"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// On Vercel the build sets NEXT_PUBLIC_API_PROXY to "/zapi", a same-origin proxy to the
// production API (next.config.ts); elsewhere the explicit base or the local API.
export const API_BASE =
  process.env.NEXT_PUBLIC_API_PROXY || process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8000";

/* ---------------------------------------------------------------- types */

export type Job = {
  id: number;
  company_id: number | null;
  company_name: string;
  title: string;
  location: string | null;
  remote: boolean;
  url: string;
  source: string;
  posted_at: string | null;
  scraped_at: string | null;
  salary_min_lpa: number | null;
  salary_max_lpa: number | null;
  salary_raw: string | null;
  currency: string | null;
  match_score: number | null;
  embed_sim: number | null;
  status: string;
  reasons: string[];
  verdict: string | null;
  breakdown: Record<string, number>;
  gaps: string[];
  description?: string;
  company?: Company | null;
  contacts?: Contact[];
};

export type Company = {
  id: number;
  name: string;
  website: string | null;
  domain: string | null;
  github_org: string | null;
  email_pattern: string | null;
  notes?: string | null;
  ats?: string | null;
  jobs?: number;
  contacts?: number;
  best_score?: number | null;
  contacts_found_at: string | null;
};

export type Contact = {
  id: number;
  company_id: number;
  company_name: string | null;
  name: string | null;
  role: string | null;
  email: string | null;
  github: string | null;
  linkedin: string | null;
  source: string;
  confidence: string;
  /** Does the evidence place them there now? verified-current | likely-current | unconfirmed | generic */
  affiliation?: string | null;
  affiliation_evidence?: string | null;
  email_kind?: string | null;
  handle?: string | null;
  is_recruiter: boolean;
  /** Tejmul mailed them from a numbered hand-off CSV (`--done CSVn`). Read-only. */
  mailed_by_tejmul?: boolean;
  research: { hook?: string; shared_ground?: string; notes?: string; repos?: unknown[] } | null;
  researched_at: string | null;
  created_at: string | null;
};

/** GET /api/leads — the People page: one referrer, where they came from and where the
 *  company is. `email` is masked on the public instance. */
export type LeadSource = "linkedin" | "github" | "team" | "talks" | "web";
export type Lead = Contact & {
  channel: LeadSource;
  city: string | null;
  /** Bengaluru | Hyderabad | India | Remote — the referral job's queue bucket */
  bucket: string | null;
  company_star: boolean;
  found_at: string | null;
  /** The hand-off CSV they went out in — CSV1, CSV2, … — or null if none yet. Read-only. */
  csv_batch?: number | null;
};
export type LeadsPayload = {
  items: Lead[];
  total: number;
  offset: number;
  limit: number;
  /** with_email: people in this view with a proved address; people_with_address: everyone with one
   *  (jobhunter/metrics.py — the same number the Dashboard and Scraping health show). */
  counts: { total: number; linkedin: number; with_email: number; people_with_address?: number; by_source: Record<LeadSource, number> };
  source: string;
  city: string;
  who: string;
};

export type Email = {
  id: number;
  contact_id: number;
  company_id: number;
  job_id: number | null;
  contact_name: string | null;
  contact_role: string | null;
  contact_confidence: string | null;
  contact_affiliation?: string | null;
  company_name: string | null;
  to_email: string;
  subject: string;
  body: string;
  kind: string;
  status: string;
  error: string | null;
  gmail_thread_id: string | null;
  created_at: string | null;
  approved_at: string | null;
  sent_at: string | null;
  followup_sent: boolean;
  review_flags?: { kind: string; detail: string }[];
  evidence?: {
    person?: { evidence?: string | null; hook?: string | null; shared_ground?: string | null; repos?: string | null };
    company?: Record<string, { text: string; source: string | null }>;
    role?: { title?: string | null; where?: string | null; why_it_fits?: string | null };
  } | null;
  expires_at?: string | null;
  stale?: boolean;
  address_confidence?: string | null;
  candidate_id?: number;
  job?: Job | null;
  replies?: Reply[];
  // the composer's record (outreach/compose.py)
  structure?: string | null;
  subject_pattern?: string | null;
  hook_type?: string | null;
  words?: number | null;
  quality?: number | null;
  quality_detail?: Quality | null;
  writer?: string | null;
  polish_pending?: boolean | null;
  contract?: Contract | null;
};

/* ---------------------------------------------------------------- the composer (outreach/compose.py) */

export type QualityPart = { score: number; of: number; detail: string };
export type Quality = { score: number; verdict: "good" | "ok" | "rewrite"; parts: Record<string, QualityPart> };
export type Hook = { type: string; sentence: string; anchor: string; source: string; specificity: number };
export type NeedProof = {
  need: string | null; what: string; kind: string | null; status: string | null; quote: string | null;
  url: string | null; proof: string; topic: string | null; proof_source: string | null; resume_line: string;
};
export type Contract = {
  first_name: string | null; full_name: string | null; recipient_role: string | null; role_class: string | null;
  company: string | null; target_role: string | null; target_role_full: string | null; target_role_url: string | null;
  hook: Hook | null; hook_alternatives: Hook[]; need: NeedProof | null; proofs: NeedProof[];
  resume_link: string | null; structure: string | null; structure_why: string | null; small: boolean;
  missing: string[]; missing_labels: string[];
};
export type NotClaimed = { kind: string; what: string; quote: string | null; url: string | null };

export type Proposal = {
  id: number; run_id: string; created_at: string; rank: number; complete: boolean; missing: string[];
  market: string;
  recipient: { name: string | null; first_name: string | null; role: string | null; role_class: string | null;
    email: string | null; address: string | null; affiliation: string | null; affiliation_evidence: string | null;
    profile: string | null };
  company: { id: number | null; name: string | null; website: string | null; description: string | null;
    funding: string | null; team_size: number | null; list: string | null; small: boolean };
  role: { id: number | null; title: string | null; url: string | null; location: string | null;
    remote_anywhere: boolean | null; selection_score: number | null };
  structure: { id: string; label?: string; for?: string; why?: string; chosen_because: string | null };
  hook: Hook | null; hook_alternatives: Hook[] | null; needs: NeedProof[] | null; not_claimed: NotClaimed[] | null;
  subjects?: { pattern: string; subject: string }[]; subject?: string; subject_pattern?: string;
  body?: string; message?: string; words?: number; quality?: Quality; flags?: { kind: string; detail: string }[];
  writer?: string; model_note?: string | null; template_body?: string; template_quality?: number;
  model_body?: string | null; model_quality?: number | null;
  followup?: { subject: string; body: string; after_days: number; new_value: boolean };
};
export type Proposals = {
  run_id: string | null; created_at: string | null; items: Proposal[];
  summary: { complete: number; incomplete: number; mean_quality: number | null;
    structures: Record<string, number>; markets: Record<string, number> };
};

/* ---------------------------------------------------------------- tracking (outreach/tracker.py) */

export type TrackRow = {
  email_id: number; company_id: number; company_name: string | null; contact_name: string | null;
  contact_email: string; contact_role: string | null; job_title: string | null; job_id: number | null;
  subject: string; status: string; created_at: string | null; approved_at: string | null; sent_at: string | null;
  structure: string | null; quality: number | null; quality_verdict: string | null; writer: string | null;
  address_confidence: string | null;
  stage: string; sentiment: string | null; days_waiting: number | null; followup_due: string | null;
  followups: number; reply_snippet: string | null; replied_at: string | null;
};
export type Track = { counts: Record<string, number>; rows: TrackRow[] };
export type ThreadMessage = {
  type: "ours" | "theirs"; email_id: number; kind?: string; status?: string; to?: string; subject?: string;
  body: string; at: string | null; sent?: boolean; error?: string | null; reply_id?: number; from?: string;
  sentiment?: string | null; reason?: string | null; next?: string | null;
};
export type Thread = {
  email_id: number; company_name: string | null; contact_name: string | null; contact_role: string | null;
  to: string; job_title: string | null; job_url: string | null; structure: string | null;
  subject_pattern: string | null; hook_type: string | null; quality: Quality | null; contract: Contract | null;
  review_flags: { kind: string; detail: string }[] | null; writer: string | null; thread_id: string | null;
  lifecycle: { stage: string; sentiment: string | null; days_waiting: number | null; followup_due: string | null;
    followups: number; reply_snippet: string | null; replied_at: string | null };
  messages: ThreadMessage[];
};

/* ---------------------------------------------------------------- selection confidence (confidence.py / needs.py) */

export type SelectionBand = "high" | "medium" | "low" | "long_shot";
export type Market = "india" | "remote" | "abroad";

export type RoleRow = {
  id: number;
  title: string;
  company_id: number | null;
  company_name: string;
  location: string | null;
  url: string;
  source: string;
  posted_at: string | null;
  scraped_at: string | null;
  salary_min_lpa: number | null;
  salary_max_lpa: number | null;
  salary_raw: string | null;
  market: Market | null;
  score: number | null;
  band: SelectionBand | null;
  band_label: string | null;
  city: string | null;
  top_reasons: string[];
  main_blocker: string | null;
  cap: number | null;
  has_brief: boolean;
  synthesis: string | null;
  match_score: number | null;
  remote_anywhere: boolean;
};

export type SelectionTerm = {
  key: string; label: string; weight: number; value: number; points: number; why: string;
  quote: string | null; url: string | null;
};
export type SelectionBlocker = { kind: string; cap: number; why: string; quote: string | null; url: string | null };
export type SelectionWhy = {
  market: Market; score: number; raw: number; band: SelectionBand; band_label: string; cap: number | null;
  city: string | null; terms: SelectionTerm[]; blockers: SelectionBlocker[]; top_reasons: string[];
  main_blocker: string | null; notes: string[]; bands: Record<string, number>;
};

export type NeedItem = {
  text: string; kind: "stated" | "implied" | "building"; section: string; weight: number;
  quote: string; url: string | null; source: string; skills: string[]; trait: string | null;
  status: "covered" | "partial" | "uncovered"; evidence: string | null; evidence_where: string | null;
  covered_skills: string[]; missing_skills: string[]; evidence_skills?: string[];
  more_evidence?: { id: string; text: string; where: string; skill: string }[];
};
export type BuildingItem = { text: string; quote: string; url: string | null; source: string; published?: string | null };
export type NeedsBrief = {
  company: string; title: string; url: string;
  experience: { min_years: number | null; max_years: number | null; fresher: boolean; quote: string | null; fresher_quote: string | null };
  stated: NeedItem[]; implied: NeedItem[]; building: BuildingItem[];
  coverage: { share: number | null; covered: number; partial: number; uncovered: number; total: number };
  forbidden: string[]; helps: string | null; helps_model?: string; angles: string[];
  synthesis: string; stored?: boolean; built_at: string;
  model?: { building?: string; implied?: { need: string; quote: string; url: string | null; source: string }[]; rejected?: string[] };
  context?: { web: number; repos: number; errors: string[]; at: string | null };
};
export type RoleBrief = { role: RoleRow; selection: SelectionWhy | null; brief: NeedsBrief; brief_at: string | null };
export type RolesPage = {
  total: number; items: RoleRow[]; bands: Record<string, number>;
  counts: Record<string, Partial<Record<SelectionBand, number>>>;
  // issue #103: a signed-in user's own ranking, or why there is none yet (components/personal-note.tsx)
  personal?: boolean; needs_resume?: boolean; scoring_pending?: boolean; message?: string;
};

/* The decision brain (jobhunter/decide.py): P(offer) per Bengaluru / Hyderabad company. */
export type DecideVerdict = "target" | "fill_first" | "after_dsa" | "skip";
export type DecideStage = "open" | "reach" | "screen" | "call" | "loop" | "pay";
export type DecideQuestion = { label: string; p: number; evidence_strength: number; why: string; fill_fixes: boolean };
export type DecideRow = {
  company_id: number; name: string | null; city: string | null; pool: string; rank: number | null;
  verdict: DecideVerdict; verdict_label: string; reason: string | null;
  p_offer: number; p_lo: number; p_hi: number; one_in: number | null; odds: number; lift: number | null;
  stages: Record<DecideStage, number>; dsa: number; info: number; weakest: Exclude<DecideStage, "call"> | null;
  missing: string[]; best_job_id: number | null; best_job_title: string | null; filled_at: string | null; at: string | null;
  culture: { rating: number; reviews: number; source: string } | null;
  questions?: Record<string, DecideQuestion>;
  dsa_evidence?: { signal: string; delta: number; quote?: string | null }[];
  stage_labels?: Record<DecideStage, string>;
};
export type DecidePage = {
  items: DecideRow[]; counts: Record<string, Record<DecideVerdict | "shortlist", number>>;
  dsa_level: number; shortlist_sizes: Record<string, number>; generated_at: string | null;
};
export type DecideToday = {
  day: string;
  pick: {
    id: number; day: string; action: "fill" | "ask"; status: "picked" | "filled" | "asked" | "skipped"; note: string | null;
    at_pick: { p_offer: number; p_reach: number; verdict: DecideVerdict }; decision: DecideRow | null;
  } | null;
  skipped: { company_id: number; note: string | null }[];
};

/* The mixer (jobhunter/mixer.py): free layers first, then Apify only where data is missing. */
export type MixerPlan = {
  layers: { layer: string; in: number; out: number; dropped_sample: string[] }[];
  survivors: number;
  next: { company_id: number; name: string; pool: string; p_offer: number; verdict: DecideVerdict; dsa: number }[];
  queue_sample: { company_id: number; name: string; pool: string; p_offer: number }[];
  estimate_usd: number; spent_today_usd: number; mixer_spent_today_usd: number; mixer_daily_usd: number;
  apify_daily_usd: number; referral_reserve_usd: number; can_spend_now: boolean;
};

/* Upskill (jobhunter/upskill.py): the profile's gaps, ranked by expected offers gained. */
export type UpskillStatus = "todo" | "learning" | "done";
export type UpskillSkill = {
  skill: string; kind: "learn" | "prove"; companies_n: number; share: number; required_mentions: number;
  expected_offers_gained: number; pools: Record<string, number>;
  companies: { company_id: number; name: string; pool: string; rank: number | null; p_offer: number; gain: number }[];
  quotes: { company_id: number; company: string; role: string; quote: string | null; url: string | null; section: string }[];
  status: UpskillStatus; proof_url: string | null; proof_note: string | null; in_profile: boolean;
};
export type UpskillPage = {
  skills: UpskillSkill[]; companies_read: number; expected_offers_now: number; generated_at: string;
  dsa: { level_now: number; status: UpskillStatus;
         levels: { level: number; expected_offers_gained: number; companies_back: { company_id: number; name: string | null; pool: string; dsa: number }[] }[] };
};

/* The shortlist job (jobhunter/shortlist.py): one company at a time, every detail. */
export type ShortlistRow = {
  company_id: number; name: string | null; rank: number; status: "complete" | "partial" | "failed" | "waiting";
  missing: Record<string, string> | null; at: string | null; cost_usd: number;
};
export type ShortlistProgress = {
  pools: Record<string, { total: number; complete: number; partial: number; waiting: number; rows: ShortlistRow[] }>;
  next: { company_id: number; pool: string; rank: number; name: string | null } | null;
  parts: Record<string, string>; order: string[];
};

/* Every person at every shortlisted company (shortlist.referrals). */
export type ReferralPerson = {
  id: number; name: string | null; role: string | null; role_class: string; current: boolean; ready: boolean;
  email: string | null; address: string | null; email_kind: string | null; linkedin: string | null; github: string | null;
  x: string | null; source: string; found: string | null;
};
export type ShortlistReferrals = {
  totals: { companies: number; people: number; engineers: number; ready: number; with_address: number; real_address: number };
  companies: { company_id: number; name: string | null; pool: string; rank: number; p_offer: number; linkedin_url: string | null;
               engineers: number; with_address: number; people: ReferralPerson[] }[];
};

export type EventRow = {
  id: number; kind: string; status: string; company: string | null; company_id: number;
  contact: string | null; email_id: number; starts_at: string | null; ends_at: string | null;
  local: string | null; timezone: string | null; link: string | null; deadline: string | null;
  quote: string | null; needs_action: string | null; conflict_with: number | null;
  calendar_event_id: string | null; created_at: string;
};

export type Reply = {
  id: number;
  email_id: number;
  from_addr: string;
  body: string;
  sentiment: string | null;
  sentiment_reason: string | null;
  received_at: string | null;
  company_name?: string | null;
  contact_name?: string | null;
  subject?: string | null;
};

export type TrackerRow = {
  email_id: number;
  company_id: number;
  company_name: string | null;
  contact_name: string | null;
  contact_email: string;
  contact_confidence: string | null;
  job_title: string | null;
  job_id: number | null;
  match_score: number | null;
  kind: string;
  status: string;
  sent_at: string | null;
  followup_sent: boolean;
  reply_sentiment: string | null;
  reply_count: number;
};

export type Quota = {
  daily_cap: number;
  sent_today: number;
  remaining_today: number;
  send_window: [number, number];
  in_window: boolean;
  gmail: { configured: boolean; authorized: boolean; hint: string };
};

export type Overview = {
  jobs: { jobs: number; embedded: number; scored: number; high_match: number };
  funnel: Record<string, number>;
  quota: Quota;
  by_source: Record<string, number>;
  new_this_week: number;
  companies: number;
  contacts: { total: number; verified: number; by_confidence?: Record<string, number>; by_affiliation?: Record<string, number> };
  top_matches: Job[];
  recent_replies: Reply[];
};

export type Health = {
  ok: boolean;
  llm: { ok: boolean; model: string; model_present: boolean; embed_present: boolean; error?: string; hint?: string };
  gmail: { configured: boolean; authorized: boolean; hint: string };
  quota: Quota;
  hunter: { configured: boolean; lookups_left: number };
  github_token: boolean;
  profile: { exists: boolean; path: string };
  counts: { jobs: number; embedded: number; scored: number; high_match: number };
  scheduler: {
    running: boolean;
    jobs: { id: string; name: string; next_run: string | null }[];
    last_runs: Record<string, { at: string; result: unknown; error: string | null }>;
  };
  /** Absent on older backends, so every read of it is optional. */
  access?: { public: boolean; read_only: boolean; operator_key_set: boolean };
  /** Which database build the API is serving. Newer backends only; tolerate absence. */
  snapshot?: {
    built_at?: string | null;
    git_sha?: string | null;
    schema_ok?: boolean;
    lists?: Record<string, number>;
  } | null;
  /** Who approves: outreach.review_mode (review issue 12). Newer backends only. */
  review_mode?: { mode: "manual" | "auto"; label: string; detail: string } | { error: string } | null;
  /** When the data last moved (api.freshness, review issue 11). Newer backends only. */
  freshness?: {
    last_scrape: string | null; last_audit: string | null; last_data: string | null;
    hours: { scrape: number | null; audit: number | null }; stale: boolean; threshold_hours: number;
  } | { error: string } | null;
};

/** GET /api/audit — the hourly scrape audit (jobhunter/audit.py) and its 48-hour history.
 *  Every block is optional: an older backend, or an audit that has not run yet. */
export type ChannelRow = {
  hour: { ok?: number | null; fail?: number | null; cooldowns?: number | null; fail_rate?: number | null };
  day: { ok?: number | null; fail?: number | null; cooldowns?: number | null; fail_rate?: number | null };
  last_ok_at?: string | null;
  last_fail_at?: string | null;
  last_error?: string | null;
};
export type AuditFill = {
  companies: number;
  avg_completeness: number;
  counts: Record<string, number>;
  rates: Record<string, number>;
};
export type AuditReport = {
  at: string;
  status: "ok" | "alert";
  alerts: string[];
  fill: AuditFill;
  delta_hour?: Record<string, number> | null;
  delta_day?: Record<string, number> | null;
  labels?: { affiliation?: Record<string, number>; address?: Record<string, number>; email_kind?: Record<string, number> };
  last_hour: {
    companies_added: number; contacts_added: number; roles_added: number; contacts_relabelled?: number;
    fields_written: number; companies_completed?: number; writes_by_field?: Record<string, number>;
  };
  rejects: { total: number; by_reason: Record<string, number>; by_channel: Record<string, number> };
  rejects_24h?: number;
  sample?: { checked: number; passed: number; failed: { id: number; company_id: number | null; field: string; value: string; why: string; channel: string | null }[] };
  channels: {
    research?: Record<string, ChannelRow>;
    openrouter?: { ok: number; fail: number; fail_rate?: number | null; daily_ceiling_hit?: boolean; last_ok_at?: string | null; last_fail_at?: string | null; last_error?: string | null };
    github_budget?: { limit?: number | null; remaining?: number | null; resets?: string | null; error?: string };
    tools?: Record<string, { status: string; detail: string }>;
    exa_mcp_cooldowns_hour?: number;
  };
  tick?: { ran_last_hour: boolean; last: { at?: string | null; finished?: string | null } | null };
  referrals?: AuditReferrals;
};
/** The referrals block of the hourly audit (jobhunter/referrals.py audit_block). */
export type AuditReferrals = {
  error?: string;
  ready_added?: number;
  ready_added_with_email?: number;
  addresses_found?: { by_pattern: number; by_source: Record<string, number> };
  companies_gained_email?: number | null;
  companies_lost_email?: number | null;
  companies_with_email?: number;
  companies_became_complete?: number;
  people_runs?: { companies: number; linkedin_down: string | null };
  /** 2026-10-14: ready referrers added this hour by channel (linkedin | github | team | talks | web) */
  ready_by_channel?: Record<string, number>;
  linkedin_added?: number;
  emails_found?: number;
  companies_reached_target?: number;
  /** the referral job (com.zonuly.referrals) this hour */
  job?: { cycles: number; companies: number; added_ready: number; emails_found: number; reached_target: number; stopped: string | null };
  reverify?: { confirmed: number; downgraded: number; inconclusive: number; affiliation_rejects: number };
  revalidate?: { checked: number; passed: number; newly_failed: number; recovered: number };
};
/** GET /api/companies/filling — companies not yet complete, with what each is missing. */
export type FillingRow = {
  id: number; name: string; website: string | null; description: string | null;
  city: string | null; region: string | null; list_key: string | null; list_rank: number | null;
  priority_score: number | null; missing: string[]; recheck_failed: Record<string, string>;
  ready_referrers: number; ready_with_email: number; hiring_status: string | null;
};
export type FillingPayload = { companies: FillingRow[]; total: number; missing_counts: Record<string, number> };
/** /api/companies/held — every company row the app does not track, with why (2026-12-07) */
export type HeldRow = {
  id: number; name: string; website: string | null; description: string | null; city: string | null;
  region: string | null; kind: string; reason: string; merged_into: number | null;
};
export type HeldPayload = { companies: HeldRow[]; total: number; kind_counts: Record<string, number>;
  kind_labels: Record<string, string> };
export type AuditPayload = {
  last: AuditReport | null;
  history: { at: string; status: string; alerts: string[]; fill: AuditFill; last_hour: AuditReport["last_hour"]; rejects: { total: number } }[];
  agent?: { label: string; every_minutes: number };
  /** live, from jobhunter/metrics.py — the same numbers the Dashboard and Leads show */
  // review issue 9: every number from jobhunter/metrics.py, named the same on every page
  addresses?: { people_with_address: number; companies_with_address: number; people_total: number;
    ready_referrers?: number; companies_complete?: number; companies_tracked?: number };
};

/** GET /api/outreach/pipeline — the send pipeline end to end, counts first. On the
 *  public instance `recent` is empty: the counts are public, the people are not. */
export type OutreachPipeline = {
  stages: Partial<Record<"drafted" | "in_review" | "approved" | "rejected" | "sent" | "failed" | "bounced" | "replied", number>>;
  sentiment: Partial<Record<"positive" | "neutral" | "negative" | "closed", number>>;
  meetings?: number;
  today?: { cap?: number; used?: number; guessed_cap?: number | null; guessed_used?: number | null };
  send_mode: string;
  gmail?: { connected: boolean; method: string | null; last_poll_at: string | null; last_poll_error: string | null };
  n8n?: { configured: boolean };
  recent?: {
    email_id: number; company_name: string | null; contact_name: string | null; status: string;
    sent_at: string | null; reply_sentiment: string | null; reply_at: string | null;
  }[];
};

export type GmailStep = {
  id: "address" | "twostep" | "password" | "verify" | "project" | "consent" | "client" | "authorize" | "mode";
  done: boolean;
  label: string;
  problem?: string | null;
};

/** GET /api/gmail/status — the whole Settings → Email setup flow. */
export type GmailSetup = {
  /** app_password: SMTP/IMAP with a Gmail app password; oauth: the Gmail API client. */
  auth: "app_password" | "oauth";
  configured: boolean;
  authorized: boolean;
  /** outreach.user_name / user_email from config.yaml — what the mail says it is from */
  display_name: string | null;
  address_configured: string | null;
  password_present?: boolean;
  credentials_file?: string;
  token_file?: string;
  client_present?: boolean;
  client_problem?: string | null;
  client_id_hint?: string | null;
  token_present?: boolean;
  token_stale?: boolean;
  /** the address Google actually accepted, once it has */
  address: string | null;
  reply_to: string | null;
  send_mode: "dryrun" | "gmail";
  calendar_enabled: boolean;
  steps: GmailStep[];
  next_step: GmailStep["id"] | null;
  quota: Quota;
};

/* Communities — the public Slack/Discord directories (jobhunter/communities.py). Messages inside
   a workspace are private, so `join_url` is where a human takes over; `joined` is set by hand. */
export type Community = {
  id: number;
  name: string;
  key: string;
  platform: string | null;
  topic: string | null;
  members: number | null;
  has_jobs: boolean;
  joined: boolean;
  score: number;
  why: string | null;
  description: string | null;
  url: string | null;
  join_url: string | null;
  source: string | null;
  evidence: string | null;
  first_seen: string;
  last_seen: string;
};

export type CommunityPayload = {
  rows: Community[];
  matched: number;
  stats: {
    total: number;
    with_jobs: number;
    joined: number;
    slack: number;
    discord: number;
    with_join_link: number;
    under_5k: number;
    topics: number;
  };
  platforms: string[];
  all_topics: string[];
};

/* ---------------------------------------------------------------- P8: Today, Scrapers, Funnel,
   Opportunities, Apply (master brief 2026-12). Every field the backend may not send yet is
   optional, so an older API renders as "not reported" rather than breaking the page. */

export type Verdict = "green" | "amber" | "red" | "grey";

/** One row of scrape_run (runs.track_run): a scraper, a tick step, an export. */
export type ScrapeRun = {
  id: number;
  source: string;
  kind: string;
  status: string;
  tick_id: number | null;
  started_at: string | null;
  finished_at: string | null;
  duration_s: number | null;
  fetched: number;
  new_items: number;
  updated_items: number;
  admitted_companies: number;
  unique_admitted_companies: number;
  errors: number;
  error_sample: string | string[] | null;
  detail: Record<string, unknown> | null;
};
export type RunsPayload = { since: string; runs: ScrapeRun[] };

/** Something health.py found wrong, worst first, with what to do about it. */
export type Broken = { what: string; status: Verdict; why?: string | null; title?: string | null; fix?: string | null };
export type PipelineCheck = { key: string; status: Verdict; title: string; fix: string | null };

/** GET /api/sources/health — one verdict per source (health.py) and its 14-day series. */
export type SourceHealth = {
  source: string;
  kind: string;
  status: Verdict;
  reasons: string[];
  fix: string | null;
  expected_every_h?: number | null;
  new_24h?: number | null;
  avg_new_per_day?: number | null;
  error_rate?: number | null;
  last_started_at?: string | null;
  last_status?: string | null;
  runs_7d?: number | null;
  errors_7d?: number | null;
  new_items_7d?: number | null;
  avg_duration_s?: number | null;
  unique_companies_7d?: number | null;
  new_items_14d?: { day: string; new: number }[];
};
export type SourcesHealth = {
  at: string;
  overall: Verdict;
  counts: Record<Verdict, number>;
  broken: Broken[];
  sources: SourceHealth[];
  pipeline?: PipelineCheck[];
};

/** GET /api/funnel — nested company counts, each step with its drop from the one before. */
export type FunnelStep = { key: string; label: string; count: number; provisional: string | null; drop_pct: number | null };
export type FunnelPayload = { steps: FunnelStep[] };

export type Eligibility = "india_explicit" | "worldwide" | "timezone_band" | "unknown" | "region_locked" | "visa_route";
export type ApplyStatus =
  | "suggested" | "applied" | "skipped" | "not_eligible" | "referral_requested"
  | "replied" | "interview" | "offer" | "rejected" | "closed";

/** One role on the Apply page (today10.card). */
export type ApplyCard = {
  id: number;
  job_id: number | null;
  company_id: number | null;
  status: ApplyStatus | string;
  rank: number | null;
  day: string | null;
  company: string | null;
  role: string | null;
  location: string | null;
  /** already formatted by the API: "$60k–$90k" or "not stated" */
  pay: string;
  pay_min_usd: number | null;
  pay_max_usd: number | null;
  pay_source: "posted" | "inferred" | null;
  upside: boolean;
  eligibility: Eligibility | string;
  eligibility_why: string | null;
  posted_at: string | null;
  posted_days: number | null;
  reason: string | null;
  apply_url: string | null;
  /** the HTTP status of the last link check; 0 = could not be checked */
  apply_url_status: number | null;
  closed: boolean;
  suggested_at: string | null;
  applied_at: string | null;
  people_queued_at: string | null;
  people_done_at: string | null;
  notes: string | null;
};
export type ApplyPayload = { today: string; cards: ApplyCard[]; counts: Partial<Record<ApplyStatus, number>> };

export type BounceRate = { reported: number; bounced: number; rate: number | null; level?: "ok" | "amber" | "red" | null };

/** GET /api/today — the Today page in one call. */
export type TodayPayload = {
  at: string;
  overall: Verdict;
  broken: Broken[];
  source_counts: Record<Verdict, number>;
  new_companies_24h: number;
  roles?: { open: number; closed: number; new_today: number };
  today10?: { cards: ApplyCard[]; counts: Partial<Record<ApplyStatus, number>> };
  bounce_rate?: { verified?: BounceRate; found?: BounceRate } & Record<string, BounceRate | undefined>;
  /** the batch the bounce rate is for: the newest CSV with imported n8n results ("CSV7"), or null */
  bounce_batch?: string | null;
  bounce_rate_all?: { verified?: BounceRate; found?: BounceRate } & Record<string, BounceRate | undefined>;
  new_high_pay_companies?: { id: number; name: string; best_pay_lpa: number | null; best_pay_usd: number | null; first_seen_source: string | null; first_seen_at: string | null }[];
  apply_list?: PipelineCheck | null;
  csv_today?: ScrapeRun | null;
  csv_latest?: ScrapeRun | null;
  metrics?: Record<string, number>;
  pipeline?: PipelineCheck[];
};

/** GET /api/opportunities — companies by the pay-first company_score (P7). */
export type ScoreParts = {
  P: number | null; kP: number | null;
  C: number | null; kC: number | null;
  R: number | null; kR: number | null;
  G: number | null; F: number | null;
};
export type Opportunity = {
  id: number;
  name: string;
  website: string | null;
  score: number | null;
  parts: ScoreParts;
  why: {
    pay?: { usd: number | null; k: number; upside: boolean; job_id: number | null } | string;
    conversion?: Record<string, unknown>;
    remote?: { label: string; why: string };
    gate?: string;
    [k: string]: unknown;
  };
  tags: string[];
  not_employer: string | null;
  best_role: {
    id: number;
    title: string;
    url: string | null;
    location: string | null;
    pay_min_usd: number | null;
    pay_max_usd: number | null;
    pay_source: "posted" | "inferred" | null;
    remote_policy: string | null;
    remote_policy_why: string | null;
    apply_score: number | null;
  } | null;
};
export type OpportunitiesPayload = { version: string; companies: Opportunity[] };

export type Task = {
  id: string;
  name: string;
  status: "running" | "done" | "error";
  started: string;
  finished?: string;
  result?: unknown;
  error?: string;
};

/* ---------------------------------------------------------------- fetch */

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/* A hosted backend that scales to zero (Catalyst AppSail) answers its first request after
   a quiet spell with a gateway error, and a cold start (unpacking the snapshot, loading
   the app) can take 20 s or more. Reads against a remote API are therefore retried for
   about half a minute before the page says it cannot reach it; writes are never retried,
   and a request the page has already abandoned is not either. The steps stay short: with
   a doubling backoff a backend that woke at 7 s was not asked again until 14 s, and the
   visitor watched a spinner for the difference. */
const WAKE_RETRIES_MS = [1500, 1500, 2000, 2000, 3000, 4000, 5000, 6000, 7000];
const sleep = (ms: number, signal?: AbortSignal | null) =>
  new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => { clearTimeout(t); reject(new DOMException("Aborted", "AbortError")); }, { once: true });
  });

const REMOTE = !API_BASE.includes("127.0.0.1") && !API_BASE.includes("localhost");

async function fetchWaking(url: string, init: RequestInit): Promise<Response> {
  const local = API_BASE.includes("127.0.0.1") || API_BASE.includes("localhost");
  const retry = !local && (init.method ?? "GET").toUpperCase() === "GET";
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch(url, init);
      if (retry && attempt < WAKE_RETRIES_MS.length && [502, 503, 504].includes(res.status)) {
        await sleep(WAKE_RETRIES_MS[attempt], init.signal);
        continue;
      }
      return res;
    } catch (e) {
      if (init.signal?.aborted || !retry || attempt >= WAKE_RETRIES_MS.length) throw e;
      await sleep(WAKE_RETRIES_MS[attempt], init.signal);
    }
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetchWaking(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      // The deployed API serves a frozen snapshot marked cacheable, so its reads may come
      // from the browser or the CDN; a local API moves under the scheduler and never does.
      cache: REMOTE && (init?.method ?? "GET").toUpperCase() === "GET" ? "default" : "no-store",
    });
  } catch (e) {
    if (init?.signal?.aborted) throw e;
    // Name the base it tried. On a deployed page, a local base means the build had no
    // NEXT_PUBLIC_API_BASE — the page is asking the viewer's own laptop for the API.
    const local = API_BASE.includes("127.0.0.1") || API_BASE.includes("localhost");
    const here = typeof window !== "undefined" ? window.location.hostname : "";
    const deployed = here !== "" && !/^(localhost|127\.0\.0\.1)$/.test(here);
    throw new ApiError(
      local && deployed
        ? `This deployed page is looking for the API at ${API_BASE} — on your own machine. ` +
          "Set NEXT_PUBLIC_API_BASE to the deployed API's URL in the hosting project's environment and redeploy (it is baked in at build time)."
        : local
          ? `Can't reach the API at ${API_BASE}. Start it with \`python scripts/run.py serve\`.`
          : `Can't reach the API at ${API_BASE} after half a minute of tries. It may still be waking up — reload in a minute. ` +
            `If it keeps failing, it is down or refuses this page's origin (` +
            `${typeof window !== "undefined" ? window.location.origin : "this origin"}; set ZONULY_CORS_ORIGINS on the API).`,
      0,
    );
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail ?? detail;
    } catch {
      /* response wasn't JSON */
    }
    // The session ended (or never began) while a page was open: send the visitor to sign in
    // rather than leave them on a page of errors. Not for the sign-in calls themselves.
    // The problem box handles its own 401: it keeps the report and offers to sign in (components/problem-box.tsx).
    if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/api/auth/")
        && path !== "/api/reports" && window.location.pathname !== "/login") {
      window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`);
    }
    throw new ApiError(String(detail), res.status);
  }
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}

export const api = {
  get: <T,>(path: string) => request<T>(path),
  post: <T,>(path: string, body?: unknown) =>
    request<T>(path, { method: "POST", body: body ? JSON.stringify(body) : undefined }),
  patch: <T,>(path: string, body: unknown) =>
    request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  put: <T,>(path: string, body: unknown) =>
    request<T>(path, { method: "PUT", body: JSON.stringify(body) }),
  del: <T,>(path: string) => request<T>(path, { method: "DELETE" }),
};

/* ---------------------------------------------------------------- hooks */

type Slot<T> = { key: string | null; data: T | null; error: string | null; status: number | null };

/** GET a path and keep it fresh.
 *
 *  Two things this used to get wrong. A slow response for an old path could land after
 *  a fast one for the new path and overwrite it — the table showed the previous filter's
 *  rows under the new filter's heading. And it set loading state synchronously inside an
 *  effect, which React 19 flags as a cascading render. Now every request is numbered and
 *  aborted when superseded, only the latest may write, and "loading" is derived: the
 *  page is loading whenever the result it holds is not for the request it last made. */
/* The last answer per path, kept for the life of the tab. A page opened a second time
   shows it at once and refreshes quietly behind it, instead of a spinner on every visit. */
const lastAnswer = new Map<string, unknown>();

/** Load paths into the tab's memory one after another, skipping any already there, so the
 *  pages a visitor opens next render at once. Failures are dropped: the page asks again. */
export async function prefetch(paths: string[]): Promise<void> {
  for (const p of paths) {
    if (lastAnswer.has(p)) continue;
    try {
      lastAnswer.set(p, await request<unknown>(p));
    } catch {
      /* the page itself will retry and say so */
    }
  }
}

export function useApi<T>(path: string | null, deps: unknown[] = []) {
  const key = path === null ? null : [path, ...deps.map(String)].join("\u0000");
  const [slot, setSlot] = useState<Slot<T>>({ key: null, data: null, error: null, status: null });
  const [refreshing, setRefreshing] = useState(false);
  const seq = useRef(0);
  const inflight = useRef<AbortController | null>(null);

  const run = useCallback((p: string, k: string): Promise<void> => {
    inflight.current?.abort();
    const ctrl = new AbortController();
    inflight.current = ctrl;
    const id = ++seq.current;
    return request<T>(p, { signal: ctrl.signal })
      .then(
        (data) => {
          lastAnswer.set(p, data);
          if (id === seq.current) setSlot({ key: k, data, error: null, status: 200 });
        },
        (e: unknown) => {
          // A superseded or unmounted request says nothing about the current one.
          if (id !== seq.current || ctrl.signal.aborted) return;
          setSlot((prev) => ({
            key: k,
            data: prev.data,
            error: e instanceof Error ? e.message : String(e),
            status: e instanceof ApiError ? e.status : 0,
          }));
        },
      )
      .finally(() => {
        if (id === seq.current) setRefreshing(false);
      });
  }, []);

  useEffect(() => {
    if (path === null || key === null) return;
    void run(path, key);
    return () => inflight.current?.abort();
  }, [path, key, run]);

  const reload = useCallback(() => {
    if (path === null || key === null) return Promise.resolve();
    setRefreshing(true);
    return run(path, key);
  }, [path, key, run]);

  const remembered = path !== null && slot.key !== key && lastAnswer.has(path) ? (lastAnswer.get(path) as T) : undefined;
  const data = remembered !== undefined ? remembered : slot.data;
  const loading = key !== null && ((slot.key !== key && remembered === undefined) || refreshing);
  return { data, error: slot.key === key ? slot.error : null, status: slot.status, loading, reload };
}

/**
 * Poll a background task until it settles. Scrapes and LLM passes take minutes,
 * so the UI dispatches and watches rather than holding a request open.
 */
export function useTaskWatcher() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const watching = useRef(new Set<string>());

  const watch = useCallback((taskId: string, onDone?: (task: Task) => void) => {
    if (watching.current.has(taskId)) return;
    watching.current.add(taskId);

    const tick = async () => {
      try {
        const task = await api.get<Task>(`/api/tasks/${taskId}`);
        setTasks((prev) => [task, ...prev.filter((t) => t.id !== task.id)].slice(0, 8));
        if (task.status === "running") {
          setTimeout(tick, 2000);
        } else {
          watching.current.delete(taskId);
          onDone?.(task);
        }
      } catch {
        watching.current.delete(taskId);
      }
    };
    void tick();
  }, []);

  const dismiss = useCallback((id: string) => {
    setTasks((prev) => prev.filter((t) => t.id !== id));
  }, []);

  return { tasks, watch, dismiss };
}
