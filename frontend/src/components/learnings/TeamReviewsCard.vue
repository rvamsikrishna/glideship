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

<!-- Code review for the team as a whole; nobody is named here. -->
<template>
  <AppPanel v-if="overview?.pull_requests" title="Code review" :note="`Whole team, last ${overview.days} days`">
    <dl class="facts">
      <div v-for="fact in facts" :key="fact.label">
        <dt>{{ fact.label }}</dt>
        <dd>{{ fact.value }}</dd>
      </div>
    </dl>
    <p v-if="overview.top_categories.length" class="found">
      Most often found: {{ overview.top_categories.map(c => `${categoryLabel(c.category)} (${c.count})`).join(', ') }}
    </p>
  </AppPanel>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AppPanel from '@/components/common/AppPanel.vue'
import { fetchTeamReviews } from '@/services/codeReviewApi'
import type { TeamReviewOverview } from '@/types/codeReview'
import { categoryLabel, formatHours, formatPercent } from '@/utils/codeReview'

const overview = ref<TeamReviewOverview | null>(null)

const facts = computed(() => {
  const o = overview.value
  if (!o) return []
  return [
    { label: 'Pull requests', value: o.pull_requests },
    { label: 'AI reviews', value: o.ai_reviews },
    { label: 'Problems the AI found', value: o.ai_findings },
    { label: 'Problems people found', value: o.human_findings },
    { label: 'AI problems fixed', value: formatPercent(o.ai_fixed_pct) },
    { label: 'First answer from a reviewer', value: formatHours(o.median_first_response_hours) },
    { label: 'Time to approval', value: formatHours(o.median_approval_hours) },
    { label: 'Bugs that got past review', value: o.missed_bugs },
  ]
})

async function load(): Promise<void> {
  try {
    overview.value = await fetchTeamReviews()
  } catch {
    // The rest of the Learnings page doesn't depend on this card.
  }
}
onMounted(load)
defineExpose({ load })
</script>

<style scoped>
.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 16px;
  margin: 0;
}
.facts dt {
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
.facts dd {
  margin: 2px 0 0;
  font-size: 20px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.found {
  margin: 16px 0 0;
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
</style>
