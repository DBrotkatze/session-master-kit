// The safety net: a quiet master session compacts itself before its prompt cache runs out.
// The hooks run directly with a clock the test moves; `claude plugin test` runs this file.
import { expect, test } from 'claude-code/testing'

import { register } from '../hooks/register'

const hooks: Record<string, any> = {}
register(((name: string, hook: any) => {
  hooks[name] = hook
}) as any, undefined as any)

const MIN = 60_000
const HOUR = { ephemeral_1h_input_tokens: 500, ephemeral_5m_input_tokens: 0 }
const FIVE = { ephemeral_1h_input_tokens: 0, ephemeral_5m_input_tokens: 500 }

type Options = {
  tokens?: number
  answer?: string // what `self-compaction --safety-net` prints
  ttl?: '5m' | '1h' | undefined // the lifetime the host reports as configured
  usage?: object // the usage fields of the answer beyond the read count
  ends?: string[] // one per compaction attempt: ok | skip | headless | busy
  record?: number // the exit code of the command that writes the history
  slow?: number // the milliseconds the answer about the setting takes once `slow` is set
}

const world = async (options: Options = {}) => {
  let now = 1_000_000_000_000
  let timers: { due: number; every: number; fn: () => unknown }[] = []
  const state = { tokens: options.tokens ?? 200_000, answer: options.answer ?? '3000 150000', ttl: options.ttl, during: async () => {}, marker: async () => {}, clock: async () => {}, slow: options.slow ?? 0 }
  const seen = { asks: 0, compacts: 0, tries: 0, commands: 0, nudges: 0, records: [] as string[], notes: '' }
  const timer = (ms: number, fn: () => unknown, every: number) => {
    const item = { due: now + ms, every, fn }
    timers.push(item)
    return { cancel: () => void (timers = timers.filter(t => t !== item)) }
  }
  const compaction = (trigger: string) =>
    hooks['session.compact']($, { trigger }, async () => {
      const ends = options.ends ?? ['ok']
      const end = ends[Math.min(seen.tries, ends.length - 1)]
      seen.tries += 1
      if (end === 'busy') throw new Error('a turn runs')
      if (end === 'skip') return { skip: 'a hook refused' }
      seen.compacts += 1
      return { messages: [] }
    })
  const $: any = {
    session: {
      root: async () => '/project',
      id: async () => 'session-1',
      usage: async () => ({ context: { tokens: state.tokens }, promptCache: state.ttl && { ttl: state.ttl } }),
      compact: async () => {
        if ((options.ends ?? [])[0] === 'headless') throw new Error('not available in a headless session')
        return compaction('plugin')
      },
    },
    process: {
      run: async (argv: string[]) => {
        const args = argv.slice(3).join(' ')
        if (args.startsWith('self-compaction --safety-net')) {
          seen.asks += 1
          await state.during()
          now += state.slow
          return { exitCode: 0, stdout: `${state.answer}\n` }
        }
        if (args.startsWith('self-compact ')) {
          seen.records.push(args)
          return { exitCode: options.record ?? 0, stdout: '' }
        }
        await state.marker()
        return { exitCode: 0, stdout: 'on\n' }
      },
    },
    command: { run: async () => void (seen.commands += 1) },
    prompt: { submit: async () => void (seen.nudges += 1) },
    clock: { now: async () => (await state.clock(), now), after: (ms: number, fn: () => unknown) => timer(ms, fn, 0), every: (ms: number, fn: () => unknown) => timer(ms, fn, ms) },
    ui: { log: (text: string) => void (seen.notes += `${text}\n`), toast: () => {} },
  }
  const flush = () => new Promise(done => setTimeout(done, 0))
  // moves the clock and runs what falls due, in order
  const pass = async (ms: number) => {
    const end = now + ms
    for (;;) {
      const next = timers.filter(t => t.due <= end).sort((a, b) => a.due - b.due)[0]
      if (!next) break
      now = Math.max(now, next.due)
      if (next.every) next.due += next.every
      else timers = timers.filter(t => t !== next)
      await next.fn()
      await flush()
    }
    now = end
  }
  // the computer slept or the clock was changed: time moves, no timer ran meanwhile
  const jump = async (ms: number) => {
    now += ms
    for (const t of timers) t.due = Math.max(t.due, now) + (ms < 0 ? ms : 0)
    await pass(0)
  }
  const start = (agentId?: string) => hooks['turn.start']($, { agentId, turnId: 't', text: '' }, async () => ({}))
  const request = async (usage: object | null = { ...HOUR, ...options.usage }, agentId?: string) => {
    const result = { usage: usage && { cache_read_input_tokens: 100, cache_creation_input_tokens: 500, ...usage } }
    const stream = hooks['turn.step']($, { agentId, turnId: 't', index: 0 }, async function* () {
      return result
    })
    while (!(await stream.next()).done);
  }
  const stop = (more: object = {}) =>
    hooks['turn.complete']($, { answer: 'done', reason: 'answer', turnId: 't', ...more }, async () => ({ text: 'done' }))
  const turn = async (usage?: object | null) => {
    await start()
    await request(usage)
    await stop()
  }
  const end = () => hooks['session.end']($, { reason: 'clear' }, async () => ({}))
  await end() // nothing is left over from the test before
  return { $, state, seen, pass, jump, start, request, stop, turn, compaction, end }
}

test('1: fifty quiet minutes compact once, not a minute sooner', async () => {
  const w = await world()
  await w.turn()
  await w.pass(49 * MIN)
  expect(w.seen.compacts).toBe(0)
  await w.pass(2 * MIN)
  expect(w.seen.compacts).toBe(1)
  expect(w.seen.records.join()).toContain('--session session-1 --safety-net --started')
})

test('1: a five minute lifetime, an unknown one and nothing cached do nothing', async () => {
  for (const usage of [FIVE, { cache_read_input_tokens: 0, cache_creation_input_tokens: 0 }, {}]) {
    const w = await world()
    await w.turn(usage)
    await w.pass(59 * MIN)
    expect(w.seen.compacts).toBe(0)
  }
})

test('1: the measured lifetime wins over the setting, the setting counts without a measurement', async () => {
  const measured = await world({ ttl: '1h' })
  await measured.turn(FIVE)
  await measured.pass(55 * MIN)
  expect(measured.seen.compacts).toBe(0)
  const read = await world()
  await read.turn() // a write of one hour
  await read.turn({ cache_creation_input_tokens: 0 }) // then a read only: still one hour
  await read.pass(51 * MIN)
  expect(read.seen.compacts).toBe(1)
  const configured = await world({ ttl: '1h' })
  await configured.turn({}) // the answer names no lifetime
  await configured.pass(51 * MIN)
  expect(configured.seen.compacts).toBe(1)
})

test('2: the own minimum, from both sides', async () => {
  for (const [tokens, want] of [[149_999, 0], [150_000, 1]] as const) {
    const w = await world({ tokens })
    await w.turn()
    await w.pass(59 * MIN)
    expect(`${tokens}: ${w.seen.compacts}`).toBe(`${tokens}: ${want}`)
  }
  const floor = await world({ tokens: 99_999, answer: '3000 100000' })
  await floor.turn()
  await floor.pass(59 * MIN)
  expect(floor.seen.compacts).toBe(0)
  // a hard limit below 100,000 tokens gives a lower minimum, and the setting is asked for it
  for (const [tokens, want] of [[79_999, 0], [80_000, 1]] as const) {
    const w = await world({ tokens, answer: '3000 80000' })
    await w.turn()
    await w.pass(59 * MIN)
    expect(`${tokens}: ${w.seen.compacts}`).toBe(`${tokens}: ${want}`)
  }
})

test('2: small sessions do not ask for the setting at every turn', async () => {
  const w = await world({ tokens: 20_000 })
  for (let turns = 0; turns < 5; turns += 1) await w.turn()
  expect(w.seen.asks).toBe(1)
})

test('6: an answer that is no time compacts nothing', async () => {
  const w = await world({ answer: '-60 -20' })
  await w.turn()
  await w.pass(59 * MIN)
  expect(w.seen.tries).toBe(0)
})

test('1: a history that cannot be written is told', async () => {
  const w = await world({ record: 1 })
  await w.turn()
  await w.pass(51 * MIN)
  expect(w.seen.compacts).toBe(1)
  expect(w.seen.notes).toContain('not in the history')
})

test('2: a quiet night gives one compaction', async () => {
  const w = await world()
  await w.turn()
  await w.pass(10 * 60 * MIN)
  expect(w.seen.tries).toBe(1)
})

test('3: no prompt to go on afterwards', async () => {
  const w = await world()
  await w.turn()
  await w.pass(55 * MIN)
  await w.pass(MIN) // the delayed prompt of a marker would fall due here
  expect(w.seen.compacts).toBe(1)
  expect(w.seen.nudges).toBe(0)
})

test('4: the time counts from the last request, a sub-agent does not count', async () => {
  const w = await world()
  await w.turn()
  await w.pass(40 * MIN)
  await w.turn() // a scheduled prompt or a finished background command
  await w.pass(40 * MIN)
  expect(w.seen.compacts).toBe(0)
  await w.request(HOUR, 'agent-1')
  await w.pass(11 * MIN)
  expect(w.seen.compacts).toBe(1)
})

test('4: no compaction while a turn runs, and a turn of the same moment wins', async () => {
  const running = await world()
  await running.turn()
  await running.start()
  await running.pass(55 * MIN)
  expect(running.seen.tries).toBe(0)
  const same = await world()
  await same.turn()
  same.state.during = async () => {
    if (same.seen.asks > 1) await same.start()
  }
  await same.pass(55 * MIN)
  expect(same.seen.tries).toBe(0)
})

test('4: a stopped turn still counts its request', async () => {
  const w = await world()
  await w.start()
  await w.request()
  await w.stop({ reason: 'aborted' })
  await w.pass(51 * MIN)
  expect(w.seen.compacts).toBe(1)
})

test('4: a sleeping computer that wakes after the hour only notes it', async () => {
  const w = await world()
  await w.turn()
  await w.jump(75 * MIN)
  expect(w.seen.tries).toBe(0)
  expect(w.seen.notes).toContain('already run out')
  await w.pass(60 * MIN)
  expect(w.seen.tries).toBe(0)
})

test('4: a short sleep still compacts, a late wake does not', async () => {
  const short = await world()
  await short.turn()
  await short.jump(45 * MIN)
  await short.pass(6 * MIN)
  expect(short.seen.compacts).toBe(1)
  const late = await world()
  await late.turn()
  await late.jump(59 * MIN)
  expect(late.seen.tries).toBe(0)
  expect(late.seen.notes).toContain('too close')
})

test('4: a clock set back compacts nothing', async () => {
  const w = await world()
  await w.turn()
  await w.jump(-60 * MIN)
  await w.pass(3 * 60 * MIN)
  expect(w.seen.tries).toBe(0)
  expect(w.seen.notes).toContain('set back')
})

test('5: a refusal is tried once more before minute 58, then given up', async () => {
  const w = await world({ ends: ['skip'] })
  await w.turn()
  await w.pass(50 * MIN + 30_000)
  expect(w.seen.tries).toBe(1)
  await w.pass(7 * MIN)
  expect(w.seen.tries).toBe(2)
  await w.pass(60 * MIN)
  expect(w.seen.tries).toBe(2)
  expect(w.seen.records.length).toBe(0)
})

test('5: the second try can succeed; 55 minutes still leaves room for it', async () => {
  const w = await world({ answer: '3300 150000', ends: ['skip', 'ok'] })
  await w.turn()
  await w.pass(57 * MIN + 59_000)
  expect(w.seen.compacts).toBe(1)
  expect(w.seen.records.length).toBe(1)
})

test('5: any other compaction ends the wait', async () => {
  const w = await world()
  await w.turn()
  await w.compaction('auto')
  await w.pass(59 * MIN)
  expect(w.seen.tries).toBe(1)
  expect(w.seen.records.length).toBe(0)
})

test('5: a compaction that fails leaves the next one possible', async () => {
  const w = await world({ ends: ['busy', 'ok'] })
  await w.turn()
  await w.pass(51 * MIN)
  expect(w.seen.compacts).toBe(0)
  await w.turn()
  await w.pass(51 * MIN)
  expect(w.seen.compacts).toBe(1)
})

test('6: switched off, or not the master: nothing', async () => {
  const w = await world({ answer: 'off' })
  await w.turn()
  await w.pass(59 * MIN)
  expect(w.seen.tries).toBe(0)
})

test('6: a setting changed while waiting takes effect', async () => {
  const off = await world()
  await off.turn()
  await off.pass(30 * MIN)
  off.state.answer = 'off'
  await off.pass(29 * MIN)
  expect(off.seen.tries).toBe(0)
  const sooner = await world()
  await sooner.turn()
  await sooner.pass(10 * MIN)
  sooner.state.answer = '1200 150000' // 20 minutes
  await sooner.pass(16 * MIN)
  expect(sooner.seen.compacts).toBe(1)
  const on = await world({ answer: 'off' })
  await on.turn()
  await on.pass(10 * MIN)
  on.state.answer = '3000 150000'
  await on.pass(42 * MIN)
  expect(on.seen.compacts).toBe(1)
  const larger = await world({ tokens: 120_000 })
  await larger.turn()
  await larger.pass(30 * MIN)
  larger.state.answer = '3000 100000'
  await larger.pass(22 * MIN)
  expect(larger.seen.compacts).toBe(1)
})

test('4: the time a step waits for its answers counts too', async () => {
  const w = await world()
  await w.turn()
  await w.pass(49 * MIN)
  w.state.slow = 18 * MIN
  await w.pass(2 * MIN)
  expect(w.seen.tries).toBe(0)
  expect(w.seen.notes).toContain('too close')
})

test('4: a request without a known answer starts the quiet time anew, not the cache', async () => {
  const w = await world()
  await w.turn()
  await w.pass(5 * MIN)
  await w.turn(null)
  await w.pass(48 * MIN)
  expect(w.seen.tries).toBe(0)
  await w.pass(3 * MIN)
  expect(w.seen.compacts).toBe(1)
  const late = await world()
  await late.turn()
  await late.pass(46 * MIN)
  await late.turn(null)
  await late.pass(60 * MIN)
  expect(late.seen.tries).toBe(0)
})

test('4: a session that ends while the setting is read is not compacted', async () => {
  const w = await world()
  await w.turn()
  await w.pass(49 * MIN)
  w.state.during = async () => void (await w.end())
  await w.pass(10 * MIN)
  expect(w.seen.tries).toBe(0)
})

test('5: a longer quiet time set after a refusal is waited for', async () => {
  const w = await world({ ends: ['skip', 'ok'] })
  await w.turn()
  await w.pass(50 * MIN + 30_000)
  expect(w.seen.tries).toBe(1)
  w.state.answer = '3300 150000'
  await w.pass(4 * MIN)
  expect(w.seen.tries).toBe(1)
  await w.pass(2 * MIN)
  expect(w.seen.compacts).toBe(1)
})

test('a request by the marker ends with the session', async () => {
  const w = await world()
  await w.start()
  await w.request()
  await w.stop({ answer: '[[compact now]]' })
  await w.end()
  await w.pass(MIN)
  expect(w.seen.tries).toBe(0)
})

test('a session that ends while the marker is looked at compacts nothing in the next one', async () => {
  const w = await world()
  await w.start()
  await w.request()
  w.state.marker = async () => {
    w.state.marker = async () => {}
    await w.end()
  }
  await w.stop({ answer: '[[compact now]]' })
  await w.pass(MIN)
  expect(w.seen.tries).toBe(0)
})

test('an SDK host: a queued command of a session that has ended does nothing in the next one', async () => {
  for (const marker of [false, true]) {
    const w = await world({ ends: ['headless', 'ok'] })
    await w.start()
    await w.request()
    await w.stop(marker ? { answer: '[[compact now]]' } : {})
    await w.pass(51 * MIN)
    expect(w.seen.commands).toBe(1)
    await w.end()
    await w.turn()
    const result = await w.compaction('manual')
    expect(String(result.skip)).toContain('session before')
    expect(w.seen.tries).toBe(0)
    expect(w.seen.nudges).toBe(0)
    await w.compaction('manual') // typed by the user
    expect(w.seen.compacts).toBe(1)
  }
})

test('an SDK host: a turn, the end of the session or the switch wins while the queued command is looked at', async () => {
  for (const change of ['start', 'end', 'off'] as const) {
    const w = await world({ ends: ['headless'] })
    await w.turn()
    await w.pass(51 * MIN)
    if (change === 'off') w.state.answer = 'off'
    else
      w.state.clock = async () => {
        w.state.clock = async () => {}
        await w[change]()
      }
    const result = await w.compaction('manual')
    expect(String(result.skip)).toContain(change === 'off' ? 'switched off' : 'a turn started')
    expect(w.seen.tries).toBe(0)
    expect(w.seen.records.length).toBe(0)
  }
})

test('an SDK host: a queued command that arrives too late does nothing', async () => {
  const w = await world({ ends: ['headless'] })
  await w.turn()
  await w.pass(51 * MIN)
  expect(w.seen.commands).toBe(1)
  await w.pass(19 * MIN)
  const result = await w.compaction('manual')
  expect(String(result.skip)).toContain('too late')
  expect(w.seen.records.length).toBe(0)
  await w.compaction('manual') // typed by the user
  expect(w.seen.compacts).toBe(1)
})

test('an SDK host: the typed command once, recorded when the compaction is done', async () => {
  const w = await world({ ends: ['headless'] })
  await w.turn()
  await w.pass(51 * MIN)
  expect(w.seen.commands).toBe(1)
  expect(w.seen.records.length).toBe(0)
  await w.compaction('manual')
  expect(w.seen.records.length).toBe(1)
  await w.pass(10 * MIN)
  expect(w.seen.commands).toBe(1)
  expect(w.seen.nudges).toBe(0)
})

test('an SDK host: a turn that started before the queued command wins', async () => {
  const w = await world({ ends: ['headless'] })
  await w.turn()
  await w.pass(51 * MIN)
  await w.start()
  const result = await w.compaction('manual')
  expect(String(result.skip)).toContain('a turn started')
  expect(w.seen.tries).toBe(0)
  expect(w.seen.records.length).toBe(0)
})
