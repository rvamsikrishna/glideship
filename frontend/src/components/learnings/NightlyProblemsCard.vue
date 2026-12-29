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

<!-- Older problems the nightly review found, for the people on its list to pick
     up as a bug or dismiss. Nobody else is sent any. -->
<template>
  <AppPanel v-if="visible" title="Older problems found overnight" :note="lastRun" flush>
    <AppCallout v-if="error" variant="error" class="ma-4">{{ error }}</AppCallout>
    <AppCallout v-if="taken" variant="success" class="ma-4">
      BUG-{{ taken.bug_number }} is yours. <router-link :to="`/bugs`">Open bugs</router-link>
    </AppCallout>
    <p v-if="!review?.problems.length" class="empty">Nothing is waiting for a decision.</p>
    <ul v-else class="problems">
      <li v-for="problem in review.problems" :key="problem.id" class="problem">
        <div class="problem__text">
          <div class="problem__title">{{ problem.title }}</div>
          <div class="problem__why">{{ problem.body }}</div>
          <a v-if="problem.url" :href="problem.url" target="_blank" rel="noopener">
            {{ problem.repo_name }} · {{ codePlace(problem) }}
          </a>
          <span v-else class="problem__why">{{ problem.repo_name }} · {{ codePlace(problem) }}</span>
          <span class="problem__why"> · {{ categoryLabel(problem.category) }}</span>
        </div>
        <div class="d-flex ga-2">
          <v-btn
            size="small"
            variant="outlined"
            :disabled="busy !== null"
            :loading="busy === problem.id"
            @click="pickUp(problem)"
          >
            Pick up
          </v-btn>
          <v-btn size="small" variant="text" :disabled="busy !== null" @click="ask(problem)">Dismiss</v-btn>
        </div>
      </li>
    </ul>

    <ReasonDialog
      :open="dismissing !== null"
      title="Dismiss this problem"
      :note="`Say why &quot;${dismissing?.title}&quot; doesn't need fixing. Later nights won't raise it again.`"
      confirm="Dismiss"
      :busy="busy !== null"
      :error="dialogError"
      @cancel="dismissing = null"
      @confirm="dismiss"
    />
  </AppPanel>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import AppPanel from '@/components/common/AppPanel.vue'
import ReasonDialog from '@/components/common/ReasonDialog.vue'
import { dismissNightlyProblem, fetchNightlyReview, pickUpNightlyProblem } from '@/services/codeReviewApi'
import type { NightlyProblem, NightlyReview } from '@/types/codeReview'
import { categoryLabel, codePlace } from '@/utils/codeReview'
import { extractApiError } from '@/utils/errors'
import { runText } from '@/utils/nightlyReview'

const review = ref<NightlyReview | null>(null)
const busy = ref<string | null>(null)
const error = ref('')
const dialogError = ref('')
const dismissing = ref<NightlyProblem | null>(null)
const taken = ref<{ bug_id: string; bug_number: number } | null>(null)

const visible = computed(() =>
  review.value?.can_decide && (review.value.problems.length > 0 || review.value.last_runs.length > 0))
const lastRun = computed(() => {
  const run = review.value?.last_runs[0]
  return run ? runText(run) : undefined
})

async function load(): Promise<void> {
  try {
    review.value = await fetchNightlyReview()
  } catch {
    // The rest of the Learnings page doesn't depend on this card.
  }
}

function drop(problem: NightlyProblem): void {
  if (review.value) review.value.problems = review.value.problems.filter(p => p.id !== problem.id)
}

async function pickUp(problem: NightlyProblem): Promise<void> {
  busy.value = problem.id
  error.value = ''
  try {
    taken.value = await pickUpNightlyProblem(problem.id)
    drop(problem)
  } catch (err) {
    error.value = extractApiError(err, "Couldn't pick up the problem")
    // Someone else may have decided on it in the meantime.
    void load()
  } finally {
    busy.value = null
  }
}

function ask(problem: NightlyProblem): void {
  dismissing.value = problem
  dialogError.value = ''
}

async function dismiss(reason: string): Promise<void> {
  const problem = dismissing.value
  if (!problem) return
  busy.value = problem.id
  dialogError.value = ''
  try {
    await dismissNightlyProblem(problem.id, reason)
    drop(problem)
    dismissing.value = null
  } catch (err) {
    dialogError.value = extractApiError(err, "Couldn't dismiss the problem")
  } finally {
    busy.value = null
  }
}

onMounted(load)
defineExpose({ load })
</script>

<style scoped>
.empty {
  margin: 0;
  padding: 16px 20px;
  font-size: 14px;
  color: rgb(var(--v-theme-ink-2));
}
.problems {
  list-style: none;
  margin: 0;
  padding: 0;
}
.problem {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 20px;
  border-top: 1px solid rgb(var(--v-theme-rule));
  font-size: 14px;
}
.problem__text {
  flex: 1 1 280px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.problem__title {
  font-weight: 500;
}
.problem__why {
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
.problem a {
  font-size: 13px;
  color: var(--color-accent-text);
  text-decoration: none;
}
</style>
