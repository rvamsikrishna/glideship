// Copyright 2025-2026 Arun Rajkumar
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/** Mirrors backend/app/schemas/code_review.py. */

export type ReviewDepth = 'quick' | 'standard' | 'deep'

export interface NightlyReviewSettings {
  enabled: boolean
  /** "HH:MM" on the org's own clock. */
  startTime: string
  notifyTime: string
  recipientIds: string[]
  /** Empty for every repository. */
  repoIds: string[]
  /** How many parts of the code are read each night. */
  parts: number
}

export interface CodeReviewSettings {
  /** Open pull requests plus BUDs in development at which someone counts as busy. */
  busyLimit: number
  depth: ReviewDepth
  nightly: NightlyReviewSettings
}

export interface RepoReviewers {
  primaryReviewerId: string | null
  secondaryReviewerId: string | null
  /** High-risk pull requests need two approvals. */
  secondApproval: boolean
  /** Files, folders or "*" patterns that always count as high risk. */
  riskPaths: string[]
}

export type RiskLevel = 'low' | 'medium' | 'high'

/** An important AI finding that holds its BUD in code review. */
export interface OpenProblem {
  id: string
  pr_number: number
  pr_url: string
  repo_name: string
  file: string
  line: number | null
  title: string
  body: string
  /** Resolved on GitHub, but nobody said why. */
  closed_without_reason: boolean
}

export interface NightlyProblem {
  id: string
  repo_name: string
  file: string
  line: number | null
  url: string | null
  category: string
  title: string
  body: string
  created_at: string
}

export interface NightlyRun {
  night: string
  repo_name: string
  area: string
  file_count: number
  status: string
  found_count: number
  error: string | null
}

export interface NightlyReview {
  can_decide: boolean
  problems: NightlyProblem[]
  last_runs: NightlyRun[]
}

export interface ReviewerOption {
  id: string
  name: string
  hasGithub: boolean
}

export interface ReviewCounts {
  ai: number
  human: number
  important: number
  fixed: number
  dismissed: number
  open: number
}

export interface PullRequestReview {
  pr_number: number
  pr_url: string
  pr_title: string
  repo_name: string
  pr_state: string
  risk_level: RiskLevel | null
  author_name: string
  opened_at: string
  ai_rounds: number
  ai_status: string | null
  ai_finished_at: string | null
  reviewer_name: string | null
  reviewer_slot: string | null
  assignment_reason: string | null
  requested_at: string | null
  first_response_at: string | null
  approved_at: string | null
  merged_at: string | null
  findings: ReviewCounts
}

export interface CategoryCount {
  category: string
  count: number
}

export interface TeamReviewOverview {
  days: number
  pull_requests: number
  ai_reviews: number
  ai_findings: number
  human_findings: number
  ai_fixed_pct: number | null
  median_first_response_hours: number | null
  median_approval_hours: number | null
  missed_bugs: number
  top_categories: CategoryCount[]
}

export interface ReviewPeriod {
  label: string
  pull_requests: number
  important_per_pr: number | null
  first_try_pct: number | null
  reviews: number
  median_first_response_hours: number | null
  problems_caught: number
  bugs_missed: number
}

export type ReviewTrend = 'improving' | 'steady' | 'slipping' | 'not_enough_data'

export interface PersonReviewProgress {
  user_id: string
  name: string
  periods: ReviewPeriod[]
  authoring_trend: ReviewTrend
  reviewing_trend: ReviewTrend
  recurring: CategoryCount[]
  focus: string | null
}

export interface ReviewPerson {
  user_id: string
  name: string
  is_self: boolean
}

export interface ReviewMiss {
  id: string
  bug_id: string
  bug_number: number
  bug_title: string
  pr_number: number
  pr_url: string
  repo_name: string
  category: string
  explanation: string
  status: string
  created_at: string
}
