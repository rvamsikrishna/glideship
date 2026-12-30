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

<!-- Picks the primary and secondary reviewer of one repository, and what needs a second approval. -->
<template>
  <v-dialog :model-value="repo !== null" max-width="480" persistent @update:model-value="v => { if (!v) emit('close') }">
    <v-card v-if="repo" color="surface">
      <v-card-title class="d-flex align-center ga-2 py-3">
        <v-icon icon="mdi-account-check-outline" size="20" />
        <span class="text-body-1 font-weight-medium">Reviewers · {{ repo.name }}</span>
      </v-card-title>
      <v-divider />

      <div class="pa-5">
        <p class="text-caption text-medium-emphasis mb-4">
          After the AI review, Glideship asks the primary reviewer on GitHub, or the secondary
          when the primary is busy or wrote the pull request. With a reviewer set, new pull
          requests need an approval before their BUD moves to testing.
        </p>
        <AppCallout v-if="error" variant="error" class="mb-4">{{ error }}</AppCallout>
        <div v-if="loading" class="d-flex justify-center py-6">
          <v-progress-circular indeterminate color="primary" size="32" />
        </div>
        <template v-else>
          <v-select
            v-for="slot in SLOTS"
            :key="slot.key"
            v-model="chosen[slot.key]"
            :items="itemsFor(slot.key)"
            :label="slot.label"
            variant="outlined"
            density="compact"
            clearable
            class="mb-3"
            :disabled="saving || (slot.key === 'secondaryReviewerId' && !chosen.primaryReviewerId)"
          />
          <p v-if="withoutGithub.length" class="text-caption text-warning mb-3">
            {{ wordList(withoutGithub) }} can't be asked until they add their GitHub username to their profile.
          </p>
          <v-switch
            v-model="secondApproval"
            label="Two approvals for high-risk pull requests"
            color="primary"
            density="compact"
            hide-details
            :disabled="saving || !chosen.primaryReviewerId"
          />
          <p class="text-caption text-medium-emphasis mb-4">
            High risk is payments, sign-in and permissions, database changes, deleted data, secrets
            and deployment, or when the AI review says so.
          </p>
          <v-combobox
            v-model="riskPaths"
            label="Also high risk"
            placeholder="src/tax/"
            variant="outlined"
            density="compact"
            multiple
            chips
            closable-chips
            hint="Files or folders in this repository. Use * for any text. Press Enter after each."
            persistent-hint
            :disabled="saving"
          />
        </template>
      </div>

      <v-divider />
      <v-card-actions class="pa-4">
        <v-spacer />
        <v-btn variant="text" class="text-none" :disabled="saving" @click="emit('close')">Cancel</v-btn>
        <v-btn
          color="primary"
          variant="flat"
          class="text-none"
          data-test="save"
          :disabled="loading || !options.length"
          :loading="saving"
          @click="save"
        >
          Save
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import { fetchReviewerOptions, saveRepoReviewers } from '@/services/codeReviewApi'
import type { RepoInfo } from '@/types'
import type { RepoReviewers, ReviewerOption } from '@/types/codeReview'
import { extractApiError } from '@/utils/errors'
import { wordList } from '@/utils/format'

const props = defineProps<{ repo: RepoInfo | null }>()
const emit = defineEmits<{ close: []; saved: [] }>()

type SlotKey = 'primaryReviewerId' | 'secondaryReviewerId'
const SLOTS: { key: SlotKey; label: string }[] = [
  { key: 'primaryReviewerId', label: 'Primary reviewer' },
  { key: 'secondaryReviewerId', label: 'Secondary reviewer' },
]

const chosen = reactive<Pick<RepoReviewers, SlotKey>>({ primaryReviewerId: null, secondaryReviewerId: null })
const secondApproval = ref(false)
const riskPaths = ref<string[]>([])
const options = ref<ReviewerOption[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')

const withoutGithub = computed(() =>
  options.value
    .filter(o => !o.hasGithub && SLOTS.some(slot => chosen[slot.key] === o.id))
    .map(o => o.name),
)

/** Everyone except whoever already fills the other slot. */
function itemsFor(key: SlotKey): { title: string; value: string }[] {
  const other = SLOTS.find(slot => slot.key !== key)
  return options.value
    .filter(o => !other || o.id !== chosen[other.key])
    .map(o => ({ title: o.hasGithub ? o.name : `${o.name} (no GitHub username)`, value: o.id }))
}

watch(() => props.repo, async (repo) => {
  if (!repo) return
  chosen.primaryReviewerId = repo.primaryReviewerId ?? null
  chosen.secondaryReviewerId = repo.secondaryReviewerId ?? null
  secondApproval.value = repo.secondApproval ?? false
  riskPaths.value = [...(repo.riskPaths ?? [])]
  error.value = ''
  loading.value = true
  try {
    options.value = await fetchReviewerOptions()
  } catch (err) {
    error.value = extractApiError(err, "Couldn't load your team")
  } finally {
    loading.value = false
  }
}, { immediate: true })

// Without a primary there is nobody to stand in for, and nobody to approve twice.
watch(() => chosen.primaryReviewerId, (primary) => {
  if (primary) return
  chosen.secondaryReviewerId = null
  secondApproval.value = false
})

async function save(): Promise<void> {
  if (!props.repo) return
  saving.value = true
  error.value = ''
  try {
    await saveRepoReviewers(props.repo.id, {
      primaryReviewerId: chosen.primaryReviewerId ?? null,
      secondaryReviewerId: chosen.secondaryReviewerId ?? null,
      secondApproval: secondApproval.value,
      riskPaths: riskPaths.value.map(path => path.trim()).filter(Boolean),
    })
    emit('saved')
    emit('close')
  } catch (err) {
    error.value = extractApiError(err, "Couldn't save the reviewers")
  } finally {
    saving.value = false
  }
}
</script>
