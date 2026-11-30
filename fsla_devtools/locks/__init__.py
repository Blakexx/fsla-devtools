"""The machine's locks, each a request to the machine's one host agent (`fsla_devtools.agent`; Blake, 2026-11-29: one
agent serves every lock). An action takes none: its worker's entrypoint takes every lock the action's declared needs
name, on its own machine, for the whole action (fsla_devtools.graph.worker). What is left here is the machine's own
coordination and the proof:

- `fsla_devtools.locks.host`: the named file locks of the machine's own tools (`file_lock`), and the quiet lock a
  CPU-heavy command run by hand takes shared, as every action does (`quiet`, its CLI);
- `fsla_devtools.locks.clock`: the level the worker locked the clock at, and its proof (`within`).
"""
