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

<!-- When existing code is read at night, how much of it, and who hears what was found. -->
<template>
  <div>
    <v-switch
      v-model="nightly.enabled"
      label="Nightly check of existing code"
      color="primary"
      density="compact"
      :disabled="disabled"
      hide-details
    />
    <p class="text-caption text-medium-emphasis mb-4">
      Each night the AI reads part of your code, so older problems surface over time. The people you
      choose get them on Slack and in Glideship, and pick up or dismiss each one.
    </p>
    <v-row v-if="nightly.enabled" dense>
      <v-col cols="12" md="6">
        <v-select
          v-model="nightly.recipientIds"
          :items="people"
          label="Who decides on the problems"
          v-bind="FIELD"
          multiple
          chips
          :disabled="disabled"
          :error-messages="nightly.recipientIds.length ? [] : ['Pick at least one person']"
        />
      </v-col>
      <v-col cols="12" md="6">
        <v-select
          v-model="nightly.repoIds"
          :items="repos"
          label="Repositories"
          v-bind="FIELD"
          multiple
          chips
          clearable
          :disabled="disabled"
          hint="Leave empty for all of them. They take turns."
          persistent-hint
        />
      </v-col>
      <v-col cols="12" md="4">
        <v-text-field
          v-model="nightly.startTime"
          type="time"
          label="Read at"
          v-bind="FIELD"
          :disabled="disabled"
          hint="On your organization's clock"
          persistent-hint
        />
      </v-col>
      <v-col cols="12" md="4">
        <v-text-field v-model="nightly.notifyTime" type="time" label="Send at" v-bind="FIELD" :disabled="disabled" />
      </v-col>
      <v-col cols="12" md="4">
        <v-text-field
          v-model.number="nightly.parts"
          type="number"
          :min="1"
          :max="NIGHTLY_MAX_PARTS"
          label="Parts per night"
          v-bind="FIELD"
          :disabled="disabled"
          :error-messages="partsOk(nightly.parts) ? [] : [`Must be a whole number from 1 to ${NIGHTLY_MAX_PARTS}`]"
          hint="Up to 25 files each. More parts cost more."
          persistent-hint
        />
      </v-col>
    </v-row>
  </div>
</template>

<script setup lang="ts">
import type { NightlyReviewSettings } from '@/types/codeReview'
import { NIGHTLY_MAX_PARTS, partsOk } from '@/utils/nightlyReview'

defineProps<{
  people: { title: string; value: string }[]
  repos: { title: string; value: string }[]
  disabled: boolean
}>()
const nightly = defineModel<NightlyReviewSettings>({ required: true })

const FIELD = { variant: 'outlined', density: 'compact' } as const
</script>
