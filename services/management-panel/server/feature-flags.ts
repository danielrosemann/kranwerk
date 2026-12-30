import crypto from 'crypto';

export type FlagEnvironment = 'development' | 'staging' | 'production';
export type FlagValueType = 'boolean' | 'variant';
export type FlagStatus = 'active' | 'archived';

export interface FlagRule {
  flag_key: string;
  environment: FlagEnvironment;
  enabled: boolean;
  rollout_percentage: number;
  target_org_ids: string[];
  target_project_ids: string[];
  target_user_ids: string[];
  deny_user_ids: string[];
}

export interface FlagDefinition {
  key: string;
  description: string;
  value_type: FlagValueType;
  default_value: boolean | string;
  variants?: string[] | null;
  fail_mode: 'closed' | 'open';
  status: FlagStatus;
  expires_at: string | null;
  rules: Partial<Record<FlagEnvironment, FlagRule>>;
}

export interface FlagSubject {
  userId?: string;
  orgId?: string;
  projectId?: string;
}

const SLUG = /^[a-z][a-z0-9_.-]{1,63}$/;

export function validateFlagKey(key: string): boolean {
  return SLUG.test(key);
}

export function validateRule(rule: Partial<FlagRule>): string | null {
  const pct = rule.rollout_percentage ?? 0;
  if (!Number.isInteger(pct) || pct < 0 || pct > 100) return 'rollout_percentage must be an integer 0-100';
  for (const f of ['target_org_ids', 'target_project_ids', 'target_user_ids', 'deny_user_ids'] as const) {
    const v = (rule as any)[f];
    if (v !== undefined && (!Array.isArray(v) || !v.every((x) => typeof x === 'string'))) return `${f} must be a string array`;
  }
  return null;
}

/** Deterministic bucket 0-99 for subject+flag so rollout is stable across services. */
export function rolloutBucket(flagKey: string, subjectId: string): number {
  const hash = crypto.createHash('sha256').update(`${flagKey}:${subjectId}`).digest();
  return hash.readUInt16BE(0) % 100;
}

/** Pure evaluation — unit-tested, mirrored by the Python client contract fixture. */
export function evaluateFlag(flag: FlagDefinition, env: FlagEnvironment, subject: FlagSubject): boolean | string {
  if (flag.status === 'archived') return flag.default_value;
  if (flag.expires_at && new Date(flag.expires_at).getTime() <= Date.now()) return flag.default_value;
  const rule = flag.rules[env];
  if (!rule || !rule.enabled) {
    // fail_mode decides the fallback when no rule applies: 'open' serves the
    // configured default, 'closed' serves the safe off value.
    if (flag.fail_mode === 'open') return flag.default_value;
    return flag.value_type === 'boolean' ? false : flag.default_value;
  }
  const sid = subject.projectId || subject.orgId || subject.userId;
  // Rule rows may omit the target/deny arrays (DB NULL or a minimal
  // PATCH body); treat a missing list as "no restriction".
  const deny = rule.deny_user_ids ?? [];
  const targetUsers = rule.target_user_ids ?? [];
  const targetOrgs = rule.target_org_ids ?? [];
  const targetProjects = rule.target_project_ids ?? [];
  // Variant flags must never return a boolean: targeted/rolled-in subjects
  // get a variant string, everyone else the default variant.
  const variants = (flag.variants ?? []).filter((v) => typeof v === 'string' && v.length > 0);
  const onValue = (): boolean | string => {
    if (flag.value_type !== 'variant') return true;
    return variants.find((v) => v !== flag.default_value) ?? flag.default_value;
  };
  const offValue = (): boolean | string =>
    flag.value_type === 'variant' ? flag.default_value : false;
  if (subject.userId && deny.includes(subject.userId)) return offValue();
  if (
    (subject.userId && targetUsers.includes(subject.userId)) ||
    (subject.orgId && targetOrgs.includes(subject.orgId)) ||
    (subject.projectId && targetProjects.includes(subject.projectId))
  ) return onValue();
  if (!sid) return offValue();
  const bucket = rolloutBucket(flag.key, sid);
  if (bucket >= rule.rollout_percentage) return offValue();
  if (flag.value_type === 'variant' && variants.length > 0) {
    return variants[bucket % variants.length];
  }
  return onValue();
}

/** Env-var override escape hatch: FEATURE_FLAG_<KEY>=true|false|variant. */
export function envOverride(flagKey: string): string | boolean | null {
  const raw = process.env[`FEATURE_FLAG_${flagKey.toUpperCase().replace(/[^A-Z0-9]/gi, '_')}`];
  if (raw === undefined) return null;
  const v = raw.trim().toLowerCase();
  if (v === 'true') return true;
  if (v === 'false') return false;
  return raw;
}

/** Seed registry — compiled-in defaults used before DB loads and when the panel DB is down. */
export const FLAG_REGISTRY: FlagDefinition[] = [
  {
    key: 'discord_service_v2',
    description: 'New Discord command set (v2 commands in discord-service).',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'cron_jobs',
    description: 'Cronjob manager: schedule validation, overlap/missed-run tracking.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'event_webhooks',
    description: 'Signed event webhooks: subscriptions, delivery log, retries.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'policy_check',
    description: 'Rule-based policy check: advisory allow/warn/block with reasons.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'resource_hog_guard',
    description: 'Resource-hog guard: sustained CPU/memory/disk verdicts, warn-first.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'self_healing',
    description: 'Self-healing operator: bounded restart recommendations from health checks.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'auto_rollback',
    description: 'Auto-rollback advisor: health-driven rollback recommendations for fresh deployments.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'deployment_state',
    description: 'Deployment state machine: reconciled state from API, container and health signals.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'event_recorder',
    description: 'Postmortem event recorder: correlated deployment/config/metric timeline around an incident.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'alert_management',
    description: 'Alert management: validated versioned rules, dry-run tests, grouped evaluation, noise report.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'service_discovery',
    description: 'Service discovery: manifest/compose registry, snapshot diffs, dependency graph and impact.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'slo_budget',
    description: 'SLO error-budget tracker: budget consumption, burn rate, freeze recommendation.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'flaky_tests',
    description: 'Flaky-test registry: per-test outcomes, proven-flaky detection, pinned rerun plans.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'force_push_guardian',
    description: 'Force-push guardian: push-event verdicts for protected/deployment branches.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'worker_pool',
    description: 'Worker pool: bounded job queue, per-kind concurrency limits, leases, job logs.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'debug_bundle',
    description: 'Swamp debugger: one diagnostic bundle per service from logs, events, metrics, config diff.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'transporter_deploy',
    description: 'Transporter deploy: rolling/blue-green plans, readiness gates, rollback target.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'focus_dns',
    description: 'Focus DNS: block addictive categories at night, AdGuard config rendering.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'mission_control',
    description: 'Mission Control: coding-agent registry, stuck and error-loop detection.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'meet_notes',
    description: 'Meet notes: transcript segments to action items, decisions, questions.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'load_test_results',
    description: 'Load-test result registry: k6 runs, resource peaks, baseline deviation checks.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
  {
    key: 'living_fleet',
    description: 'Living-fleet creature UX and orchestrator mood engine.',
    value_type: 'boolean',
    default_value: false,
    fail_mode: 'closed',
    status: 'active',
    expires_at: null,
    rules: {},
  },
];
