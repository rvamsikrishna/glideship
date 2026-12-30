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

/** Rules for the nightly review's settings, and wording for what it did. */
import type { NightlyReviewSettings, NightlyRun } from '@/types/codeReview'
import { plural } from '@/utils/format'

/** Same bound as NightlyReviewSettings in backend/app/schemas/code_review.py. */
export const NIGHTLY_MAX_PARTS = 10

export function partsOk(parts: number): boolean {
  return Number.isInteger(parts) && parts >= 1 && parts <= NIGHTLY_MAX_PARTS
}

/** Whether the settings can be saved: switched off, or with someone to tell. */
export function nightlyOk(nightly: NightlyReviewSettings): boolean {
  if (!nightly.startTime || !nightly.notifyTime || !partsOk(nightly.parts)) return false
  return !nightly.enabled || nightly.recipientIds.length > 0
}

/** "Read 12 files of api in app/core and found 2 problems". */
export function runText(run: NightlyRun): string {
  if (run.status === 'running') return `Reading ${run.repo_name} now`
  if (run.status === 'failed') return `Couldn't read ${run.repo_name}${run.error ? `: ${run.error}` : ''}`
  if (!run.file_count) return `Found no code to read in ${run.repo_name}`
  const found = run.found_count ? `found ${plural(run.found_count, 'problem')}` : 'found no problems'
  return `Read ${plural(run.file_count, 'file')} of ${run.repo_name} in ${run.area} and ${found}`
}
