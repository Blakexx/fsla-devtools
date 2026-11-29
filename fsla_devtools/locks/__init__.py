"""The machine's locks, one of each for every FSLA repository and container on a host, each a request to the machine's
one host agent (`fsla_devtools.agent`; Blake, 2026-11-29: one agent serves every lock), configured by the dev config's
`host` and `clock` sections (`fsla_devtools.config`):

- `fsla_devtools.locks.gpu`: `gpu_lock(mode=exclusive|shared)`, the device held by a measurement or shared by correctness
  runs;
- `fsla_devtools.locks.host`: the quiet lock (`quiet`: builds shared, a measurement exclusive), the named file locks of
  the machine's own tools (`file_lock`, the one lock that is no agent's: never a sandboxed action's), and the CLI that
  runs a CPU-heavy command as a build runs;
- `fsla_devtools.locks.clock`: the SM clock lock, locked for a step and proven by it.
"""
