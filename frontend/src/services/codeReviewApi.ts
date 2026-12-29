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

/** Calls to /v1/code-reviews: reviewers, review history, progress and missed bugs. */
import api from '@/services/api'
import type {
  CodeReviewSettings,
  NightlyReview,
  OpenProblem,
  PersonReviewProgress,
  PullRequestReview,
  RepoReviewers,
  ReviewerOption,
  ReviewMiss,
  ReviewPerson,
  RiskLevel,
  TeamReviewOverview,
} from '@/types/codeReview'

const BASE = '/v1/code-reviews'

export async function fetchReviewSettings(): Promise<CodeReviewSettings> {
  return (await api.get<CodeReviewSettings>(`${BASE}/settings`)).data
}

export async function saveReviewSettings(settings: CodeReviewSettings): Promise<CodeReviewSettings> {
  return (await api.put<CodeReviewSettings>(`${BASE}/settings`, settings)).data
}

export async function fetchReviewerOptions(): Promise<ReviewerOption[]> {
  return (await api.get<ReviewerOption[]>(`${BASE}/reviewer-options`)).data
}

export async function saveRepoReviewers(repoId: string, reviewers: RepoReviewers): Promise<void> {
  await api.put(`${BASE}/repos/${repoId}/reviewers`, reviewers)
}

export async function fetchBudReviews(budId: string): Promise<PullRequestReview[]> {
  const { data } = await api.get<{ pull_requests: PullRequestReview[] }>(`${BASE}/buds/${budId}/activity`)
  return data.pull_requests
}

export async function fetchTeamReviews(days = 90): Promise<TeamReviewOverview> {
  return (await api.get<TeamReviewOverview>(`${BASE}/overview`, { params: { days } })).data
}

export async function fetchReviewPeople(): Promise<ReviewPerson[]> {
  return (await api.get<ReviewPerson[]>(`${BASE}/people`)).data
}

export async function fetchReviewProgress(userId: string): Promise<PersonReviewProgress> {
  return (await api.get<PersonReviewProgress>(`${BASE}/people/${userId}`)).data
}

export async function fetchReviewMisses(): Promise<ReviewMiss[]> {
  return (await api.get<ReviewMiss[]>(`${BASE}/misses`)).data
}

export async function decideReviewMiss(missId: string, confirmed: boolean): Promise<void> {
  await api.post(`${BASE}/misses/${missId}/decide`, { confirmed })
}

export async function changeRisk(pullRequestId: string, level: RiskLevel, reason: string): Promise<void> {
  await api.put(`${BASE}/pull-requests/${pullRequestId}/risk`, { level, reason })
}

export async function fetchOpenProblems(budId: string): Promise<OpenProblem[]> {
  return (await api.get<OpenProblem[]>(`${BASE}/buds/${budId}/open-problems`)).data
}

export async function closeProblem(problemId: string, reason: string): Promise<void> {
  await api.post(`${BASE}/open-problems/${problemId}/close`, { reason })
}

export async function fetchNightlyReview(): Promise<NightlyReview> {
  return (await api.get<NightlyReview>(`${BASE}/nightly`)).data
}

export async function pickUpNightlyProblem(problemId: string): Promise<{ bug_id: string; bug_number: number }> {
  return (await api.post<{ bug_id: string; bug_number: number }>(`${BASE}/nightly/${problemId}/pick-up`)).data
}

export async function dismissNightlyProblem(problemId: string, reason: string): Promise<void> {
  await api.post(`${BASE}/nightly/${problemId}/dismiss`, { reason })
}
