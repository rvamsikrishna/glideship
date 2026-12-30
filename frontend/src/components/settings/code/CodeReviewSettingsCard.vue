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

<!-- When a reviewer counts as busy, how thorough the AI review is, and the nightly check. -->
<template>
  <v-card class="pa-5 settings-card mt-4" color="surface">
    <div class="d-flex align-center ga-3 mb-1">
      <v-avatar size="36" color="surface-variant" rounded="lg">
        <v-icon icon="mdi-source-pull" size="22" />
      </v-avatar>
      <div class="flex-grow-1">
        <div class="text-body-1 font-weight-medium">Code review</div>
        <div class="text-caption text-medium-emphasis">
          The AI reviews every pull request first, then a person is asked. Set who from a
          repository's menu, under Reviewers.
        </div>
      </div>
    </div>

    <v-divider class="my-4" />
    <AppCallout v-if="error" variant="error" class="mb-4">{{ error }}</AppCallout>

    <v-row v-if="settings" dense>
      <v-col cols="12" md="6">
        <v-text-field
          v-model.number="settings.busyLimit"
          type="number"
          :min="MIN"
          :max="MAX"
          label="Busy limit"
          variant="outlined"
          density="compact"
          :disabled="!canManageRepos"
          :error-messages="limitOk ? [] : [`Must be a whole number from ${MIN} to ${MAX}`]"
          hint="Open pull requests they wrote or review, plus BUDs they have in development. At this many, the secondary reviewer is asked."
          persistent-hint
        />
      </v-col>
      <v-col cols="12" md="6">
        <v-select
          v-model="settings.depth"
          :items="DEPTHS"
          label="AI review depth"
          variant="outlined"
          density="compact"
          :disabled="!canManageRepos"
          :hint="DEPTHS.find(d => d.value === settings?.depth)?.hint"
          persistent-hint
        />
      </v-col>
    </v-row>

    <template v-if="settings">
      <v-divider class="my-4" />
      <NightlyReviewFields v-model="settings.nightly" :people="people" :repos="repos" :disabled="!canManageRepos" />
    </template>

    <div v-if="settings && canManageRepos" class="d-flex justify-end mt-3">
      <v-btn
        variant="outlined"
        prepend-icon="mdi-content-save-outline"
        data-test="save"
        :loading="saving"
        :disabled="!limitOk || !nightlyOk(settings.nightly) || !dirty"
        @click="save"
      >
        Save
      </v-btn>
    </div>
    <v-snackbar v-model="savedSnackbar" color="success" timeout="2000" location="bottom right">
      Code review settings saved.
    </v-snackbar>
  </v-card>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import NightlyReviewFields from '@/components/settings/code/NightlyReviewFields.vue'
import { usePermissions } from '@/composables/usePermissions'
import { fetchReviewerOptions, fetchReviewSettings, saveReviewSettings } from '@/services/codeReviewApi'
import { useSettingsStore } from '@/stores/settings'
import type { CodeReviewSettings, ReviewerOption } from '@/types/codeReview'
import { extractApiError } from '@/utils/errors'
import { nightlyOk } from '@/utils/nightlyReview'

// Same bounds as CodeReviewSettings in backend/app/schemas/code_review.py.
const MIN = 1
const MAX = 20
const DEPTHS = [
  { title: 'Deep', value: 'deep', hint: 'Four specialist reviewers plus a second look at each new pull request, and three checks on every problem. Catches the most, costs the most.' },
  { title: 'Standard', value: 'standard', hint: 'Four specialist reviewers, and two checks on every problem.' },
  { title: 'Quick', value: 'quick', hint: 'Bugs and security only, with one check on every problem. Cheapest, and misses more.' },
]

const { canManageRepos } = usePermissions()
const settingsStore = useSettingsStore()
const settings = ref<CodeReviewSettings | null>(null)
const saved = ref('')
const members = ref<ReviewerOption[]>([])
const saving = ref(false)
const savedSnackbar = ref(false)
const error = ref('')

const limitOk = computed(() => {
  const limit = settings.value?.busyLimit
  return Number.isInteger(limit) && limit! >= MIN && limit! <= MAX
})
const dirty = computed(() => JSON.stringify(settings.value) !== saved.value)
const people = computed(() => members.value.map(m => ({ title: m.name, value: m.id })))
const repos = computed(() =>
  settingsStore.repos.filter(r => r.status === 'active').map(r => ({ title: r.name, value: r.id })),
)

function show(value: CodeReviewSettings): void {
  settings.value = { ...value, nightly: { ...value.nightly } }
  saved.value = JSON.stringify(settings.value)
}

onMounted(async () => {
  try {
    show(await fetchReviewSettings())
    if (canManageRepos.value) members.value = await fetchReviewerOptions()
  } catch (err) {
    error.value = extractApiError(err, "Couldn't load the code review settings")
  }
})

async function save(): Promise<void> {
  if (!settings.value) return
  saving.value = true
  error.value = ''
  try {
    show(await saveReviewSettings(settings.value))
    savedSnackbar.value = true
  } catch (err) {
    error.value = extractApiError(err, "Couldn't save the code review settings")
  } finally {
    saving.value = false
  }
}
</script>
