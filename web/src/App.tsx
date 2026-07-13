import { useEffect, useState } from 'react'
import { getRun, health, listRuns, streamPlan } from './api'
import { BudgetPanel, ItineraryView, QualityGates } from './components/Itinerary'
import { Progress } from './components/Progress'
import { ShaderBackground } from './components/ShaderBackground'
import type { Health, ProgressEvent, Run, RunSummary } from './types'

const EXAMPLES = [
  '7 days in Rajasthan',
  '5 days in Kerala',
  'Golden Triangle Luxury',
  'Varanasi + Rishikesh'
]

export default function App() {
  const [request, setRequest] = useState('')
  const [info, setInfo] = useState<Health | null>(null)
  const [saved, setSaved] = useState<RunSummary[]>([])
  const [run, setRun] = useState<Run | null>(null)
  const [events, setEvents] = useState<ProgressEvent[]>([])
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    health()
      .then(setInfo)
      .catch(() =>
        setError('The planner is not answering. Start it with `python -m planner.web`.'),
      )
    listRuns().then(setSaved)
  }, [])

  async function plan() {
    if (!request.trim()) return
    setRunning(true)
    setError(null)
    setRun(null)
    setEvents([])
    try {
      for await (const event of streamPlan(request)) {
        if (event.type === 'progress') {
          setEvents((prev) => [...prev, event])
        } else if (event.type === 'done') {
          setRun(event as Run)
          listRuns().then(setSaved)
        } else if (event.type === 'failed') {
          setError(event.error)
        }
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setRunning(false)
    }
  }

  async function replay(id: string) {
    setError(null)
    setEvents([])
    setRun(await getRun(id))
    window.scrollTo({ top: document.getElementById('result-view')?.offsetTop || 0, behavior: 'smooth' })
  }

  return (
    <div className="antialiased min-h-screen flex flex-col relative overflow-x-hidden text-[#e2e2eb]">
      <ShaderBackground />
      
      {/* Top Navigation */}
      <nav className="bg-[#0c0e14]/80 backdrop-blur-3xl top-0 border-b border-white/10 z-50 sticky w-full">
        <div className="flex justify-between items-center w-full px-6 max-w-7xl mx-auto h-20">
          <div className="flex items-center gap-4">
            <span className="font-bold text-2xl text-[#ffc174] font-['Plus_Jakarta_Sans']">BharatAI Luxury</span>
          </div>
          <div className="hidden md:flex items-center gap-8">
            <a className="text-[#ffc174] font-bold border-b-2 border-[#ffc174] pb-1" href="#">Itineraries</a>
            <a className="text-[#d8c3ad] hover:text-[#ffc174] transition-colors" href="#">Destinations</a>
            <a className="text-[#d8c3ad] hover:text-[#ffc174] transition-colors" href="#">Concierge</a>
            <a className="text-[#d8c3ad] hover:text-[#ffc174] transition-colors" href="#">About</a>
          </div>
          <div>
            <button className="text-[#d8c3ad] hover:text-[#ffc174]">Sign In</button>
          </div>
        </div>
      </nav>

      <main className="flex-grow flex flex-col relative z-10 w-full">
        {/* Hero Section */}
        <section className={`relative flex flex-col justify-center items-center px-6 transition-all duration-700 ${run || running ? 'py-12' : 'min-h-[800px] pt-20 pb-20'}`}>
          <div className="max-w-4xl mx-auto w-full relative z-10 text-center flex flex-col items-center">
            <h1 className="text-5xl md:text-6xl font-bold mb-6">
              A trip through India, <span className="shimmer-text">checked.</span>
            </h1>
            <p className="text-lg text-[#d8c3ad] max-w-2xl mb-8">
              Four agents plan it. A fifth — from a different model family — tries to tear it apart. Every recommendation traces to a real Wikivoyage listing
              {info && (
                <> ({info.listings.toLocaleString()} of them, across {info.places.toLocaleString()} places)</>
              )}, at the price that traveller actually pays.
            </p>
            
            <div className="flex flex-wrap justify-center gap-4 mb-12">
              <div className="glass-card px-4 py-2 flex items-center gap-2 float-anim fade-in-stagger" style={{ animationDelay: '0ms' }}>
                <span className="material-symbols-outlined text-[#ffc174]">list_alt</span>
                <span className="text-sm">{info ? info.listings.toLocaleString() : '19,820'} listings</span>
              </div>
              <div className="glass-card px-4 py-2 flex items-center gap-2 float-anim fade-in-stagger" style={{ animationDelay: '50ms' }}>
                <span className="material-symbols-outlined text-[#ffc174]">location_on</span>
                <span className="text-sm">{info ? info.places.toLocaleString() : '1,460'} places</span>
              </div>
              <div className="glass-card px-4 py-2 flex items-center gap-2 float-anim fade-in-stagger" style={{ animationDelay: '100ms' }}>
                <span className="material-symbols-outlined text-[#ffc174]">data_check</span>
                <span className="text-sm">Corpus-grounded</span>
              </div>
            </div>

            {/* Input Area */}
            <div className="w-full max-w-3xl glass-card p-6 md:p-8 flex flex-col gap-4 fade-in-stagger" style={{ animationDelay: '150ms' }}>
              <textarea 
                className="glass-input" 
                placeholder="Where do you want to go? e.g. 10 days in Rajasthan focusing on heritage hotels..."
                value={request}
                onChange={(e) => setRequest(e.target.value)}
                disabled={running}
              ></textarea>
              <div className="flex flex-wrap gap-2">
                {EXAMPLES.map((e) => (
                  <button 
                    key={e}
                    onClick={() => setRequest(e)}
                    disabled={running}
                    className="px-3 py-1 border border-white/10 rounded-full text-xs text-[#d8c3ad] hover:text-[#ffc174] hover:border-[#ffc174]/50 transition-colors"
                  >
                    {e}
                  </button>
                ))}
              </div>
              <div className="flex justify-between items-center mt-2">
                <span className="text-xs text-[#d8c3ad] flex items-center gap-1">
                  <span className="material-symbols-outlined text-[14px]">info</span>
                  A live run takes ~9 minutes and ~$1 of API credit.
                </span>
                <button className="btn-primary" onClick={plan} disabled={running || !request.trim()}>
                  <span className="material-symbols-outlined">magic_button</span>
                  {running ? 'Planning...' : 'Plan this trip'}
                </button>
              </div>
              {error && <div className="text-sm text-[#ffb4ab] mt-2 border-l-2 border-[#ffb4ab] pl-2">{error}</div>}
            </div>
          </div>
        </section>

        {/* Active Planning / Result View */}
        {(running || run) && (
          <section id="result-view" className="max-w-[1400px] mx-auto w-full px-6 py-10 grid grid-cols-1 lg:grid-cols-12 gap-8 relative z-10">
            {/* Left Column: Progress Sidebar */}
            <div className="lg:col-span-4 flex flex-col gap-8 fade-in-stagger" style={{ animationDelay: '200ms' }}>
              <Progress events={events} run={run} />
              {run && (
                <>
                  <QualityGates run={run} />
                  <BudgetPanel run={run} />
                </>
              )}
            </div>

            {/* Right Column: Results */}
            <div className="lg:col-span-8 flex flex-col gap-8 fade-in-stagger" style={{ animationDelay: '250ms' }}>
              {run ? (
                <ItineraryView run={run} />
              ) : (
                <div className="glass-card p-12 flex flex-col items-center justify-center text-center h-full min-h-[400px]">
                  <div className="loader w-12 h-12 border-4 mb-6 mx-auto"></div>
                  <h3 className="text-2xl font-semibold mb-2">Curating your itinerary</h3>
                  <p className="text-[#d8c3ad] max-w-md">Our multi-agent pipeline is querying the corpus, running logistics calculations, and synthesizing a premium experience.</p>
                </div>
              )}
            </div>
          </section>
        )}

        {/* Gallery Section */}
        {saved.length > 0 && !running && (
          <section className="max-w-7xl mx-auto w-full px-6 py-20 relative z-10 fade-in-stagger" style={{ animationDelay: '300ms' }}>
            <div className="mb-8">
              <h2 className="text-3xl font-bold">Earlier Runs</h2>
              <p className="text-[#d8c3ad] mt-2">Replayed from disk — the exact plan the pipeline produced, free and instant.</p>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
              {saved.map((s, i) => {
                // Determine some image placeholder since we don't have images for each run
                const imgNum = (i % 3) + 1;
                const images = [
                  "https://images.unsplash.com/photo-1599661046289-e31897846e41?auto=format&fit=crop&q=80&w=600",
                  "https://images.unsplash.com/photo-1602216056096-3b40cc0c9944?auto=format&fit=crop&q=80&w=600",
                  "https://images.unsplash.com/photo-1524492412937-b28074a5d7da?auto=format&fit=crop&q=80&w=600"
                ];
                
                return (
                  <button key={s.id} onClick={() => replay(s.id)} className="glass-card rounded-lg overflow-hidden group cursor-pointer p-0 text-left border-0 focus:outline-none">
                    <div className="h-48 w-full relative overflow-hidden">
                      <img className="object-cover w-full h-full group-hover:scale-105 transition-transform duration-500" src={images[imgNum-1]} alt="" />
                      <div className="absolute inset-0 bg-gradient-to-t from-[#0f1117] via-[#0f1117]/80 to-transparent"></div>
                      <div className="absolute top-4 right-4">
                        <span className={`badge ${s.passed ? 'bg-[#10b981]/20 text-[#10b981] border border-[#10b981]/30' : 'bg-[#ef4444]/20 text-[#ef4444] border border-[#ef4444]/30'}`}>
                          {s.passed ? 'Passed Review' : 'Caveats'}
                        </span>
                      </div>
                      <div className="absolute bottom-4 left-4 right-4">
                        <h4 className="text-xl font-semibold truncate" title={s.cities.join(' → ') || s.request}>
                          {s.cities.join(' → ') || 'Custom Itinerary'}
                        </h4>
                        <p className="text-xs font-semibold text-[#ffc174] uppercase mt-1">
                          {s.days} Days • ₹{Math.round(Number(s.total_inr)).toLocaleString('en-IN')} • ${s.cost_usd.toFixed(2)}
                        </p>
                      </div>
                    </div>
                  </button>
                )
              })}
            </div>
          </section>
        )}
      </main>

      {/* Footer */}
      <footer className="bg-[#0c0e14] border-t border-white/5 relative z-10 mt-auto w-full">
        <div className="flex flex-col md:flex-row justify-between items-center py-12 px-6 max-w-7xl mx-auto w-full">
          <div className="mb-4 md:mb-0">
            <span className="font-bold text-xl text-[#ffc174] font-['Plus_Jakarta_Sans']">BharatAI Luxury</span>
            <p className="text-sm text-[#d8c3ad] mt-2">
              Destination data from <a href="https://en.wikivoyage.org/wiki/India" target="_blank" rel="noreferrer" className="text-[#ffc174] hover:underline">Wikivoyage</a>, CC BY-SA 4.0.
            </p>
            {info && (
              <p className="text-xs text-[#a08e7a] mt-1">
                Author {info.models.author} • workers {info.models.worker} • critic {info.models.critic}.
              </p>
            )}
          </div>
          <div className="flex flex-wrap gap-6 justify-center">
            <a className="text-sm text-[#d8c3ad] hover:text-[#ffb95f] transition-colors" href="#">Privacy Policy</a>
            <a className="text-sm text-[#d8c3ad] hover:text-[#ffb95f] transition-colors" href="#">Terms of Service</a>
            <a className="text-sm text-[#d8c3ad] hover:text-[#ffb95f] transition-colors" href="#">AI Ethics</a>
            <a className="text-sm text-[#d8c3ad] hover:text-[#ffb95f] transition-colors" href="#">Contact Support</a>
          </div>
        </div>
      </footer>
    </div>
  )
}
