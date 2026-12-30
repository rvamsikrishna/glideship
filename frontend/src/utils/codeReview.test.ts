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

import { describe, expect, it } from 'vitest'
import type { CodeReviewRepoStatus } from '@/types'
import {
  aiReviewText, codePlace, findingsText, formatHours, hoursBetween, isReviewDone, lacksApproval, reviewerText,
} from './codeReview'

function repo(over: Partial<CodeReviewRepoStatus>): CodeReviewRepoStatus {
  return {
    repo_id: 'r', repo_name: 'api', pr_number: 7, pr_state: 'open', pr_url: 'u', comment_count: 0,
    total_comment_count: 0, resolved_comment_count: 0, approval_required: true, approved: false,
    pull_request_id: 'p', risk_level: null, risk_reason: null, open_problems: 0, approvals_needed: 1,
    approvals_given: 0,
    approved_by: null, changes_requested: false, reviewer_name: null, reviewer_slot: null,
    reviewer_reason: null, no_reviewer_reason: null, ai_review: null, ai_findings: 0, ai_error: null, ...over,
  }
}

describe('when a repo is done with review', () => {
  it('needs the approval as well as the merge, but only where the repo has reviewers', () => {
    expect(isReviewDone(repo({ pr_state: 'merged' }))).toBe(false)
    expect(lacksApproval(repo({ pr_state: 'merged' }))).toBe(true)
    expect(isReviewDone(repo({ pr_state: 'merged', approved: true }))).toBe(true)
    expect(isReviewDone(repo({ pr_state: 'merged', approval_required: false }))).toBe(true)
    expect(isReviewDone(repo({ approved: true }))).toBe(false)
  })

  it('waits for open problems, which is not the same as a missing approval', () => {
    const merged = repo({ pr_state: 'merged', approved: true, open_problems: 1 })
    expect(isReviewDone(merged)).toBe(false)
    expect(lacksApproval(merged)).toBe(false)
  })
})

describe('reviewerText', () => {
  it('says who is being waited for and what they decided', () => {
    const asked = { reviewer_name: 'Rita', reviewer_slot: 'secondary' }
    expect(reviewerText(repo(asked))).toBe('Waiting for approval from Rita (secondary)')
    expect(reviewerText(repo({ ...asked, changes_requested: true }))).toBe('Rita (secondary) asked for changes')
    expect(reviewerText(repo({ ...asked, approved: true, approved_by: 'Rita' }))).toBe('Approved by Rita')
  })

  it('counts the approvals when two are needed', () => {
    const two = { approvals_needed: 2, reviewer_name: 'Rita and Sam' }
    expect(reviewerText(repo(two))).toBe('0 of 2 approvals · Waiting for approval from Rita and Sam')
    expect(reviewerText(repo({ ...two, approvals_given: 2, approved: true, approved_by: 'Rita and Sam' })))
      .toBe('Approved by Rita and Sam')
  })

  it('explains a missing reviewer, and stays quiet where none is needed', () => {
    expect(reviewerText(repo({ no_reviewer_reason: 'Rita is the author.' }))).toContain('Rita is the author.')
    expect(reviewerText(repo({}))).toBe('A reviewer is asked once the AI review finishes')
    expect(reviewerText(repo({ approval_required: false }))).toBe('')
  })
})

describe('wording', () => {
  it('describes the AI review', () => {
    expect(aiReviewText(repo({ ai_review: 'completed', ai_findings: 1 }))).toBe('AI review found 1 problem')
    expect(aiReviewText(repo({ ai_review: 'completed' }))).toBe('AI review found no problems')
    expect(aiReviewText(repo({ ai_review: 'failed', ai_error: 'no clone' }))).toBe('AI review failed: no clone')
    expect(aiReviewText(repo({}))).toBe('')
  })

  it('names a place in the code', () => {
    expect(codePlace({ file: 'a.py', line: 3 })).toBe('a.py:3')
    expect(codePlace({ file: 'a.py', line: null })).toBe('a.py')
  })

  it('leaves out outcomes that did not happen', () => {
    const none = { ai: 0, human: 0, important: 0, fixed: 0, dismissed: 0, open: 0 }
    expect(findingsText(none)).toBe('No problems raised')
    expect(findingsText({ ...none, ai: 3, human: 1, fixed: 3, open: 1 })).toBe('3 from AI, 1 from people · 3 fixed, 1 open')
  })

  it('shows times in the unit that reads best', () => {
    expect([null, 0, 0.5, 5.2, 72].map(formatHours)).toEqual(['–', '1 min', '30 min', '5 h', '3 days'])
    expect(hoursBetween('2026-10-01T10:00:00Z', '2026-10-01T12:00:00Z')).toBe(2)
    expect(hoursBetween('2026-10-01T10:00:00Z', null)).toBeNull()
  })
})
