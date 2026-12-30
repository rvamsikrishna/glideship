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

<!-- Important problems the AI found that keep the BUD in code review until
     each is fixed, or closed with a reason. -->
<template>
  <section v-if="problems.length || loadError" class="mt-5" aria-label="Problems to settle">
    <div class="text-subtitle-2 font-weight-medium">Problems to settle before QA</div>
    <AppCallout v-if="loadError" variant="error" class="mt-2">{{ loadError }}</AppCallout>
    <ul class="problems">
      <li v-for="problem in problems" :key="problem.id" class="problem">
        <div class="problem__text">
          <div class="problem__title">{{ problem.title }}</div>
          <div class="problem__why">{{ problem.body }}</div>
          <a :href="problem.pr_url" target="_blank" rel="noopener">{{ problem.repo_name }} #{{ problem.pr_number }}</a>
          <span class="problem__why"> · {{ codePlace(problem) }}</span>
          <div v-if="problem.closed_without_reason" class="problem__why">
            Resolved on GitHub, but nobody said why it doesn't need a fix.
          </div>
        </div>
        <v-btn v-if="canEditBuds" size="small" variant="outlined" @click="ask(problem)">Close without a fix</v-btn>
      </li>
    </ul>

    <ReasonDialog
      :open="closing !== null"
      title="Close without a fix"
      :note="`Say why &quot;${closing?.title}&quot; doesn't need fixing. The reason goes on the BUD's timeline and on GitHub.`"
      confirm="Close problem"
      :busy="busy"
      :error="error"
      @cancel="closing = null"
      @confirm="close"
    />
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import ReasonDialog from '@/components/common/ReasonDialog.vue'
import { usePermissions } from '@/composables/usePermissions'
import { closeProblem, fetchOpenProblems } from '@/services/codeReviewApi'
import type { OpenProblem } from '@/types/codeReview'
import { codePlace } from '@/utils/codeReview'
import { extractApiError } from '@/utils/errors'

const props = defineProps<{
  budId: string
  /** How many the status says are open; the list is read again when it changes. */
  count: number
}>()
const emit = defineEmits<{ changed: [] }>()

const { canEditBuds } = usePermissions()
const problems = ref<OpenProblem[]>([])
const loadError = ref('')
const closing = ref<OpenProblem | null>(null)
const busy = ref(false)
const error = ref('')

watch(() => [props.budId, props.count] as const, async ([budId, count]) => {
  problems.value = []
  loadError.value = ''
  if (!count) return
  try {
    const found = await fetchOpenProblems(budId)
    if (budId === props.budId) problems.value = found
  } catch (err) {
    loadError.value = extractApiError(err, "Couldn't load the open problems")
  }
}, { immediate: true })

function ask(problem: OpenProblem): void {
  closing.value = problem
  error.value = ''
}

async function close(reason: string): Promise<void> {
  const problem = closing.value
  if (!problem) return
  busy.value = true
  error.value = ''
  try {
    await closeProblem(problem.id, reason)
    problems.value = problems.value.filter(p => p.id !== problem.id)
    closing.value = null
    emit('changed')
  } catch (err) {
    error.value = extractApiError(err, "Couldn't close the problem")
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.problems {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
}
.problem {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 0;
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
