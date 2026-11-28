"""The machine's locks, one of each for every FSLA repository and container on a host, configured by the dev config's
`host` and `clock` sections (`fsla_devtools.config`):

- `fsla_devtools.locks.gpu`: `gpu_lock(mode=exclusive|shared)`, the device held by a measurement or shared by correctness
  runs;
- `fsla_devtools.locks.host`: the quiet lock (`quiet`: builds shared, a measurement exclusive), named file locks
  (`file_lock`), and the CLI that runs a CPU-heavy command as a build runs;
- `fsla_devtools.locks.clock`: the SM clock lock the host declares, engaged and proven before a measurement.
"""
