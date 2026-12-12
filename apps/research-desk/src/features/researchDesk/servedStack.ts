/**
 * The stack the desk asks the server for: the user's choice where the server
 * serves it, else the server's default. A project starts with the stack name
 * of the multi-stack example; a server whose stacks are its LLM providers does
 * not know that name and would refuse every request that sends it.
 */
export function servedStack(chosen: string, served: readonly string[], serverDefault: string): string {
  return served.includes(chosen) || !serverDefault ? chosen : serverDefault
}
