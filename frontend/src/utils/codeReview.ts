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

/** Wording for code review: where a pull request stands, and how long things took. */
import type { CodeReviewRepoStatus } from '@/types'
import type { ReviewCounts, ReviewTrend, RiskLevel } from '@/types/codeReview'
import { plural } from '@/utils/format'

/** Merged, approved where the repository asks for it, and no important problem left open. */
export function isReviewDone(repo: CodeReviewRepoStatus): boolean {
  return repo.pr_state === 'merged' && !lacksApproval(repo) && repo.open_problems === 0
}

/** Merged, but without the approval that lets the BUD move on. */
export function lacksApproval(repo: CodeReviewRepoStatus): boolean {
  return repo.pr_state === 'merged' && repo.approval_required && !repo.approved
}

export function aiReviewText(repo: CodeReviewRepoStatus): string {
  switch (repo.ai_review) {
    case 'running': return 'AI review in progress'
    case 'failed': return `AI review failed${repo.ai_error ? `: ${repo.ai_error}` : ''}`
    case 'completed':
      return repo.ai_findings ? `AI review found ${plural(repo.ai_findings, 'problem')}` : 'AI review found no problems'
    case 'superseded': return 'AI review will run again'
    default: return ''
  }
}

/** Who has to approve, and whether they did. Empty when the repository has no reviewers. */
export function reviewerText(repo: CodeReviewRepoStatus): string {
  const text = waitingText(repo)
  if (repo.approvals_needed < 2 || repo.approved) return text
  return [`${repo.approvals_given} of ${repo.approvals_needed} approvals`, text].filter(Boolean).join(' · ')
}

function waitingText(repo: CodeReviewRepoStatus): string {
  if (repo.approved) return repo.approved_by ? `Approved by ${repo.approved_by}` : 'Approved'
  if (repo.reviewer_name) {
    const name = `${repo.reviewer_name}${repo.reviewer_slot ? ` (${repo.reviewer_slot})` : ''}`
    return repo.changes_requested ? `${name} asked for changes` : `Waiting for approval from ${name}`
  }
  if (repo.no_reviewer_reason) return `No reviewer could be asked: ${repo.no_reviewer_reason}`
  if (!repo.approval_required) return ''
  return repo.pr_state === 'open' ? 'A reviewer is asked once the AI review finishes' : 'Needs approval'
}

/** "40 min", "5 h", "3 days"; a dash when there is nothing to measure. */
export function formatHours(hours: number | null): string {
  if (hours === null) return '–'
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min`
  if (hours < 48) return `${Math.round(hours)} h`
  return `${Math.round(hours / 24)} days`
}

/** Time between two moments, or null while either is missing. */
export function hoursBetween(from: string | null, to: string | null): number | null {
  if (!from || !to) return null
  return Math.max(0, new Date(to).getTime() - new Date(from).getTime()) / 3_600_000
}

export function formatPercent(value: number | null): string {
  return value === null ? '–' : `${Math.round(value)}%`
}

/** "data_loss" → "Data loss". */
export function categoryLabel(category: string): string {
  const words = category.replace(/_/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/** "3 from AI, 1 from people · 2 fixed, 1 turned down, 1 open". */
export function findingsText(counts: ReviewCounts): string {
  if (counts.ai + counts.human === 0) return 'No problems raised'
  const outcomes = [
    counts.fixed && `${counts.fixed} fixed`,
    counts.dismissed && `${counts.dismissed} turned down`,
    counts.open && `${counts.open} open`,
  ].filter(Boolean)
  return `${counts.ai} from AI, ${counts.human} from people · ${outcomes.join(', ')}`
}

export const TREND: Record<ReviewTrend, { label: string; color: string }> = {
  improving: { label: 'Improving', color: 'success' },
  steady: { label: 'Steady', color: 'info' },
  slipping: { label: 'Slipping', color: 'warning' },
  not_enough_data: { label: 'Not enough data yet', color: 'on-surface-variant' },
}

export const RISK: Record<RiskLevel, { label: string; color: string }> = {
  low: { label: 'Low risk', color: 'success' },
  medium: { label: 'Medium risk', color: 'info' },
  high: { label: 'High risk', color: 'warning' },
}

/** Same bounds as Reason in backend/app/schemas/code_review.py. */
export const REASON_MIN = 10
export const REASON_MAX = 1000

/** "app/refunds.py:12", or only the file when no line is known. */
export function codePlace(problem: { file: string; line: number | null }): string {
  return problem.line ? `${problem.file}:${problem.line}` : problem.file
}
