---
id: graph/remote
spec: A worktree's output base holds what the checkout runs, not the graph's intermediates: the front door builds without the bytes.
applies-to:
  - "fsla_devtools/graph/front_door.py"
  - "fsla_devtools/graph/cache_reach.py"
---
## What

### <a id="remote"></a>Remote execution and build without the bytes

A worktree's output base holds what the checkout runs, not the graph's intermediates: the front door's machine rc
(`front_door.remote`) builds without the bytes on every command -- `--remote_download_outputs=toplevel` (a build
downloads the outputs of the targets it was asked for and what a local action or test reads; every other output stays
in the cache) and `--experimental_remote_cache_eviction_retries=5` (an output the cache evicted mid-build is rebuilt and
the build retried). Both are Bazel 9's defaults, written so a user rc read before the machine's cannot widen them; with
no remote cache they change nothing. The rc also writes `--remote_retries=25` and `--remote_retry_max_delay=10s` (T313: Bazel's default, 5
retries capped at 5 s, gives up after about 10 s, while a router restart -- a devtools landing moves `router.devtools`,
and the next front door restarts NativeLink under every other build -- closes the endpoint for 13 to 107 s, and every
in-flight call failed `Exit 34: UNAVAILABLE: io exception`): one call retries for about 3 minutes and an action the
restart killed runs again. It covers a transient loss of the router's endpoint; a router down longer, and an action that
fails by its exit code, still fail, and a refusal the router gives at dispatch takes as long to surface. The rc also writes `build --nobuild_runfile_links`: `bazel build` writes each
target's runfiles manifest and no tree of links; `bazel run` and `bazel test` create the tree for what they run. Never run
a built program by its `bazel-bin` path (its runfiles tree is not there). `router.remote_upload` (bool, default true): false writes `build --noremote_upload_local_results`, so a local build reads the
remote cache and does not upload its results (remote execution is unaffected), for a cache whose monthly transfer is
bounded. No key reaches Bazel: the router holds every key a remote takes ([the router](../router/router.md#the-router)), so no
repository, rc, command line or Bazel process holds one.

The machine has ONE build path (Blake, 2026-11-29: one development path, the router every developer runs), `router.remote`
`"router"`: every command through NativeLink on this machine ([below](../router/router.md#the-router)), every action on its workers. The
default machine config is LOCAL-ONLY, no account: one cache tier under `~/.cache/fsla/nativelink` and the desk's own
workers (`config.ROUTER_DEFAULT`, the sample `samples/dev-config/local/readers/router.json`). The plain local path -- local Bazel
in the hermetic sandbox and its shell layer -- and the direct executor (`host.remote_executor`, `host.buildbuddy_key_file`)
are gone; a config naming them is refused.

| `router.json` key | default | the machine rc writes |
|---|---|---|
| `remote_jobs` | 80 | `--jobs`: the actions in flight, the router's workers' cores; this machine's own actions stay within the build's limit (`--local_resources`) |
| `remote_exec_properties` | the action environment's image alone, `{"container-image": "docker://<devbox_base>@sha256:<digest>"}` | `--remote_default_exec_properties=<key>=<value>`, one a property: Bazel's host platform as every executor sees it -- its image the pinned devbox_base (glibc 2.35, above the pinned host toolchain's 2.28 floor), the image every worker runs an action in and BuildBuddy runs a CPU action in, so a result is one wherever it ran |
| `container_runtime` | `"docker"` | nothing: the runtime the desk's worker's container runs under ([the one worker](../router/worker.md#the-one-worker)) |

What runs here: an action tagged `local`, `no-remote` or `no-remote-exec` (Bazel keeps it off the router; `no-sandbox`
alone does not), each an `opt_outs` entry with why, and the results store's step ([the local sandbox](../router/gpu-routing.md#the-local-sandbox)).
Every other action -- a CPU tier (`pytest_tier`, its dev config an input), a compile, a device tier or lane on its
platform ([GPU routing](../router/gpu-routing.md#gpu-routing)) -- runs on a worker, on its declared inputs alone: the interpreter's standard
library through `python_inputs`, a compile's `PWD` the fixed `/proc/self/cwd` (fsla's `cuda_unit`), so an object is the
same bytes on every worker. A check of the commit and the doc references are `local`. Their passes are still cached.

## Why

No why is stated beyond the what.
