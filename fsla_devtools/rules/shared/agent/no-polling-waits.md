---
id: agent/no-polling-waits
rule: A long command runs in the background with an exit marker and the agent ends its turn; it never waits by polling.
applies-to:
  - "**"
enforced-by: .claude/hooks/no_polling.py, where a repository carries it (refuses a shell loop that sleeps or probes a process, a `watch` over one, and a bare `sleep` of 30 s or more); review elsewhere
---
A wait is the harness's notification of the background command's exit. The one bounded wait allowed is
`timeout <=600 tail --pid=$PID -f /dev/null`, after which the agent reads the exit marker. A stated reason may override
the hook (`POLL_OVERRIDE=<why>` in the command).

## Good

```
bazel test --config=gate //... > gate.log 2>&1   # run in the background; the turn ends, the exit starts the next one
```

## Bad

```
until grep -q DONE gate.log; do sleep 5; done
```
