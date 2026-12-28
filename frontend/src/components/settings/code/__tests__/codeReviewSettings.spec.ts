// Copyright 2025-2026 Arun Rajkumar
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/** Choosing a repository's reviewers, and the org's code review settings. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { RepoInfo } from '@/types'

const get = vi.fn()
const put = vi.fn()
vi.mock('@/services/api', () => ({ default: { get, put } }))

const { default: RepoReviewersDialog } = await import('../RepoReviewersDialog.vue')
const { default: CodeReviewSettingsCard } = await import('../CodeReviewSettingsCard.vue')
const { useAuthStore } = await import('@/stores/auth')

const slotted = (tag: string) =>
  defineComponent({ setup: (_, { slots }) => () => h(tag, slots.default?.()) })
const field = defineComponent({
  name: 'FieldStub',
  props: ['modelValue', 'items', 'label', 'disabled'],
  emits: ['update:modelValue'],
  setup: () => () => h('i'),
})
const STUBS = {
  'v-dialog': slotted('div'), 'v-card': slotted('div'), 'v-card-title': slotted('div'),
  'v-card-actions': slotted('div'), 'v-divider': true, 'v-icon': true, 'v-spacer': true,
  'v-avatar': true, 'v-snackbar': true, 'v-progress-circular': true, 'v-row': slotted('div'),
  'v-col': slotted('div'), 'v-select': field, 'v-text-field': field, AppCallout: slotted('aside'),
  'v-btn': defineComponent({
    props: ['disabled'],
    setup: (props, { slots }) => () => h('button', { disabled: props.disabled }, slots.default?.()),
  }),
}
const PEOPLE = [
  { id: 'a', name: 'Asha', hasGithub: true },
  { id: 'b', name: 'Ben', hasGithub: false },
]

beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().user = { id: 'me', permissions: ['settings:edit'] } as never
  get.mockReset()
  put.mockReset()
})

async function openDialog(repo: Partial<RepoInfo>) {
  get.mockResolvedValue({ data: PEOPLE })
  const wrapper = mount(RepoReviewersDialog, {
    props: { repo: { id: 'r1', name: 'web', ...repo } as RepoInfo },
    global: { stubs: STUBS },
  })
  await flushPromises()
  return { wrapper, fields: wrapper.findAllComponents(field) }
}

describe('RepoReviewersDialog', () => {
  it('saves the two people picked, never offering one person twice', async () => {
    put.mockResolvedValue({ data: {} })
    const { wrapper, fields } = await openDialog({ primaryReviewerId: 'a' })
    expect(fields[1]!.props('items').map((i: { value: string }) => i.value)).toEqual(['b'])
    fields[1]!.vm.$emit('update:modelValue', 'b')
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain("Ben can't be asked until they add their GitHub username")
    await wrapper.get('[data-test=save]').trigger('click')
    await flushPromises()
    expect(put).toHaveBeenCalledWith('/v1/code-reviews/repos/r1/reviewers', {
      primaryReviewerId: 'a', secondaryReviewerId: 'b',
    })
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('clears the secondary along with the primary', async () => {
    const { wrapper, fields } = await openDialog({ primaryReviewerId: 'a', secondaryReviewerId: 'b' })
    fields[0]!.vm.$emit('update:modelValue', null)
    await flushPromises()
    expect(fields[1]!.props('modelValue')).toBeNull()
    expect(fields[1]!.props('disabled')).toBe(true)
    await wrapper.get('[data-test=save]').trigger('click')
    expect(put).toHaveBeenCalledWith(expect.any(String), { primaryReviewerId: null, secondaryReviewerId: null })
  })

  it('stays open with the reason when saving fails', async () => {
    put.mockRejectedValue({ response: { status: 400, data: { detail: 'Reviewers must be active members' } } })
    const { wrapper } = await openDialog({ primaryReviewerId: 'a' })
    await wrapper.get('[data-test=save]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Reviewers must be active members')
    expect(wrapper.emitted('close')).toBeUndefined()
  })
})

describe('CodeReviewSettingsCard', () => {
  async function mountCard() {
    get.mockResolvedValue({ data: { busyLimit: 3, depth: 'deep' } })
    const wrapper = mount(CodeReviewSettingsCard, { global: { stubs: STUBS } })
    await flushPromises()
    return wrapper
  }

  it('saves a changed limit, and refuses one out of range', async () => {
    const wrapper = await mountCard()
    const save = wrapper.get<HTMLButtonElement>('[data-test=save]')
    const limit = wrapper.findAllComponents(field)[0]!
    expect(save.element.disabled).toBe(true)
    limit.vm.$emit('update:modelValue', 0)
    await flushPromises()
    expect(save.element.disabled).toBe(true)
    limit.vm.$emit('update:modelValue', 5)
    await flushPromises()
    put.mockResolvedValue({ data: { busyLimit: 5, depth: 'deep' } })
    await save.trigger('click')
    await flushPromises()
    expect(put).toHaveBeenCalledWith('/v1/code-reviews/settings', { busyLimit: 5, depth: 'deep' })
    expect(save.element.disabled).toBe(true)
  })

  it('is read-only without settings:edit', async () => {
    useAuthStore().user = { id: 'me', permissions: [] } as never
    const wrapper = await mountCard()
    expect(wrapper.find('[data-test=save]').exists()).toBe(false)
    expect(wrapper.findAllComponents(field).every(f => f.props('disabled'))).toBe(true)
  })
})
