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

<!-- Asks for the reason behind a decision that is kept on record. The slot
     holds anything else to choose first. -->
<template>
  <v-dialog :model-value="open" max-width="520" persistent @update:model-value="v => { if (!v) emit('cancel') }">
    <v-card color="surface">
      <v-card-title class="text-body-1 font-weight-medium py-3">{{ title }}</v-card-title>
      <v-divider />
      <div class="pa-5">
        <p class="text-body-2 text-medium-emphasis mb-4">{{ note }}</p>
        <slot />
        <v-textarea
          v-model="reason"
          label="Reason"
          variant="outlined"
          density="compact"
          rows="3"
          :counter="REASON_MAX"
          :disabled="busy"
          :hint="`At least ${REASON_MIN} characters`"
          persistent-hint
        />
        <AppCallout v-if="error" variant="error" class="mt-3">{{ error }}</AppCallout>
      </div>
      <v-divider />
      <v-card-actions class="pa-4">
        <v-spacer />
        <v-btn variant="text" class="text-none" :disabled="busy" @click="emit('cancel')">Cancel</v-btn>
        <v-btn
          color="primary"
          variant="flat"
          class="text-none"
          data-test="confirm"
          :disabled="!valid || blocked"
          :loading="busy"
          @click="emit('confirm', reason.trim())"
        >
          {{ confirm }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import AppCallout from '@/components/common/AppCallout.vue'
import { REASON_MAX, REASON_MIN } from '@/utils/codeReview'

const props = defineProps<{
  open: boolean
  title: string
  note: string
  confirm: string
  busy: boolean
  error: string
  /** Something in the slot still has to be chosen. */
  blocked?: boolean
}>()
const emit = defineEmits<{ cancel: []; confirm: [reason: string] }>()

const reason = ref('')
const valid = computed(() => {
  const length = reason.value.trim().length
  return length >= REASON_MIN && length <= REASON_MAX
})

watch(() => props.open, (open) => { if (open) reason.value = '' })
</script>
