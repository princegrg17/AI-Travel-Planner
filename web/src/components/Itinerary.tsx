import type { DayPlan, Run, Transit } from '../types'
import { DayMap } from './Map'

const rupees = (v: string | number) =>
  '₹' + Math.round(Number(v)).toLocaleString('en-IN')

const SLOT: Record<string, string> = {
  morning: 'Morning',
  afternoon: 'Afternoon',
  evening: 'Evening',
}

export function ItineraryView({ run }: { run: Run }) {
  const { itinerary: it } = run
  return (
    <div className="flex flex-col gap-8">
      <TrustStrip run={run} />

      {it.summary && (
        <div className="glass-card p-6 md:p-8">
          <p className="text-lg text-[#e2e2eb] leading-relaxed font-serif">{it.summary}</p>
        </div>
      )}

      {run.gaps.length > 0 && <Gaps gaps={run.gaps} />}

      <div className="flex flex-col gap-8">
        {it.days.map((day) => (
          <Day key={day.day} day={day} />
        ))}
      </div>
    </div>
  )
}

function TrustStrip({ run }: { run: Run }) {
  const cities = [...new Set(run.itinerary.days.map((d) => d.city))]
  const isPass = run.passed
  
  return (
    <div className={`${isPass ? 'bg-[#003824]/30 border-[#56e5a9]/20' : 'bg-[#93000a]/30 border-[#ffb4ab]/20'} border rounded-lg p-4 flex items-center justify-between`}>
      <div className="flex items-center gap-3">
        <span className={`material-symbols-outlined ${isPass ? 'text-[#56e5a9]' : 'text-[#ffb4ab]'}`} style={{ fontVariationSettings: "'FILL' 1" }}>
          {isPass ? 'shield_lock' : 'gpp_bad'}
        </span>
        <div>
          <p className={`text-sm font-medium ${isPass ? 'text-[#56e5a9]' : 'text-[#ffb4ab]'}`}>
            {isPass ? 'Passed Review' : 'Did Not Pass Review'} {run.replay && '• Replay'}
          </p>
          <h2 className="text-2xl md:text-3xl font-bold mt-1">{run.itinerary.days.length} days · {cities.join(' → ')}</h2>
        </div>
      </div>
      <div className="text-right hidden sm:block">
        <span className="text-sm text-[#d8c3ad] block">Est. Cost</span>
        <span className="text-lg font-bold text-white">
          {rupees(run.itinerary.budget.total)}
        </span>
        <span className="text-[11px] text-[#a08e7a] block mt-1">
          {Math.round(run.seconds)}s · ${run.cost_usd.toFixed(2)}
        </span>
      </div>
    </div>
  )
}

function Gaps({ gaps }: { gaps: string[] }) {
  return (
    <div className="glass-card p-6 border-l-4 border-l-[#f59e0b]">
      <h3 className="text-xl font-semibold mb-1">What this trip can't give you</h3>
      <p className="text-sm text-[#d8c3ad] mb-4">A limit of what Wikivoyage knows — not of the plan.</p>
      <ul className="list-disc pl-5 text-sm space-y-2 text-[#e2e2eb]">
        {gaps.map((g) => (
          <li key={g}>{g}</li>
        ))}
      </ul>
    </div>
  )
}

function Day({ day }: { day: DayPlan }) {
  return (
    <div className="glass-card flex flex-col md:flex-row overflow-hidden relative">
      <div className="flex-1 p-6 md:p-8 flex flex-col gap-6 z-10 w-full md:w-[60%]">
        <div className="flex justify-between items-start">
          <div>
            <span className="text-xs font-semibold text-[#ffc174] uppercase tracking-wider">Day {day.day}</span>
            <h3 className="text-2xl font-semibold mt-1">{day.city}</h3>
            <span className="text-sm text-[#d8c3ad]">Sleeping in {day.lodging_area}</span>
          </div>
        </div>

        {day.intercity_transit && <Leg transit={day.intercity_transit} />}

        <div className="flex flex-col gap-6 pl-4 relative mt-2">
          <div className="absolute left-[3px] top-2 bottom-0 w-[2px] bg-white/10"></div>
          
          {day.blocks.map((b) => {
            const isMust = b.finding.priority === 'must_do'
            const timeColor = b.time_of_day === 'morning' ? '#ffc174' : b.time_of_day === 'afternoon' ? '#f59e0b' : '#c2410c'
            
            return (
              <div key={b.time_of_day} className="relative">
                <div className="absolute -left-[18px] top-1.5 w-2 h-2 rounded-full" style={{ backgroundColor: timeColor, boxShadow: `0 0 8px ${timeColor}80` }}></div>
                <div className="flex flex-wrap gap-2 mb-2 items-center">
                  <span className="badge bg-white/10 text-white">{SLOT[b.time_of_day]}</span>
                  {isMust && <span className="badge badge-accent">Must Do</span>}
                  
                  <div className={`flex items-center ml-auto ${b.finding.crowd_level === 'high' ? 'text-[#ffb4ab]' : b.finding.crowd_level === 'medium' ? 'text-[#ffc174]' : 'text-[#56e5a9]'}`} title={`${b.finding.crowd_level} crowd`}>
                    <span className="material-symbols-outlined text-[14px]">person</span>
                    {(b.finding.crowd_level === 'high' || b.finding.crowd_level === 'medium') && <span className="material-symbols-outlined text-[14px]">person</span>}
                    {b.finding.crowd_level === 'high' && <span className="material-symbols-outlined text-[14px]">person</span>}
                  </div>
                </div>
                
                <h4 className="text-lg font-medium mb-1">{b.finding.name}</h4>
                <p className="text-sm text-[#d8c3ad] italic mb-2">{b.finding.why_it_fits}</p>
                {b.note && <p className="text-sm text-[#e2e2eb] mb-2">{b.note}</p>}
                
                <div className="flex items-center gap-4 text-xs mt-2">
                  <span className="text-[#a08e7a]">
                    {b.travel_minutes} min to get here
                    {Number(b.finding.est_cost_inr) > 0 && ` · ${rupees(b.finding.est_cost_inr)}`}
                  </span>
                  <a className="text-[#ffc174] hover:underline flex items-center gap-1" href={b.finding.source} target="_blank" rel="noreferrer">
                    <span className="material-symbols-outlined text-[14px]">open_in_new</span> Wikivoyage
                  </a>
                </div>
              </div>
            )
          })}
        </div>
      </div>

      {/* Map Area */}
      <div className="w-full md:w-[40%] min-h-[300px] border-t md:border-t-0 md:border-l border-white/10 relative bg-[#0c0e14]">
        <DayMap day={day} />
      </div>
    </div>
  )
}

function Leg({ transit }: { transit: Transit }) {
  const hours = (transit.duration_minutes / 60).toFixed(1)
  const isTrain = transit.mode.includes('train')
  const isFlight = transit.mode.includes('flight')
  const icon = isFlight ? 'flight' : isTrain ? 'train' : 'directions_bus'
  
  return (
    <div className={`border rounded-md p-3 flex items-center gap-4 ${transit.overnight ? 'bg-[#0c0e14] border-[#c2410c]/30' : 'bg-[#191b22] border-white/5'}`}>
      <div className={`flex items-center justify-center w-8 h-8 rounded-full border ${transit.overnight ? 'bg-[#c2410c]/20 border-[#c2410c]/50' : 'bg-[#111319] border-white/10'}`}>
        <span className="material-symbols-outlined text-[#d8c3ad] text-[18px]">{transit.overnight ? 'bedtime' : icon}</span>
      </div>
      <div className="flex-1 flex items-center justify-between">
        <div>
          <p className="text-sm font-medium">{transit.origin} → {transit.dest}</p>
          <p className="text-[13px] text-[#d8c3ad]">
            {transit.mode.replace('_', ' ')} · {hours}h
            {transit.overnight && ' · no hotel needed'}
          </p>
        </div>
        <div className="text-right">
          <span className="text-sm font-semibold text-[#ffc174]">{rupees(transit.cost_inr)}</span>
        </div>
      </div>
    </div>
  )
}

export function BudgetPanel({ run }: { run: Run }) {
  const b = run.itinerary.budget
  const lines = [
    ['Stay', b.stay],
    ['Transport', b.transport],
    ['Food', b.food],
    ['Activities', b.activities],
  ] as const

  return (
    <div className="glass-card p-6">
      <h3 className="text-xl font-semibold mb-4 flex justify-between items-end">
        Budget Estimate
        <span className="text-xs text-[#d8c3ad] font-normal">Total</span>
      </h3>
      <div className="w-full text-left text-sm border-collapse">
        {lines.map(([label, value]) => (
          <div key={label} className="flex justify-between py-2 border-b border-white/5">
            <span className="text-[#d8c3ad]">{label}</span>
            <span>{rupees(value)}</span>
          </div>
        ))}
        <div className="flex justify-between py-3 mt-2">
          <span className={`text-sm font-medium ${b.over_budget ? 'text-[#ffb4ab]' : 'text-[#ffc174]'}`}>Total Est.</span>
          <span className={`text-xl font-bold ${b.over_budget ? 'text-[#ffb4ab]' : 'text-[#ffc174]'}`}>
            {rupees(b.total)} {b.over_budget && ' (Over)'}
          </span>
        </div>
      </div>

      {(b.excludes.length > 0 || b.missing_prices.length > 0) && (
        <div className="mt-4 pt-4 border-t border-white/10 space-y-2">
          {b.excludes.length > 0 && (
            <p className="text-xs text-[#a08e7a]">Excludes: {b.excludes.join('; ')}</p>
          )}
          {b.missing_prices.length > 0 && (
            <p className="text-xs text-[#a08e7a]">Uncosted (no price in corpus): {b.missing_prices.join('; ')}</p>
          )}
        </div>
      )}

      {b.swaps.length > 0 && (
        <div className="mt-4 pt-4 border-t border-white/10">
          <details className="group">
            <summary className="flex items-center justify-between cursor-pointer text-sm text-[#d8c3ad] hover:text-white">
              <span>Budget Swaps Available</span>
              <span className="material-symbols-outlined transition-transform group-open:rotate-180">expand_more</span>
            </summary>
            <div className="mt-3 flex flex-col gap-2 pl-2">
              {b.swaps.map((s) => (
                <div key={s.drop} className="text-xs text-[#d8c3ad] flex justify-between items-center border-l-2 border-[#c2410c] pl-2 py-1">
                  <span className="truncate pr-2">{s.rationale}</span>
                  <span className="text-[#56e5a9] shrink-0">-{(rupees(s.saves_inr))}</span>
                </div>
              ))}
            </div>
          </details>
        </div>
      )}
    </div>
  )
}

export function QualityGates({ run }: { run: Run }) {
  return (
    <div className="glass-card p-6">
      <h3 className="text-xl font-semibold mb-4">Quality Gates</h3>
      
      {!run.review.judgment_checks_ran && (
        <div className="bg-[#93000a]/20 border border-[#ffb4ab]/20 rounded-md p-3 mb-4">
          <p className="text-xs text-[#ffb4ab]">
            The Gemini reviewer was unreachable. Only the mechanical checks ran — interest
            match, crowd avoidance and pacing were <strong>not</strong> reviewed.
          </p>
        </div>
      )}

      <div className="flex flex-col gap-3">
        {run.review.checks.map((c) => (
          <div key={c.name} className="flex flex-col gap-1 bg-[#191b22] p-3 rounded-md border border-white/5">
            <div className="flex items-center gap-3">
              <span className={`material-symbols-outlined ${c.passed ? 'text-[#56e5a9]' : 'text-[#ffb4ab]'}`}>
                {c.passed ? 'verified' : 'cancel'}
              </span>
              <span className="text-sm font-medium capitalize">{c.name.replace(/_/g, ' ')}</span>
            </div>
            <p className="text-xs text-[#d8c3ad] pl-8 mt-1">{c.passed ? '✓' : '✗'} {c.evidence}</p>
          </div>
        ))}
      </div>
    </div>
  )
}
