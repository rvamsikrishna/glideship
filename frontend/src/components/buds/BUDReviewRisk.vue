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

<!-- How risky each of the BUD's pull requests is and why, with a way to change it. -->
<template>
  <section v-if="rated.length" class="mt-5" aria-label="Risk">
    <div class="text-subtitle-2 font-weight-medium">Risk</div>
    <ul class="risks">
      <li v-for="repo in rated" :key="repo.repo_id" class="risk">
        <AppTag :color="RISK[repo.risk_level!].color">{{ RISK[repo.risk_level!].label }}</AppTag>
        <div class="risk__text">
          {{ repo.repo_name }} #{{ repo.pr_number }}
          <div v-if="repo.risk_reason" class="risk__why">{{ repo.risk_reason }}</div>
        </div>
        <v-btn v-if="canEditBuds" size="small" variant="text" @click="edit(repo)">Change</v-btn>
      </li>
    </ul>

    <ReasonDialog
      :open="editing !== null"
      :title="`Change the risk of ${editing?.repo_name} #${editing?.pr_number}`"
      note="Your name and reason go on the BUD's timeline. The level goes back up if a later commit adds a new risk. The person who wrote the pull request can't change it."
      confirm="Change risk"
      :busy="busy"
      :error="error"
      :blocked="level === editing?.risk_level"
      @cancel="editing = null"
      @confirm="save"
    >
      <v-select v-model="level" :items="LEVELS" label="Risk" variant="outlined" density="compact" :disabled="busy" />
    </ReasonDialog>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import AppTag from '@/components/common/AppTag.vue'
import ReasonDialog from '@/components/common/ReasonDialog.vue'
import { usePermissions } from '@/composables/usePermissions'
import { changeRisk } from '@/services/codeReviewApi'
import type { CodeReviewRepoStatus } from '@/types'
import type { RiskLevel } from '@/types/codeReview'
import { RISK } from '@/utils/codeReview'
import { extractApiError } from '@/utils/errors'

const props = defineProps<{ repos: CodeReviewRepoStatus[] }>()
const emit = defineEmits<{ changed: [] }>()

const LEVELS = (Object.keys(RISK) as RiskLevel[]).map(value => ({ title: RISK[value].label, value }))

const { canEditBuds } = usePermissions()
const rated = computed(() => props.repos.filter(r => r.risk_level && r.pull_request_id))
const editing = ref<CodeReviewRepoStatus | null>(null)
const level = ref<RiskLevel>('medium')
const busy = ref(false)
const error = ref('')

function edit(repo: CodeReviewRepoStatus): void {
  editing.value = repo
  level.value = repo.risk_level ?? 'medium'
  error.value = ''
}

async function save(reason: string): Promise<void> {
  if (!editing.value?.pull_request_id) return
  busy.value = true
  error.value = ''
  try {
    await changeRisk(editing.value.pull_request_id, level.value, reason)
    editing.value = null
    emit('changed')
  } catch (err) {
    error.value = extractApiError(err, "Couldn't change the risk")
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.risks {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
}
.risk {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 10px 0;
  border-top: 1px solid rgb(var(--v-theme-rule));
  font-size: 14px;
}
.risk__text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.risk__why {
  font-size: 13px;
  color: rgb(var(--v-theme-ink-2));
}
</style>
