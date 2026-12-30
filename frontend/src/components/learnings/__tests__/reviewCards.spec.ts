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

/** The code review cards on Learnings: one person's progress, and missed bugs. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const get = vi.fn()
const post = vi.fn()
vi.mock('@/services/api', () => ({ default: { get, post } }))

const { default: ReviewMissesCard } = await import('../ReviewMissesCard.vue')
const { default: ReviewProgressCard } = await import('../ReviewProgressCard.vue')
const { useAuthStore } = await import('@/stores/auth')

const picker = defineComponent({
  props: ['modelValue', 'items'], emits: ['update:modelValue'], setup: () => () => h('i', { class: 'picker' }),
})
const button = defineComponent({ setup: (_, { slots }) => () => h('button', slots.default?.()) })
const global = { stubs: { 'v-select': picker, 'v-btn': button, 'v-icon': true } }

function progress(name: string) {
  const period = {
    label: 'Last 30 days', pull_requests: 4, important_per_pr: 1.25, first_try_pct: 50, reviews: 2,
    median_first_response_hours: null, problems_caught: 3, bugs_missed: 0,
  }
  return {
    user_id: name, name, periods: [period], authoring_trend: 'improving', reviewing_trend: 'not_enough_data',
    recurring: [{ category: 'error_handling', count: 3 }], focus: `Focus for ${name}`,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().user = { id: 'me', permissions: ['buds:edit'] } as never
  get.mockReset()
  post.mockReset()
})

describe('ReviewProgressCard', () => {
  function serve(people: { user_id: string; name: string; is_self: boolean }[]): void {
    get.mockImplementation((url: string) =>
      Promise.resolve({ data: url.endsWith('/people') ? people : progress(url.split('/').pop()!) }))
  }

  it('opens on the viewer, with no picker when nobody reports to them', async () => {
    serve([{ user_id: 'me', name: 'Me', is_self: true }])
    const wrapper = mount(ReviewProgressCard, { global })
    await flushPromises()
    expect(wrapper.find('.picker').exists()).toBe(false)
    expect(wrapper.text()).toContain('Focus for me')
    expect(wrapper.text()).toContain('Error handling (3)')
    expect(wrapper.text()).toContain('Improving')
  })

  it('lets a manager switch to one of their reports', async () => {
    serve([{ user_id: 'me', name: 'Me', is_self: true }, { user_id: 'dev', name: 'Dev', is_self: false }])
    const wrapper = mount(ReviewProgressCard, { global })
    await flushPromises()
    wrapper.getComponent(picker).vm.$emit('update:modelValue', 'dev')
    await flushPromises()
    expect(wrapper.text()).toContain('Focus for dev')
  })

  it('shows nothing if the list cannot be loaded', async () => {
    get.mockRejectedValue(new Error('down'))
    const wrapper = mount(ReviewProgressCard, { global })
    await flushPromises()
    expect(wrapper.text()).toBe('')
  })
})

describe('ReviewMissesCard', () => {
  const miss = {
    id: 'm1', bug_id: 'b1', bug_number: 12, bug_title: 'Totals are wrong', pr_number: 7, pr_url: 'u',
    repo_name: 'api', category: 'correctness', explanation: 'The rounding was in the diff.',
    status: 'suggested', created_at: '2026-10-01T00:00:00Z',
  }

  it('sends the answer and drops the bug from the list', async () => {
    get.mockResolvedValue({ data: [miss] })
    post.mockResolvedValue({ data: null })
    const wrapper = mount(ReviewMissesCard, { global })
    await flushPromises()
    await wrapper.findAll('button')[0]!.trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/v1/code-reviews/misses/m1/decide', { confirmed: true })
    expect(wrapper.text()).toBe('')
    expect(wrapper.emitted('decided')).toHaveLength(1)
  })

  it('offers no answer buttons without buds:edit', async () => {
    useAuthStore().user = { id: 'me', permissions: [] } as never
    get.mockResolvedValue({ data: [miss] })
    const wrapper = mount(ReviewMissesCard, { global })
    await flushPromises()
    expect(wrapper.text()).toContain('Totals are wrong')
    expect(wrapper.findAll('button')).toHaveLength(0)
  })
})
