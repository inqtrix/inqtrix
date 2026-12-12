"""What the kernel still does before and after a generated tool's call, one module per plugin.

A preparation checks a call against the state of the kernel segment before its operation
runs (a role run's handover, the windows the run read); a projection writes the text and
material the model reads from the operation's output, and records what the run keeps of it
(evidence, source uses, receipts, archived text). An operation does not reach that state
through its context yet; each module moves into its plugin once it does. The kernel's tool
host reads them by operation id (:mod:`inqtrix.agents.kernel.tool_host`).
"""
