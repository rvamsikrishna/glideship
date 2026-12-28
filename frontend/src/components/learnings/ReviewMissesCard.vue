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

<!-- Bugs that may have got past a code review, for someone to confirm.
     Confirmed ones count in the numbers and are shown to later AI reviews. -->
<template>
  <AppPanel v-if="misses.length" title="Did review miss these?" note="Your answer teaches later AI reviews" flush>
    <AppCallout v-if="error" variant="error" class="ma-4">{{ error }}</AppCallout>
    <ul class="misses">
      <li v-for="miss in misses" :key="miss.id" class="miss">
        <div class="miss__text">
          <div class="miss__title">BUG-{{ miss.bug_number }} · {{ miss.bug_title }}</div>
          <div class="miss__why">{{ miss.explanation }}</div>
          <a :href="miss.pr_url" target="_blank" rel="noopener">{{ miss.repo_name }} #{{ miss.pr_number }}</a>
          <span class="miss__why"> · {{ categoryLabel(miss.category) }}</span>
        </div>
        <div v-if="canEditBuds" class="d-flex ga-2">
          <v-btn
            size="small"
            variant="outlined"
            :disabled="busy !== null"
            :loading="busy === miss.id"
            @click="decide(miss, true)"
          >
            Yes, missed
          </v-btn>
          <v-btn size="small" variant="text" :disabled="busy !== null" @click="decide(miss, false)">No</v-btn>
        </div>
      </li>
    </ul>
  </AppPanel>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import AppPanel from '@/components/common/AppPanel.vue'
import { usePermissions } from '@/composables/usePermissions'
import { decideReviewMiss, fetchReviewMisses } from '@/services/codeReviewApi'
import type { ReviewMiss } from '@/types/codeReview'
import { categoryLabel } from '@/utils/codeReview'
import { extractApiError } from '@/utils/errors'

const emit = defineEmits<{ decided: [] }>()

const { canEditBuds } = usePermissions()
const misses = ref<ReviewMiss[]>([])
const busy = ref<string | null>(null)
const error = ref('')

async function load(): Promise<void> {
  try {
    misses.value = await fetchReviewMisses()
  } catch {
    // The rest of the Learnings page doesn't depend on this card.
  }
}

async function decide(miss: ReviewMiss, confirmed: boolean): Promise<void> {
  busy.value = miss.id
  error.value = ''
  try {
    await decideReviewMiss(miss.id, confirmed)
    misses.value = misses.value.filter(m => m.id !== miss.id)
    emit('decided')
  } catch (err) {
    error.value = extractApiError(err, "Couldn't save your answer")
  } finally {
    busy.value = null
  }
}

onMounted(load)
defineExpose({ load })
</script>

<style scoped>
.misses {
  list-style: none;
  margin: 0;
  padding: 0;
}
.miss {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 12px 20px;
  border-top: 1px solid rgb(var(--v-theme-rule));
  font-size: 14px;
}
.miss__text {
  flex: 1 1 280px;
  min-width: 0;
}
.miss__title {
  font-weight: 500;
}
.miss__why {
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
.miss a {
  font-size: 13px;
  color: var(--color-accent-text);
  text-decoration: none;
}
</style>
