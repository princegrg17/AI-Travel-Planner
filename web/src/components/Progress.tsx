import type { ProgressEvent, Run } from '../types'

/**
 * The pipeline, while it runs. A planning run takes minutes, and for a multi-agent system the
 * coordination is most of what there is to see — a spinner would hide it.
 */
const STAGES = [
  { key: 'parse', label: 'Parse Intent', who: 'Sonnet reads the request' },
  { key: 'research', label: 'Research & Retrieve', who: 'Sonnet, grounded in the corpus' },
  { key: 'logistics', label: 'Logistics Engine', who: 'Sonnet sequences; Python does the geography' },
  { key: 'budget', label: 'Budget Allocation', who: 'Every rupee from a real listing' },
  { key: 'synthesis', label: 'Synthesis', who: 'Sonnet writes the summary' },
  { key: 'review', label: 'Final Review', who: 'Gemini — a different family, on purpose' },
]

type State = 'waiting' | 'running' | 'done'

export function Progress({ events, run }: { events: ProgressEvent[], run: Run | null }) {
  const seen = new Set(events.map((e) => e.stage))
  const stateOf = (key: string): State =>
    seen.has(`${key}.done`) || run ? 'done' : seen.has(`${key}.start`) ? 'running' : 'waiting'

  const last = events[events.length - 1]

  return (
    <div className="glass-card p-6 relative">
      <h3 className="text-xl font-semibold mb-6">Pipeline Status</h3>
      
      <div className="relative pl-8 flex flex-col gap-6">
        <div className={`pipeline-line ${!run ? 'animated' : ''}`}></div>
        
        {STAGES.map((s) => {
          const state = stateOf(s.key)
          const detail = detailFor(s.key, events)
          
          return (
            <div key={s.key} className={`relative transition-opacity duration-300 ${state === 'waiting' ? 'opacity-50' : 'opacity-100'}`}>
              
              {state === 'done' && (
                <div className="absolute -left-8 top-1 w-6 h-6 rounded-full bg-[#282a30] border border-white/10 flex items-center justify-center z-10 transition-transform hover:scale-110">
                  <span className="material-symbols-outlined text-[14px] text-[#56e5a9]">check</span>
                </div>
              )}
              
              {state === 'running' && (
                <div className="absolute -left-[35px] top-1 w-8 h-8 rounded-full bg-[#111319] border border-[#ffc174]/30 flex items-center justify-center z-10 shadow-[0_0_10px_rgba(245,158,11,0.2)]">
                  <div className="loader"></div>
                </div>
              )}
              
              {state === 'waiting' && (
                <div className="absolute -left-8 top-1 w-6 h-6 rounded-full bg-[#282a30] border border-white/10 flex items-center justify-center z-10">
                  <span className="w-2 h-2 rounded-full bg-[#d8c3ad]"></span>
                </div>
              )}

              <h4 className={`text-sm font-medium mb-1 ${state === 'running' ? 'text-[#ffc174]' : ''}`}>{s.label}</h4>
              <p className="text-[13px] text-[#d8c3ad] leading-relaxed">
                {detail ? <strong className="text-white font-medium block mb-1">{detail}</strong> : null}
                {s.who}
              </p>
            </div>
          )
        })}
      </div>

      {!run && (
        <div className="mt-8 pt-4 border-t border-white/10">
          <p className="text-xs text-[#d8c3ad] font-mono mb-1">
            <span className="text-[#ffc174]">&gt;</span> {last ? describe(last) : 'Initializing agents…'}
          </p>
          <p className="text-xs text-[#a08e7a]">This is a real run: ~9 minutes, ~$1 of API spend</p>
        </div>
      )}
    </div>
  )
}

function detailFor(key: string, events: ProgressEvent[]): string {
  const done = events.find((e) => e.stage === `${key}.done`)
  if (!done) return ''
  switch (key) {
    case 'parse':
      return `${(done.cities as string[])?.join(', ') || (done.region as string)} · ${done.duration_days} days`
    case 'research':
      return `${done.findings} findings, all traced to Wikivoyage`
    case 'logistics':
      return `${done.days} days, ${done.hops} intercity hop(s)`
    case 'budget':
      return `₹${Math.round(done.total_inr as number).toLocaleString('en-IN')}${done.over_budget ? ' — over budget' : ''}`
    case 'review': {
      const checks = (done.checks as { passed: boolean }[]) ?? []
      const failed = checks.filter((c) => !c.passed).length
      return failed ? `${failed} check(s) failed` : `all ${checks.length} checks passed`
    }
    default:
      return ''
  }
}

function describe(e: ProgressEvent): string {
  switch (e.stage) {
    case 'coverage.gaps':
      return `Corpus limit: will be stated clearly`
    case 'revision.start':
      return `Revision ${e.n}: fixing ${(e.to_fix as string[]).join(', ')}`
    case 'revision.exhausted':
      return `Agents halted: material exhausted`
    case 'review.start':
      return 'Gemini reviewing plan...'
    default:
      return e.stage.replace('.', ' ').replace('_', ' ')
  }
}
