import type { EngineInterface, Register, TurnUsage } from 'claude-code'

// Only the exact last line of the main session's answer counts, so quoting it in a text does nothing.
const MARKER = '[[compact now]]'
// Below this there is nothing worth compacting; it also makes a loop impossible. The safety net has a minimum of its own.
const MIN_TOKENS = 100_000
const WAIT_MS = 2_000
// A request that fails this often is given up, with a message.
const MAX_TRIES = 5
// Without a new prompt the session would sit idle after the compaction.
const NUDGE =
  'The conversation was compacted at your own request. Go on with the open next step now; ' +
  'read the handover file first if the summary leaves anything unclear. ' +
  'If nothing can be done now, say in one line what you are waiting for.'

const isRequested = (answer: string): boolean =>
  answer.trimEnd().split('\n').at(-1)?.trim() === MARKER

// The cache of a main session lives one hour; a compaction that starts later than LAST_MS could end after it.
const CACHE_MS = 3_600_000
const LAST_MS = 58 * 60_000
const TICK_MS = 60_000
// The setting is read again this often while the session waits, so that a change takes effect.
const ASK_MS = 300_000
const RETRY_MS = 120_000

// The first interpreter that runs the kit command answers; null when none does.
const kit = async ($: EngineInterface, args: string[]): Promise<string | null> => {
  const cwd = await $.session.root()

  for (const python of ['python3', 'python']) {
    try {
      const { exitCode, stdout } = await $.process.run([python, '-I', 'session-master-kit/master.py', ...args], { cwd })

      if (exitCode === 0) {
        return stdout.trim()
      }
    } catch {
      // this interpreter cannot start: the next one is tried
    }
  }

  return null
}

// The setting "self_compaction" of the project's session-master kit; unreadable counts as off.
const isEnabled = async ($: EngineInterface): Promise<boolean> => {
  const answer = await kit($, ['self-compaction'])

  if (answer !== null) {
    return answer === 'on'
  }

  $.ui.log('the self-compaction setting cannot be read: the marker is ignored')

  return false
}

// The quiet milliseconds after which to compact and the smallest context for it; 0 = switched off or unreadable.
const safetyNetSetting = async ($: EngineInterface): Promise<{ quiet: number; floor: number }> => {
  const [seconds, tokens] = ((await kit($, ['self-compaction', '--safety-net', '--session', await $.session.id()])) ?? '').split(' ')

  return { quiet: Math.max(0, Number(seconds) || 0) * 1000, floor: Number(tokens) > 0 ? Number(tokens) : MIN_TOKENS }
}

// Safety net: a quiet master session compacts itself while its conversation is still in the prompt cache.
let at: number | undefined // when the last request known to have used the cache went out; none = nothing to save
let since = 0 // when the last request of the main session went out, whatever came of it: the quiet time counts from here
let measured: '5m' | '1h' | undefined // the cache lifetime the answers showed
let gen = 0 // counts turns and requests: a waiting step acts only while nothing newer happened
let timer: { cancel: () => void } | undefined
let quiet = 0
let askedAt = 0
let floor = 0 // the minimum of the last answer about the setting
let isChecking = false
let run: { gen: number; started: number; isQueued: boolean } | undefined // the compaction under way
let hasRetried = false

// The compact commands this mod typed (an SDK host) which have not arrived yet, in their order. One of a session that has ended since is a
// stray: it must not compact the next one.
let session = 0 // counts the ends of sessions
let typed: { isStray: boolean }[] = []

const typeCompact = async ($: EngineInterface, onRefused: () => void): Promise<void> => {
  const command = { isStray: false }
  typed.push(command)
  await $.command.run({ command: 'compact' }).catch((reason: unknown) => {
    typed = typed.filter(other => other !== command)
    $.ui.log(`compact command refused: ${String(reason)}`)

    if (!command.isStray) {
      onRefused()
    }
  })
}

const disarm = (): void => {
  timer?.cancel()
  timer = undefined
}

const moved = (): void => {
  gen += 1
  disarm()
}

const forget = (): void => {
  disarm()
  at = undefined
}

const note = ($: EngineInterface, text: string): void => {
  $.ui.log(text)
  $.ui.toast(text)
}

const succeeded = async ($: EngineInterface): Promise<void> => {
  if (!run) {
    return
  }

  const { started } = run
  run = undefined
  forget() // nothing more until the next request: one compaction for one quiet time
  $.ui.toast('Compacted before the cache ran out')
  const id = await $.session.id()
  const args = ['self-compact', '--provider', 'claude', '--session', id, '--safety-net', '--started', String(Math.floor(started / 1000))]

  if ((await kit($, args)) === null) {
    $.ui.log('the compaction before the cache ran out is not in the history: the kit command failed')
  }
}

// A PreCompact hook said no: once more, while there is still time.
const refused = async ($: EngineInterface, why: string): Promise<void> => {
  if (!run) {
    return
  }

  const mine = run.gen
  run = undefined
  disarm()
  const delay = at === undefined ? 0 : Math.min(RETRY_MS, Math.floor((at + LAST_MS - (await $.clock.now())) / 2))

  if (mine !== gen) {
    return
  }

  if (hasRetried || delay <= 0) {
    forget()
    note($, `Compaction before the cache runs out given up: ${why}`)

    return
  }

  hasRetried = true
  $.ui.log(`compaction before the cache runs out refused, once more: ${why}`)
  timer = $.clock.after(delay, () => check($, true))
}

// Asked right before a compaction, because everything awaited before it takes time and the computer may have slept meanwhile.
const isTooLate = ($: EngineInterface, now: number): boolean => {
  if (at !== undefined && now >= at && now - at <= LAST_MS) {
    return false
  }

  forget()
  note($, 'Not compacted: too close to the end of the prompt cache')

  return true
}

const compactNow = async ($: EngineInterface): Promise<void> => {
  const mine = gen
  const started = await $.clock.now()

  if (mine !== gen || isTooLate($, started)) {
    return // a turn that starts in the same moment wins
  }

  run = { gen: mine, started, isQueued: false }

  try {
    const { skip } = await $.session.compact()
    await (skip === undefined ? succeeded($) : refused($, skip))
  } catch (error) {
    if (String(error).includes('headless') && mine === gen && run) {
      run.isQueued = true // an SDK host compacts only through the typed command: the hook reports the outcome
      await typeCompact($, () => {
        run = undefined
        forget()
      })

      return
    }

    run = undefined // a turn runs: it wins, and its end starts the wait anew
    disarm()
    $.ui.log(`not compacted before the cache runs out: ${String(error)}`)
  }
}

const check = async ($: EngineInterface, isRetry = false): Promise<void> => {
  if (isChecking || at === undefined || run) {
    return
  }

  isChecking = true

  try {
    const mine = gen
    const now = await $.clock.now()
    const age = now - at

    if (age < 0 || age >= CACHE_MS) {
      forget()
      note($, age < 0 ? 'Not compacted: the clock was set back' : 'Not compacted: the prompt cache has already run out')

      return
    }

    if (!isRetry && (quiet === 0 || now - since < quiet) && now - askedAt < ASK_MS) {
      return
    }

    const setting = await safetyNetSetting($)

    if (mine !== gen) {
      return
    }

    quiet = setting.quiet
    floor = setting.floor
    askedAt = now

    if (isRetry) {
      tick($) // the setting may have changed since the refusal: then the wait goes on
    }

    if (quiet === 0 || now - since < quiet || isTooLate($, now)) {
      return
    }

    if (((await $.session.usage()).context.tokens ?? 0) < setting.floor) {
      return // too small to pay: waits on, the setting may be lowered
    }

    if (mine === gen) {
      await compactNow($)
    }
  } finally {
    isChecking = false
  }
}

// Looks again and again while the session stays quiet.
const tick = ($: EngineInterface): void => {
  disarm()
  timer = $.clock.every(Math.max(1_000, Math.min(TICK_MS, quiet ? quiet / 4 : TICK_MS)), () => check($))
}

// Called when a turn ends: from here on the session is quiet.
const arm = async ($: EngineInterface): Promise<void> => {
  disarm()

  if (at === undefined) {
    return
  }

  const mine = gen
  const usage = await $.session.usage()
  const isSmall = (): boolean => (usage.context.tokens ?? 0) < Math.min(MIN_TOKENS, floor)

  if ((measured ?? usage.promptCache?.ttl) !== '1h' || (isSmall() && (await $.clock.now()) - askedAt < ASK_MS)) {
    return
  }

  const setting = await safetyNetSetting($)
  const now = await $.clock.now()

  if (mine !== gen) {
    return
  }

  quiet = setting.quiet
  floor = setting.floor
  askedAt = now

  if (!isSmall()) {
    tick($)
  }
}

// What one answer of the main session says about the cache.
const answered = (sent: number, usage: TurnUsage | null): void => {
  since = sent

  if (!usage) {
    return
  }

  if (!usage.cache_read_input_tokens && !usage.cache_creation_input_tokens) {
    forget() // nothing is cached

    return
  }

  at = sent
  hasRetried = false

  if (usage.ephemeral_5m_input_tokens) {
    measured = '5m'
  } else if (usage.ephemeral_1h_input_tokens) {
    measured = '1h'
  }
}

// The session ended or was cleared: nothing of it is left, and a step still waiting for an answer finds that something happened.
const ended = (): void => {
  gen += 1
  session += 1
  request += 1
  typed.forEach(command => (command.isStray = true))
  askedAt = 0
  floor = 0
  isPending = false
  isNudgeDue = false
  forget()
  run = undefined
  measured = undefined
  hasRetried = false
}

// Why the compaction that waited in the host's queue is not made after all; undefined when it is. Everything is asked right before it.
const outdated = async ($: EngineInterface, queued: number): Promise<string | undefined> => {
  const isOff = queued === gen && (await safetyNetSetting($)).quiet === 0
  const now = await $.clock.now()

  if (queued !== gen) {
    return 'a turn started before the compaction'
  }

  if (isOff) {
    return 'the safety-net compaction was switched off; /compact again compacts all the same'
  }

  return isTooLate($, now) ? 'the queued compaction came too late for the prompt cache; /compact again compacts all the same' : undefined
}

// A compaction of the main conversation, whoever asked for it.
const compacting = async <R extends { skip?: string }>($: EngineInterface, trigger: string, next: () => Promise<R>): Promise<R> => {
  if (trigger === 'manual' && typed.shift()?.isStray) {
    return { skip: 'it was meant for the session before this one; /compact again compacts all the same' } as R
  }

  if (run?.isQueued && trigger === 'manual') {
    const why = await outdated($, run.gen)

    if (why !== undefined) {
      run = undefined

      return { skip: why } as R
    }
  }

  const result = await next().catch((reason: unknown) => {
    run = undefined // the compaction failed: nothing is left waiting
    throw reason
  })

  if (result.skip === undefined) {
    await succeeded($)
    forget()
  } else if (run?.isQueued) {
    await refused($, result.skip)
  }

  return result
}

let isPending = false
let tries = 0
let request = 0 // counts the requests: an attempt acts only on the one it started for
let isCompacting = false
let isNudgeDue = false

const nudge = ($: EngineInterface): void => {
  if (!isNudgeDue) {
    return
  }

  isNudgeDue = false // once per request, whichever way reports the compaction first
  $.prompt.submit({ text: NUDGE }).catch((reason: unknown) => {
    $.ui.log(`nudge refused: ${String(reason)}`)
  })
}

const attempt = async ($: EngineInterface): Promise<void> => {
  const mine = request
  const here = session
  const { context } = await $.session.usage()

  if ((context.tokens ?? 0) < MIN_TOKENS) {
    isPending = false
    $.ui.toast('Compact skipped: the context is still small')

    return
  }

  const enabled = await isEnabled($)

  // the last wait is over: compacted, stopped or asked anew while the setting was read
  if (!isPending || request !== mine) {
    return
  }

  if (!enabled) {
    isPending = false // switched off while the request waited

    return
  }

  try {
    const { skip } = await $.session.compact()

    if (here !== session) {
      return // the session ended meanwhile: the next one is told nothing
    }

    isPending = false
    isNudgeDue = skip === undefined
    nudge($)
    $.ui.toast(skip === undefined ? 'Compacted on request' : `Compact refused: ${skip}`)
  } catch (error) {
    if (here !== session) {
      return
    }

    // A session run by an SDK host (an editor extension, -p) compacts only through the typed command.
    if (String(error).includes('headless')) {
      isPending = false
      isNudgeDue = true // the session.compact hook below sends it when the compaction is done
      await typeCompact($, () => {
        isNudgeDue = false
      })

      return
    }

    // Usually a new turn is already running: the request stays and is tried again when that turn ends.
    tries += 1
    $.ui.log(`compact not done (try ${tries}): ${String(error)}`)

    if (tries >= MAX_TRIES) {
      isPending = false
      $.ui.toast(`Compact given up: ${String(error)}`)
    }
  }
}

const compact = async ($: EngineInterface): Promise<void> => {
  if (!isPending || isCompacting) {
    return
  }

  isCompacting = true

  try {
    await attempt($)
  } finally {
    isCompacting = false
  }
}


export const register: Register = on => {
  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) {
      moved()
    }

    return next(e)
  })

  on('turn.step', async function* ($, e, next) {
    if (e.agentId !== undefined) {
      return yield* next(e)
    }

    moved()
    const sent = await $.clock.now()
    const result = yield* next(e)
    answered(sent, result.usage)

    return result
  })

  on('session.end', ($, e, next) => {
    ended()

    return next(e)
  })

  on('session.compact', async ($, e, next) => {
    if (e.agentId !== undefined || e.trigger === 'precompute') {
      return next(e)
    }

    try {
      const result = await compacting($, e.trigger, () => next(e))

      if ('skip' in result && result.skip !== undefined) {
        isNudgeDue = false
      } else {
        isPending = false // whoever started it, a waiting request is done
      }

      // After this hook has answered, so the prompt lands behind the summary.
      $.clock.after(WAIT_MS, () => nudge($))

      return result
    } catch (error) {
      isNudgeDue = false
      throw error
    }
  })

  on('turn.complete', async ($, e, next) => {
    const here = session
    const result = await next(e)

    if (e.agentId !== undefined) {
      return result
    }

    if (e.reason === 'aborted') {
      isPending = false // the user stopped the turn: never compact behind their back
      await arm($) // the marker is dropped, the quiet time still counts

      return result
    }

    if (e.reason === 'answer' && isRequested(e.answer) && (await isEnabled($)) && here === session) {
      isPending = true
      tries = 0
      request += 1
    }

    if (isPending) {
      $.clock.after(WAIT_MS, () => compact($))
    } else {
      await arm($)
    }

    return result
  })
}
