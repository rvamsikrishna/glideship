<!--
 * Copyright 2025-2026 Arun Rajkumar
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 -->

<!-- One person's progress as an author and as a reviewer. Only they and
     their manager can open it; the API refuses everyone else. -->
<template>
  <AppPanel v-if="people.length" title="Review progress" note="Only you and your manager can see yours">
    <template v-if="people.length > 1" #action>
      <v-select
        v-model="selected"
        :items="people.map(p => ({ title: p.is_self ? `${p.name} (you)` : p.name, value: p.user_id }))"
        label="Person"
        variant="outlined"
        density="compact"
        hide-details
        class="person"
      />
    </template>

    <AppCallout v-if="error" variant="error">{{ error }}</AppCallout>
    <template v-else-if="progress">
      <p v-if="progress.focus" class="focus">{{ progress.focus }}</p>
      <section v-for="side in SIDES" :key="side.title" class="side">
        <h3>
          {{ side.title }}
          <AppTag :color="TREND[progress[side.trend]].color">{{ TREND[progress[side.trend]].label }}</AppTag>
        </h3>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col"><span class="d-sr-only">Measure</span></th>
                <th v-for="p in progress.periods" :key="p.label" scope="col">{{ p.label }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in side.rows" :key="row.label">
                <th scope="row">{{ row.label }}</th>
                <td v-for="p in progress.periods" :key="p.label">{{ row.value(p) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <p v-if="progress.recurring.length" class="recurring">
        Reviews of this work most often find:
        {{ progress.recurring.map(c => `${categoryLabel(c.category)} (${c.count})`).join(', ') }}
      </p>
    </template>
  </AppPanel>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import AppPanel from '@/components/common/AppPanel.vue'
import AppTag from '@/components/common/AppTag.vue'
import { fetchReviewPeople, fetchReviewProgress } from '@/services/codeReviewApi'
import type { PersonReviewProgress, ReviewPeriod, ReviewPerson } from '@/types/codeReview'
import { TREND, categoryLabel, formatHours, formatPercent } from '@/utils/codeReview'
import { extractApiError } from '@/utils/errors'

interface Side {
  title: string
  trend: 'authoring_trend' | 'reviewing_trend'
  rows: { label: string; value: (p: ReviewPeriod) => string | number }[]
}
const SIDES: Side[] = [
  {
    title: 'Writing code',
    trend: 'authoring_trend',
    rows: [
      { label: 'Pull requests', value: p => p.pull_requests },
      { label: 'Important problems per pull request', value: p => p.important_per_pr?.toFixed(1) ?? '–' },
      { label: 'Approved first time', value: p => formatPercent(p.first_try_pct) },
    ],
  },
  {
    title: 'Reviewing',
    trend: 'reviewing_trend',
    rows: [
      { label: 'Reviews', value: p => p.reviews },
      { label: 'Time to first answer', value: p => formatHours(p.median_first_response_hours) },
      { label: 'Problems caught', value: p => p.problems_caught },
      { label: 'Bugs missed', value: p => p.bugs_missed },
    ],
  },
]

const people = ref<ReviewPerson[]>([])
const selected = ref<string | null>(null)
const progress = ref<PersonReviewProgress | null>(null)
const error = ref('')

async function load(): Promise<void> {
  const userId = selected.value
  if (!userId) return
  error.value = ''
  try {
    const found = await fetchReviewProgress(userId)
    if (userId === selected.value) progress.value = found
  } catch (err) {
    if (userId === selected.value) error.value = extractApiError(err, "Couldn't load the review progress")
  }
}

watch(selected, () => {
  progress.value = null
  void load()
})

onMounted(async () => {
  try {
    people.value = await fetchReviewPeople()
    selected.value = people.value[0]?.user_id ?? null
  } catch {
    // The rest of the Learnings page doesn't depend on this card.
  }
})
defineExpose({ load })
</script>

<style scoped>
.person {
  min-width: 200px;
}
.focus {
  margin: 0 0 16px;
  font-size: 14px;
}
.side + .side {
  margin-top: 20px;
}
.side h3 {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}
.scroll {
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}
th,
td {
  padding: 8px 12px 8px 0;
  text-align: left;
  border-top: 1px solid rgb(var(--v-theme-rule));
}
thead th {
  border-top: 0;
  font-size: 13px;
}
th {
  font-weight: 400;
  color: rgb(var(--v-theme-ink-2));
}
td {
  font-variant-numeric: tabular-nums;
}
.recurring {
  margin: 16px 0 0;
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
</style>
