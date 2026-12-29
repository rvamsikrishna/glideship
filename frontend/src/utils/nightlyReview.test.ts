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
import type { NightlyReviewSettings, NightlyRun } from '@/types/codeReview'
import { nightlyOk, runText } from './nightlyReview'

describe('nightlyOk', () => {
  const on: NightlyReviewSettings = {
    enabled: true, startTime: '02:00', notifyTime: '09:00', recipientIds: ['a'], repoIds: [], parts: 1,
  }

  it('needs someone to tell once it is on, both times, and a sensible number of parts', () => {
    expect(nightlyOk(on)).toBe(true)
    expect(nightlyOk({ ...on, recipientIds: [] })).toBe(false)
    expect(nightlyOk({ ...on, recipientIds: [], enabled: false })).toBe(true)
    expect(nightlyOk({ ...on, startTime: '' })).toBe(false)
    expect([0, 1.5, 11].map(parts => nightlyOk({ ...on, parts }))).toEqual([false, false, false])
  })
})

describe('runText', () => {
  const run: NightlyRun = {
    night: '2026-10-01', repo_name: 'api', area: 'app/core', file_count: 12, status: 'completed',
    found_count: 2, error: null,
  }

  it('says what was read and how it went', () => {
    expect(runText(run)).toBe('Read 12 files of api in app/core and found 2 problems')
    expect(runText({ ...run, found_count: 0 })).toBe('Read 12 files of api in app/core and found no problems')
    expect(runText({ ...run, status: 'failed', error: 'No credit' })).toBe("Couldn't read api: No credit")
    expect(runText({ ...run, file_count: 0, found_count: 0 })).toBe('Found no code to read in api')
  })
})
