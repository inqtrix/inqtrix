import { Component, StrictMode, useEffect, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'

import { Skeleton } from '@/components/ui/skeleton'
import {
  StructuralLoadBoundary,
  useStructuralRenderBlocker,
  type StructuralLoadPhase,
} from '@/motion/StructuralLoadBoundary'
import '@/styles/globals.css'

const parameters = new URLSearchParams(window.location.search)
const readyAfterMs = Number(parameters.get('readyAfterMs') ?? 50)
const blockerAfterMs = Number(parameters.get('blockerAfterMs') ?? 0)
const scenario = parameters.get('scenario')

/** What the page offers the spec in the scenario `waiting-update`. */
type FixtureControls = {
  /** Runs the animation frames requested so far; returns how many ran. */
  frame: () => number
  /** Gives the region another identity and phase in one synchronous update. */
  show: (identity: string, phase: StructuralLoadPhase) => void
}

const fixtureWindow = window as Window & { __structuralFixture?: FixtureControls }

/** Frames on demand: the spec runs each frame itself, so it knows that the
 * update the boundary schedules after a painted frame was queued and has
 * not been rendered yet when the next update arrives. */
function installFramesOnDemand(): () => number {
  const requested = new Map<number, FrameRequestCallback>()
  let nextId = 1
  window.requestAnimationFrame = (callback) => {
    const id = nextId
    nextId += 1
    requested.set(id, callback)
    return id
  }
  window.cancelAnimationFrame = (id) => {
    requested.delete(id)
  }
  return () => {
    const due = [...requested.values()]
    requested.clear()
    for (const callback of due) callback(performance.now())
    return due.length
  }
}

function GeometryTarget({ blockerMs }: { blockerMs: number }) {
  const [pending, setPending] = useState(blockerMs > 0)
  useStructuralRenderBlocker(pending)

  useEffect(() => {
    if (blockerMs <= 0) return undefined
    const timer = window.setTimeout(() => setPending(false), blockerMs)
    return () => window.clearTimeout(timer)
  }, [blockerMs])

  return (
    <div className="h-full bg-background p-8" data-fixture-target="">
      <h1 className="text-xl font-semibold">Ready target</h1>
      <div className="mt-4 h-64 rounded-lg border border-border bg-card" />
    </div>
  )
}

function FixtureSkeleton() {
  return (
    <div className="flex h-full flex-col gap-4 bg-background p-8" data-fixture-skeleton="">
      <Skeleton className="h-7 w-1/3" />
      <Skeleton className="h-4 w-5/6" />
      <Skeleton className="h-4 w-3/4" />
      <Skeleton className="min-h-64 flex-1 rounded-lg" />
    </div>
  )
}

function StructuralLoadingFixture() {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const timer = window.setTimeout(() => setReady(true), readyAfterMs)
    return () => window.clearTimeout(timer)
  }, [])

  return (
    <main className="h-screen bg-background p-6 text-foreground">
      <StructuralLoadBoundary
        className="h-full"
        fallback={<FixtureSkeleton />}
        identity="fixture:target"
        phase={ready ? 'ready' : 'pending'}
      >
        <GeometryTarget blockerMs={blockerAfterMs} />
      </StructuralLoadBoundary>
    </main>
  )
}

/** A region that starts pending, so the boundary queues its after-paint
 * update as a transition; the spec then switches it while that update
 * still waits. */
function WaitingUpdateFixture({ frame }: { frame: () => number }) {
  const [shown, setShown] = useState<{ identity: string; phase: StructuralLoadPhase }>({
    identity: 'fixture:first',
    phase: 'pending',
  })
  useEffect(() => {
    fixtureWindow.__structuralFixture = {
      frame,
      show: (identity, phase) => flushSync(() => setShown({ identity, phase })),
    }
    return () => {
      delete fixtureWindow.__structuralFixture
    }
  }, [frame])

  return (
    <main className="h-screen bg-background p-6 text-foreground">
      <StructuralLoadBoundary
        className="h-full"
        fallback={<FixtureSkeleton />}
        identity={shown.identity}
        phase={shown.phase}
      >
        <div className="h-full bg-background p-8" data-fixture-target={shown.identity}>
          <h1 className="text-xl font-semibold">{shown.identity}</h1>
        </div>
      </StructuralLoadBoundary>
    </main>
  )
}

/** Shows an error the region threw instead of an empty page. */
class FixtureErrorBoundary extends Component<{ children: ReactNode }, { message: string | null }> {
  state = { message: null }

  static getDerivedStateFromError(error: unknown) {
    return { message: error instanceof Error ? error.message : String(error) }
  }

  render() {
    if (this.state.message !== null) return <p data-fixture-error="">{this.state.message}</p>
    return this.props.children
  }
}

const frame = scenario === 'waiting-update' ? installFramesOnDemand() : null

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <FixtureErrorBoundary>
      {frame ? <WaitingUpdateFixture frame={frame} /> : <StructuralLoadingFixture />}
    </FixtureErrorBoundary>
  </StrictMode>,
)
