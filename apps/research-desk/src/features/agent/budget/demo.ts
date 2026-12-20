export const DEMO_COST_LIMIT = 1_234_500

/** Seed the same absolute readings a run and its delegated check publish. */
export function demoBudget(child = false, output = 2650) {
  const meter = (committed: number, limit: number | null = null) => ({ committed, limit, held: 0, leased: 0 })
  return {
    meters: {
      model_calls: child ? meter(4, 18) : meter(28, 150),
      tool_calls: child ? meter(5, 30) : meter(12, 60),
      input_tokens: meter(child ? 2130 : 18640),
      output_tokens: meter(child ? 420 : output),
      cost_micros: meter(child ? 18700 : 138200, child ? null : DEMO_COST_LIMIT),
      ...(child ? {} : { wall_seconds: meter(92, 7200) }),
    },
    run_token_ceiling: child ? null : 75000,
    cost_known: true, unknown_calls: 0, unknown_leases: 0,
    children: { started: child ? 0 : 1, active: 0 },
  }
}
