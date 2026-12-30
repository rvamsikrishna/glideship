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

<!-- How each of the BUD's pull requests went through review: the AI's
     rounds, who reviewed it, how long they took and what was found. -->
<template>
  <section v-if="reviews.length" class="mb-5" aria-label="Code reviews">
    <div class="text-subtitle-2 font-weight-medium mb-3">Code reviews</div>
    <ul class="reviews">
      <li v-for="pr in reviews" :key="pr.pr_url" class="review">
        <div class="review__head">
          <a :href="pr.pr_url" target="_blank" rel="noopener">{{ pr.repo_name }} #{{ pr.pr_number }}</a>
          <span class="review__title">{{ pr.pr_title }}</span>
          <AppTag v-if="pr.risk_level" :color="RISK[pr.risk_level].color">{{ RISK[pr.risk_level].label }}</AppTag>
          <AppTag :color="pr.approved_at ? 'success' : undefined">{{ stateOf(pr) }}</AppTag>
        </div>
        <div class="review__line">{{ aiLine(pr) }} · {{ findingsText(pr.findings) }}</div>
        <div v-if="pr.reviewer_name" class="review__line" :title="pr.assignment_reason ?? undefined">
          {{ reviewerLine(pr) }}
        </div>
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import AppTag from '@/components/common/AppTag.vue'
import { fetchBudReviews } from '@/services/codeReviewApi'
import type { PullRequestReview } from '@/types/codeReview'
import { findingsText, formatHours, hoursBetween, RISK } from '@/utils/codeReview'
import { plural } from '@/utils/format'

const props = defineProps<{ budId: string }>()
const reviews = ref<PullRequestReview[]>([])

function stateOf(pr: PullRequestReview): string {
  if (pr.pr_state === 'merged') return pr.approved_at ? 'Approved, merged' : 'Merged'
  if (pr.pr_state === 'closed') return 'Closed'
  return pr.approved_at ? 'Approved' : 'In review'
}

function aiLine(pr: PullRequestReview): string {
  if (pr.ai_status === 'running') return 'AI review in progress'
  return pr.ai_rounds ? plural(pr.ai_rounds, 'AI review') : 'No AI review yet'
}

function reviewerLine(pr: PullRequestReview): string {
  const who = `${pr.reviewer_name}${pr.reviewer_slot ? ` (${pr.reviewer_slot})` : ''}`
  const response = hoursBetween(pr.requested_at, pr.first_response_at)
  if (response === null) return `Waiting for ${who}`
  const approval = hoursBetween(pr.requested_at, pr.approved_at)
  return `${who} answered in ${formatHours(response)}${approval === null ? '' : `, approved in ${formatHours(approval)}`}`
}

watch(() => props.budId, async (budId) => {
  reviews.value = []
  try {
    const found = await fetchBudReviews(budId)
    if (budId === props.budId) reviews.value = found
  } catch {
    // An extra on this panel: the commits and activity stay usable without it.
  }
}, { immediate: true })
</script>

<style scoped>
.reviews {
  list-style: none;
  margin: 0;
  padding: 0;
}
.review {
  padding: 10px 0;
  border-top: 1px solid rgb(var(--v-theme-rule));
  font-size: 14px;
}
.review__head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.review__head a {
  flex-shrink: 0;
  font-weight: 500;
  color: var(--color-accent-text);
  text-decoration: none;
}
.review__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.review__line {
  margin-top: 4px;
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
</style>
