"""The runtime of the harness (K2): where operations meet the agent framework.

Only the composition root imports it; the kernel and the plugins never do. The package
itself imports nothing: the composition root asks :func:`~inqtrix.harness.runtime.graph_build.runtime_available`
before it loads a module that needs the ``agent`` extra.
"""
