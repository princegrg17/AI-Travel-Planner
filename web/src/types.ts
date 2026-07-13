/**
 * The shapes the planner serves. These mirror `planner/models.py` — the Python side is the
 * source of truth, and anything here that drifts from it is a bug waiting to be shipped.
 *
 * Note what a `Run` carries besides the days: the review, its checks, the coverage gaps, and
 * what it cost. The product is a *checked, grounded* itinerary — a UI that renders only the
 * itinerary has rendered the easy half.
 */

export type TimeOfDay = 'morning' | 'afternoon' | 'evening'
export type Priority = 'must_do' | 'nice_to_have'
export type CrowdLevel = 'low' | 'medium' | 'high'

export interface Finding {
  city: string
  name: string
  kind: string
  priority: Priority
  crowd_level: CrowdLevel
  est_cost_inr: string
  lat: number | null
  lon: number | null
  why_it_fits: string
  /** The Wikivoyage page. Required, always — it is the anti-hallucination gate. */
  source: string
}

export interface Block {
  time_of_day: TimeOfDay
  finding: Finding
  travel_minutes: number
  note: string | null
}

export interface Transit {
  origin: string
  dest: string
  mode: 'train' | 'overnight_train' | 'bus' | 'flight' | 'taxi'
  duration_minutes: number
  cost_inr: string
  overnight: boolean
  note: string | null
}

export interface DayPlan {
  day: number
  city: string
  lodging_area: string
  blocks: Block[]
  intercity_transit: Transit | null
}

export interface Swap {
  drop: string
  add: string
  saves_inr: string
  rationale: string
}

export interface BudgetPlan {
  stay: string
  transport: string
  food: string
  activities: string
  total: string
  over_budget: boolean
  swaps: Swap[]
  missing_prices: string[]
  excludes: string[]
}

export interface Check {
  name: string
  passed: boolean
  evidence: string
}

export interface ReviewResult {
  passed: boolean
  checks: Check[]
  revision_instructions: string | null
  judgment_checks_ran: boolean
}

export interface TripConstraints {
  region: string | null
  duration_days: number | null
  cities: string[]
  budget_inr: string | null
  currency_note: string | null
  traveler_type: 'resident' | 'foreigner'
  preferences: string[]
  avoidances: string[]
  unstated: string[]
}

export interface Itinerary {
  constraints: TripConstraints
  days: DayPlan[]
  budget: BudgetPlan
  summary: string
  caveats: string[]
}

export interface Attempt {
  n: number
  reran: string[]
  passed: boolean
  failed: string[]
  seconds: number
  cost_usd: number
}

export interface Run {
  id: string
  request: string
  created_at: string
  passed: boolean
  revisions: number
  cost_usd: number
  seconds: number
  /** What the corpus could not deliver of what they asked for. NOT a failed check. */
  gaps: string[]
  itinerary: Itinerary
  review: ReviewResult
  attempts: Attempt[]
  replay: boolean
}

export interface RunSummary {
  id: string
  request: string
  created_at: string
  passed: boolean
  days: number
  cities: string[]
  total_inr: string
  cost_usd: number
  seconds: number
}

export interface Health {
  ok: boolean
  live_available: boolean
  models: { author: string; worker: string; critic: string }
  places: number
  listings: number
}

/** One stage of the pipeline, as it happens. */
export interface ProgressEvent {
  type: 'progress'
  stage: string
  [key: string]: unknown
}
