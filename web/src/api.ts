import type { Health, ProgressEvent, Run, RunSummary } from './types'

export async function health(): Promise<Health> {
  const r = await fetch('/api/health')
  if (!r.ok) throw new Error('the planner is not answering')
  return r.json()
}

export async function listRuns(): Promise<RunSummary[]> {
  const r = await fetch('/api/runs')
  return r.ok ? r.json() : []
}

export async function getRun(id: string): Promise<Run> {
  const r = await fetch(`/api/runs/${id}`)
  if (!r.ok) throw new Error('no such run')
  return r.json()
}

type Streamed =
  | ProgressEvent
  | ({ type: 'done' } & Run)
  | { type: 'failed'; error: string; kind: string }

/**
 * Run the real pipeline, yielding each stage as it completes.
 *
 * A run takes ~9 minutes, so the response is a stream of newline-delimited JSON rather than
 * one late payload. The chunk boundaries have nothing to do with the line boundaries — a
 * naive `JSON.parse(chunk)` works right up until an event is split across two reads, and
 * then it breaks on exactly the long runs you most wanted to watch. So: buffer, and only
 * parse whole lines.
 */
export async function* streamPlan(request: string): AsyncGenerator<Streamed> {
  const response = await fetch('/api/plan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ request }),
  })
  if (!response.ok || !response.body) throw new Error('the planner refused the request')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    const lines = buffer.split('\n')
    buffer = lines.pop() ?? '' // the last piece may be half an event
    for (const line of lines) {
      if (line.trim()) yield JSON.parse(line) as Streamed
    }
  }
  if (buffer.trim()) yield JSON.parse(buffer) as Streamed
}
