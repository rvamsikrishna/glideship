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

/** Decisions that keep a reason: a pull request's risk, an open problem, a nightly one. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { CodeReviewRepoStatus } from '@/types'

const get = vi.fn()
const post = vi.fn()
const put = vi.fn()
vi.mock('@/services/api', () => ({ default: { get, post, put } }))

const { default: BUDOpenProblems } = await import('../BUDOpenProblems.vue')
const { default: BUDReviewRisk } = await import('../BUDReviewRisk.vue')
const { default: NightlyProblemsCard } = await import('../../learnings/NightlyProblemsCard.vue')
const { useAuthStore } = await import('@/stores/auth')

const slotted = defineComponent({ setup: (_, { slots }) => () => h('div', slots.default?.()) })
const field = defineComponent({
  name: 'FieldStub', props: ['modelValue', 'items', 'label'], emits: ['update:modelValue'], setup: () => () => h('i'),
})
const global = {
  stubs: {
    'v-dialog': defineComponent({
      props: ['modelValue'],
      setup: (props, { slots }) => () => (props.modelValue ? h('div', slots.default?.()) : null),
    }),
    'v-card': slotted, 'v-card-title': slotted, 'v-card-actions': slotted, 'v-divider': true, 'v-spacer': true,
    'v-icon': true, 'v-select': field, 'v-textarea': field, 'router-link': slotted,
    'v-btn': defineComponent({
      props: ['disabled'],
      setup: (props, { slots }) => () => h('button', { disabled: props.disabled }, slots.default?.()),
    }),
  },
}
type Wrapper = ReturnType<typeof mount>
const press = async (wrapper: Wrapper, label: string) => {
  await wrapper.findAll('button').find(b => b.text() === label)!.trigger('click')
  await flushPromises()
}
const fill = async (wrapper: Wrapper, label: string, value: string) => {
  wrapper.findAllComponents(field).find(f => f.props('label') === label)!.vm.$emit('update:modelValue', value)
  await flushPromises()
}
const confirmDisabled = (wrapper: Wrapper) => wrapper.get<HTMLButtonElement>('[data-test=confirm]').element.disabled

const WHY = 'Finance asked for this'
const PROBLEM = {
  id: 'f1', pr_number: 7, pr_url: 'u', repo_name: 'api', file: 'a.py', line: 3, title: 'Pays twice',
  body: 'Doubles the total.', closed_without_reason: false,
}

beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().user = { id: 'me', permissions: ['buds:edit'] } as never
  for (const mock of [get, post, put]) mock.mockReset().mockResolvedValue({ data: null })
})

describe('BUDOpenProblems', () => {
  it('closes a problem only with a reason', async () => {
    get.mockResolvedValue({ data: [PROBLEM] })
    const wrapper = mount(BUDOpenProblems, { props: { budId: 'b', count: 1 }, global })
    await flushPromises()
    expect(wrapper.text()).toContain('a.py:3')
    await press(wrapper, 'Close without a fix')
    await fill(wrapper, 'Reason', '   no      ')
    expect(confirmDisabled(wrapper)).toBe(true)
    await fill(wrapper, 'Reason', ` ${WHY} `)
    await press(wrapper, 'Close problem')
    expect(post).toHaveBeenCalledWith('/v1/code-reviews/open-problems/f1/close', { reason: WHY })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(wrapper.text()).toBe('')
  })

  it('asks for nothing when the BUD has no open problem, and shows no button without buds:edit', async () => {
    const wrapper = mount(BUDOpenProblems, { props: { budId: 'b', count: 0 }, global })
    await flushPromises()
    expect(get).not.toHaveBeenCalled()
    useAuthStore().user = { id: 'me', permissions: [] } as never
    get.mockResolvedValue({ data: [PROBLEM] })
    await wrapper.setProps({ count: 1 })
    await flushPromises()
    expect(wrapper.text()).toContain('Pays twice')
    expect(wrapper.findAll('button')).toHaveLength(0)
  })
})

describe('BUDReviewRisk', () => {
  const repo = {
    repo_id: 'r', repo_name: 'api', pr_number: 7, pull_request_id: 'p1', risk_level: 'high',
    risk_reason: 'Changes how money is handled (billing.py)',
  } as CodeReviewRepoStatus

  it('needs a different level and a reason, and shows why a change was refused', async () => {
    const wrapper = mount(BUDReviewRisk, { props: { repos: [repo] }, global })
    expect(wrapper.text()).toContain('High risk')
    expect(wrapper.text()).toContain('billing.py')
    await press(wrapper, 'Change')
    await fill(wrapper, 'Reason', WHY)
    expect(confirmDisabled(wrapper)).toBe(true)
    await fill(wrapper, 'Risk', 'low')
    put.mockRejectedValue({ response: { status: 403, data: { detail: 'Someone other than the author has to' } } })
    await press(wrapper, 'Change risk')
    expect(put).toHaveBeenCalledWith('/v1/code-reviews/pull-requests/p1/risk', { level: 'low', reason: WHY })
    expect(wrapper.text()).toContain('Someone other than the author has to')
    expect(wrapper.emitted('changed')).toBeUndefined()
  })
})

describe('NightlyProblemsCard', () => {
  const problem = { ...PROBLEM, id: 'n1', url: 'https://x', category: 'correctness', created_at: '2026-10-01T00:00:00Z' }
  const run = {
    night: '2026-10-01', repo_name: 'api', area: 'app', file_count: 3, status: 'completed', found_count: 1, error: null,
  }

  it('is hidden from people who are not on the list', async () => {
    get.mockResolvedValue({ data: { can_decide: false, problems: [], last_runs: [] } })
    const wrapper = mount(NightlyProblemsCard, { global })
    await flushPromises()
    expect(wrapper.text()).toBe('')
  })

  it('turns a problem into a bug, and dismisses another with a reason', async () => {
    const second = { ...problem, id: 'n2', title: 'Leaks a file' }
    get.mockResolvedValue({ data: { can_decide: true, problems: [problem, second], last_runs: [run] } })
    const wrapper = mount(NightlyProblemsCard, { global })
    await flushPromises()
    post.mockResolvedValue({ data: { bug_id: 'b', bug_number: 12 } })
    await press(wrapper, 'Pick up')
    expect(post).toHaveBeenLastCalledWith('/v1/code-reviews/nightly/n1/pick-up')
    expect(wrapper.text()).toContain('BUG-12 is yours')
    expect(wrapper.text()).not.toContain('Pays twice')
    await press(wrapper, 'Dismiss')
    await fill(wrapper, 'Reason', WHY)
    await wrapper.get('[data-test=confirm]').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenLastCalledWith('/v1/code-reviews/nightly/n2/dismiss', { reason: WHY })
    expect(wrapper.text()).toContain('Nothing is waiting for a decision.')
  })
})
